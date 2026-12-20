// Repository bytes enter only a non-root workload. Control, input manifests,
// package roots and the supervisor's key remain outside its filesystem root.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
)

var sealedDigest = fmt.Sprintf("%x", sha256.Sum256([]byte("buildlens-sealed-job.v1")))

type jobDescriptor struct {
	Manifest     string          `json:"manifest"`
	Recipe       string          `json:"recipe"`
	Target       string          `json:"target"`
	Stdin        string          `json:"stdin"`
	Seconds      int             `json:"seconds"`
	OutputBytes  int             `json:"output_bytes"`
	MemoryMiB    int             `json:"memory_mib"`
	Pids         int             `json:"pids"`
	CPU          int             `json:"cpu"`
	Dependencies string          `json:"dependencies"`
	LockPath     string          `json:"lock_path"`
	Probes       []jobProbe      `json:"probes"`
	Restart      bool            `json:"restart_between_probes"`
	Service      *serviceEpisode `json:"service,omitempty"`
}

type jobProbe struct {
	Port   int    `json:"port"`
	Path   string `json:"path"`
	Method string `json:"method"`
	Body   string `json:"body"`
}

type candidateManifest struct {
	Contract string            `json:"contract"`
	Files    []json.RawMessage `json:"files"`
}

func admittedPath(path string) bool {
	if path == "" || len(path) > 1024 || filepath.IsAbs(path) || filepath.Clean(path) != path || strings.Contains(path, "\\") {
		return false
	}
	for _, part := range strings.Split(path, "/") {
		if part == ".." || part == "." || part == ".git" || part == "" {
			return false
		}
	}
	for _, c := range path {
		if c < 32 || c == 127 {
			return false
		}
	}
	return true
}

func (s *session) prepareSealed() (jobDescriptor, error) {
	var job jobDescriptor
	data, err := os.ReadFile("/buildlens-job/job.json")
	if err != nil || len(data) > 4*1024*1024 {
		return job, errors.New("job descriptor unavailable")
	}
	if err = decodeJSON(data, &job); err != nil {
		return job, err
	}
	if !admittedPath(job.Target) || job.Seconds < 1 || job.Seconds > 1800 || job.OutputBytes < 1 || job.OutputBytes > 4*1024*1024 || job.MemoryMiB < 128 || job.MemoryMiB > 16384 || job.Pids < 8 || job.Pids > 512 || job.CPU < 1 || job.CPU > 8 {
		return job, errors.New("job policy invalid")
	}
	if len(job.Probes) > 2 || (job.Restart && len(job.Probes) != 2) {
		return job, errors.New("probe count invalid")
	}
	for _, probe := range job.Probes {
		if probe.Port < 1024 || probe.Port > 65535 || !strings.HasPrefix(probe.Path, "/") || len(probe.Path) > 1024 || strings.ContainsAny(probe.Path, "\r\n") || len(probe.Body) > 4096 {
			return job, errors.New("probe target invalid")
		}
		if probe.Method != "GET" && probe.Method != "POST" && probe.Method != "PUT" && probe.Method != "DELETE" {
			return job, errors.New("probe method invalid")
		}
	}
	if job.Recipe != "python_script" && job.Recipe != "node_script" && job.Recipe != "typescript" && job.Recipe != "python_syntax" && job.Recipe != "typescript_strict" && job.Recipe != "browser_scenario" {
		return job, errors.New("unregistered recipe")
	}
	if (job.Recipe == "browser_scenario") != (job.Service != nil) || (job.Service != nil && (s.profile == "" || len(job.Probes) != 0 || job.Dependencies != "none" || job.Seconds > 120)) {
		return job, errors.New("service episode scope invalid")
	}
	if fmt.Sprintf("%x", sha256.Sum256([]byte(job.Manifest))) != s.input {
		return job, errors.New("input identity mismatch")
	}
	var manifest candidateManifest
	if err = decodeJSON([]byte(job.Manifest), &manifest); err != nil {
		return job, err
	}
	if manifest.Contract != "build-candidate-tree.v1" || len(manifest.Files) > 5000 {
		return job, errors.New("candidate manifest invalid")
	}
	workspace := workloadRoot + "/workspace"
	if err = os.Mkdir(workspace, 0755); err != nil {
		return job, err
	}
	seen := map[string]bool{}
	total := int64(0)
	for _, row := range manifest.Files {
		var fields []json.RawMessage
		var path, hash string
		var executable bool
		if json.Unmarshal(row, &fields) != nil || len(fields) != 3 || json.Unmarshal(fields[0], &path) != nil || json.Unmarshal(fields[1], &hash) != nil || json.Unmarshal(fields[2], &executable) != nil || !admittedPath(path) || !digestPattern.MatchString(hash) || seen[path] {
			return job, errors.New("candidate entry invalid")
		}
		seen[path] = true
		source, openErr := os.OpenFile("/buildlens-job/source/"+path, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
		if openErr != nil {
			return job, openErr
		}
		info, statErr := source.Stat()
		if statErr != nil || !info.Mode().IsRegular() || info.Size() > 8*1024*1024 {
			source.Close()
			return job, errors.New("candidate file invalid")
		}
		content, readErr := io.ReadAll(io.LimitReader(source, 8*1024*1024+1))
		source.Close()
		total += int64(len(content))
		if readErr != nil || total > 64*1024*1024 || fmt.Sprintf("%x", sha256.Sum256(content)) != hash {
			return job, errors.New("candidate hash mismatch")
		}
		destination := workspace + "/" + path
		if err = os.MkdirAll(filepath.Dir(destination), 0755); err != nil {
			return job, err
		}
		mode := os.FileMode(0444)
		if executable {
			mode = 0555
		}
		if err = os.WriteFile(destination, content, mode); err != nil {
			return job, err
		}
	}
	if !seen[job.Target] {
		return job, errors.New("target not in sealed candidate")
	}
	return job, nil
}

func launchSealed(recipe, target, dependencies, lockPath string) error {
	if os.Getuid() != probeUID || !admittedPath(target) {
		return errors.New("untrusted launch rejected")
	}
	if err := blockVsock(); err != nil {
		return err
	}
	workspace, err := provisionSealed(dependencies, lockPath)
	if err != nil {
		return err
	}
	var argv []string
	switch recipe {
	case "python_syntax":
		argv = []string{"/usr/bin/python3", "-I", "-c", "import ast,sys;ast.parse(open(sys.argv[1],'rb').read(),filename=sys.argv[1])", workspace + "/" + target}
	case "typescript_strict":
		argv = []string{"/usr/bin/node", "/usr/share/node_modules/typescript/bin/tsc", "--noEmit", "--strict", "--pretty", "false", "--target", "ES2022", "--module", "node16", "--moduleResolution", "node16", workspace + "/" + target}
	case "python_script":
		argv = []string{"/usr/bin/python3", "-I", "-c", "import os,runpy,sys;sys.dont_write_bytecode=True;sys.path[:0]=[os.path.dirname(sys.argv[1]),sys.argv[2],'/scratch/pylibs'];runpy.run_path(sys.argv[1],run_name='__main__')", workspace + "/" + target, workspace}
	case "node_script":
		argv = []string{"/usr/bin/node", workspace + "/" + target}
	case "typescript":
		argv = []string{"/usr/bin/node", "/usr/share/node_modules/typescript/bin/tsc", "--noEmit", "--pretty", "false", "-p", workspace + "/" + target}
	default:
		return errors.New("unregistered launch")
	}
	if err := os.Chdir(workspace); err != nil {
		return err
	}
	return syscall.Exec(argv[0], argv, []string{"PATH=/usr/bin:/bin", "HOME=/scratch", "TMPDIR=/scratch", "PYTHONDONTWRITEBYTECODE=1"})
}

func provisionSealed(mode, lockPath string) (string, error) {
	if mode == "none" {
		return "/workspace", nil
	}
	if !admittedPath(lockPath) {
		return "", errors.New("dependency lock path invalid")
	}
	expected := "/fixtures/python/requirements.txt"
	if mode == "npm_locked" {
		expected = "/fixtures/package-lock.json"
	} else if mode != "python_locked" {
		return "", errors.New("dependency provisioner unavailable")
	}
	admitted, err := os.ReadFile(expected)
	if err != nil {
		return "", err
	}
	actual, err := os.ReadFile("/workspace/" + lockPath)
	if err != nil || !bytes.Equal(actual, admitted) {
		return "", errors.New("dependency lock is not admitted by this immutable image")
	}
	env := []string{"PATH=/usr/bin:/bin", "HOME=/scratch", "TMPDIR=/scratch", "PIP_CONFIG_FILE=/dev/null"}
	run := func(directory string, args ...string) error {
		cmd := exec.Command(args[0], args[1:]...)
		cmd.Dir = directory
		cmd.Env = env
		cmd.Stdout = os.Stderr
		cmd.Stderr = os.Stderr
		return cmd.Run()
	}
	if mode == "python_locked" {
		// Installers remain non-root in the workload cgroup and seccomp domain.
		err = run("/scratch", "/usr/bin/python3", "-I", "-m", "pip", "--isolated", "install", "--no-index", "--require-hashes", "--only-binary=:all:", "--no-compile", "--disable-pip-version-check", "--target", "/scratch/pylibs", "--find-links", "/fixtures/python", "-r", "/workspace/"+lockPath)
		return "/workspace", err
	}
	// npm's workspace links and installation state live in a disposable copy.
	// The sealed /workspace input and the supervisor/oracle remain protected.
	if err = os.MkdirAll("/scratch/project", 0700); err != nil {
		return "", err
	}
	err = filepath.WalkDir("/workspace", func(path string, entry os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		relative, _ := filepath.Rel("/workspace", path)
		destination := filepath.Join("/scratch/project", relative)
		if entry.IsDir() {
			return os.MkdirAll(destination, 0700)
		}
		if entry.Type()&os.ModeSymlink != 0 {
			return errors.New("workspace symlink rejected")
		}
		data, readErr := os.ReadFile(path)
		if readErr != nil {
			return readErr
		}
		return os.WriteFile(destination, data, 0600)
	})
	if err != nil {
		return "", err
	}
	archives, err := filepath.Glob("/fixtures/npm/*.tgz")
	if err != nil || len(archives) == 0 {
		return "", errors.New("npm immutable cache unavailable")
	}
	arguments := []string{"/usr/bin/node", "/usr/lib/node_modules/npm/bin/npm-cli.js", "cache", "add", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", "--cache", "/scratch/npm-cache"}
	if err = run("/scratch", append(arguments, archives...)...); err != nil {
		return "", err
	}
	err = run("/scratch/project", "/usr/bin/node", "/usr/lib/node_modules/npm/bin/npm-cli.js", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", "--cache", "/scratch/npm-cache")
	return "/scratch/project", err
}

type capturedOutput struct {
	sync.Mutex
	data      []byte
	maximum   int
	truncated bool
}

func (c *capturedOutput) Write(data []byte) (int, error) {
	c.Lock()
	defer c.Unlock()
	keep := len(data)
	if keep > c.maximum-len(c.data) {
		keep = c.maximum - len(c.data)
		c.truncated = true
	}
	c.data = append(c.data, data[:keep]...)
	return len(data), nil
}

func (s *session) runSealed(conn *os.File) error {
	job, err := s.prepareSealed()
	if err != nil {
		return err
	}
	if job.Service != nil {
		return s.runServiceEpisode(conn, job)
	}
	cgroup, err := workloadCgroup()
	if err != nil {
		return err
	}
	defer cgroup.Close()
	for name, value := range map[string]string{"memory.max": fmt.Sprint(int64(job.MemoryMiB) * 1024 * 1024), "pids.max": fmt.Sprint(job.Pids), "cpu.max": fmt.Sprintf("%d 100000", job.CPU*100000)} {
		if err = os.WriteFile("/sys/fs/cgroup/buildlens-workload/"+name, []byte(value), 0600); err != nil {
			return err
		}
	}
	stdin, err := base64.StdEncoding.DecodeString(job.Stdin)
	if err != nil || len(stdin) > 65536 {
		return errors.New("stdin limit")
	}
	stdout := &capturedOutput{maximum: job.OutputBytes / 2}
	stderr := &capturedOutput{maximum: job.OutputBytes / 2}
	cmd := exec.Command("/buildlens-supervisor", "--sealed-launch", job.Recipe, job.Target, job.Dependencies, job.LockPath)
	cmd.Dir = "/workspace"
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	cmd.Stdin = bytes.NewReader(stdin)
	cmd.Stdout = stdout
	cmd.Stderr = stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Credential: &syscall.Credential{Uid: probeUID, Gid: probeUID}, Pdeathsig: syscall.SIGKILL, Chroot: workloadRoot, Setpgid: true, UseCgroupFD: true, CgroupFD: int(cgroup.Fd())}
	if err = cmd.Start(); err != nil {
		return err
	}
	if len(job.Probes) > 0 {
		return s.probeSealed(conn, job, cmd, cgroup, stdout, stderr)
	}
	kill := func() { _ = os.WriteFile("/sys/fs/cgroup/buildlens-workload/cgroup.kill", []byte("1"), 0600) }
	defer kill()
	if err = s.send(conn, 0, map[string]any{"kind": "child_started", "child": cmd.Process.Pid}); err != nil {
		kill()
		_ = cmd.Wait()
		return err
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	cancel := make(chan bool, 1)
	go func() {
		frame, readErr := s.receive(conn, 1)
		var body struct {
			Kind string `json:"kind"`
		}
		cancel <- readErr == nil && decodeJSON(frame.Payload, &body) == nil && body.Kind == "cancel"
	}()
	timer := time.NewTimer(time.Duration(job.Seconds) * time.Second)
	defer timer.Stop()
	outcome := "exit"
	select {
	case <-done:
	case <-timer.C:
		outcome = "deadline"
		kill()
		<-done
	case <-cancel:
		outcome = "cancelled"
		kill()
		<-done
	}
	kill()
	stopped := false
	for attempt := 0; attempt < 100; attempt++ {
		events, readErr := os.ReadFile("/sys/fs/cgroup/buildlens-workload/cgroup.events")
		if readErr == nil && strings.Contains(string(events), "populated 0") {
			stopped = true
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if !stopped {
		return errors.New("descendant cleanup unconfirmed")
	}
	sequence := 1
	for _, item := range []struct {
		name    string
		capture *capturedOutput
	}{{"stdout", stdout}, {"stderr", stderr}} {
		data := item.capture.data
		for len(data) > 0 {
			n := len(data)
			if n > 4096 {
				n = 4096
			}
			if err = s.send(conn, sequence, map[string]any{"kind": "output", "stream": item.name, "data": base64.StdEncoding.EncodeToString(data[:n])}); err != nil {
				return err
			}
			sequence++
			data = data[n:]
		}
	}
	code := cmd.ProcessState.ExitCode()
	if code < 0 {
		code = 0
		if outcome == "exit" {
			outcome = "signal"
		}
	}
	return s.send(conn, sequence, map[string]any{"kind": "child_exited", "child": cmd.Process.Pid, "outcome": outcome, "code": code, "truncated": stdout.truncated || stderr.truncated, "descendants_stopped": true})
}

func (s *session) probeSealed(conn *os.File, job jobDescriptor, cmd *exec.Cmd, cgroup *os.File, stdout, stderr *capturedOutput) error {
	kill := func() { _ = os.WriteFile("/sys/fs/cgroup/buildlens-workload/cgroup.kill", []byte("1"), 0600) }
	defer kill()
	first := cmd.Process.Pid
	if err := s.send(conn, 0, map[string]any{"kind": "child_started", "child": first}); err != nil {
		kill()
		_ = cmd.Wait()
		return err
	}
	finished := make(chan error, 1)
	go func() { finished <- cmd.Wait() }()
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(job.Seconds)*time.Second)
	defer cancel()
	go func() { _, _ = s.receive(conn, 1); cancel() }()
	observe := func() ([]map[string]any, error) {
		values := []map[string]any{}
		for index, probe := range job.Probes {
			if index > 0 && job.Restart {
				kill()
				<-finished
				if err := waitEmptyCgroup(); err != nil {
					return nil, err
				}
				if err := ctx.Err(); err != nil {
					return nil, err
				}
				next := exec.Command("/buildlens-supervisor", "--sealed-launch", job.Recipe, job.Target, job.Dependencies, job.LockPath)
				next.Dir = "/workspace"
				next.Env = []string{"PATH=/usr/bin:/bin"}
				next.Stdout = stdout
				next.Stderr = stderr
				next.SysProcAttr = cmd.SysProcAttr
				if err := next.Start(); err != nil {
					return nil, err
				}
				cmd = next
				go func() { finished <- next.Wait() }()
			}
			value, err := observeHTTP(ctx, probe)
			if err != nil {
				return nil, err
			}
			values = append(values, value)
		}
		return values, nil
	}
	values, observeErr := observe()
	kill()
	select {
	case <-finished:
	case <-time.After(2 * time.Second):
		return errors.New("probe process cleanup uncertain")
	}
	if err := waitEmptyCgroup(); err != nil {
		return err
	}
	if observeErr != nil {
		return observeErr
	}
	restarts := 0
	if job.Restart {
		restarts = 1
	}
	return s.send(conn, 1, map[string]any{"kind": "child_exited", "child": first, "outcome": "exit", "code": 0, "truncated": false, "descendants_stopped": true, "probes": values, "restarts_observed": restarts, "restart_confirmed": job.Restart})
}

func waitEmptyCgroup() error {
	for attempt := 0; attempt < 100; attempt++ {
		data, err := os.ReadFile("/sys/fs/cgroup/buildlens-workload/cgroup.events")
		if err == nil && strings.Contains(string(data), "populated 0") {
			return nil
		}
		time.Sleep(10 * time.Millisecond)
	}
	return errors.New("cgroup cleanup unconfirmed")
}

func observeHTTP(ctx context.Context, probe jobProbe) (map[string]any, error) {
	address := fmt.Sprintf("127.0.0.1:%d", probe.Port)
	ready := false
	for ctx.Err() == nil {
		connection, err := net.DialTimeout("tcp", address, 100*time.Millisecond)
		if err == nil {
			connection.Close()
			ready = true
			break
		}
		time.Sleep(25 * time.Millisecond)
	}
	if !ready {
		return nil, errors.New("service readiness deadline")
	}
	request, err := http.NewRequestWithContext(ctx, probe.Method, "http://"+address+probe.Path, strings.NewReader(probe.Body))
	if err != nil {
		return nil, err
	}
	request.Header.Set("Content-Type", "application/json")
	client := &http.Client{Timeout: time.Second, Transport: &http.Transport{Proxy: nil, DisableKeepAlives: true}, CheckRedirect: func(*http.Request, []*http.Request) error { return errors.New("redirect denied") }}
	response, err := client.Do(request)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	data, err := io.ReadAll(io.LimitReader(response.Body, 4097))
	if err != nil || len(data) > 4096 {
		return nil, errors.New("probe response limit")
	}
	return map[string]any{"status": response.StatusCode, "body": base64.StdEncoding.EncodeToString(data)}, nil
}
