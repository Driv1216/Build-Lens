// Trusted PID-1 supervisor for fixed probes and sealed repository jobs. It
// accepts only authenticated host control and registered guest recipe names.
package main

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"syscall"
	"time"
	"unsafe"
)

const (
	port         = 5718
	afVsock      = 40
	channelBase  = "BuildLens/supervisor-channel/v1/"
	probeUID     = 65534
	workloadRoot = "/run/buildlens-workload"
)

var digestPattern = regexp.MustCompile(`^[0-9a-f]{64}$`)
var uuidPattern = regexp.MustCompile(`^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$`)
var probeDigest = fmt.Sprintf("%x", sha256.Sum256([]byte("buildlens-supervisor-privilege-probe.v1")))
var runtimeDigest = fmt.Sprintf("%x", sha256.Sum256([]byte("buildlens-offline-runtime-probe.v1")))
var dependencyDigest = fmt.Sprintf("%x", sha256.Sum256([]byte("buildlens-locked-dependency-probe.v1")))
var boundaryDigest = fmt.Sprintf("%x", sha256.Sum256([]byte("buildlens-narrow-http-probe.v1")))
var targetDigest = fmt.Sprintf("%x", sha256.Sum256([]byte("buildlens-fixture-value.v1")))

type frame struct {
	Nonce    string          `json:"nonce"`
	Job      string          `json:"job"`
	Request  string          `json:"request"`
	Sequence int             `json:"sequence"`
	Payload  json.RawMessage `json:"payload"`
}

type session struct {
	key     []byte
	nonce   string
	job     string
	request string
	input   string
	profile string
}

func main() {
	var err error
	if len(os.Args) == 3 && os.Args[1] == "--stack-controller" {
		err = stackSmokeController(os.Args[2])
	} else if len(os.Args) == 3 && os.Args[1] == "--episode-controller" {
		err = serviceEpisodeController(os.Args[2])
	} else if len(os.Args) == 3 && os.Args[1] == "--service-actor" {
		err = serviceActor(os.Args[2])
	} else if len(os.Args) == 2 && os.Args[1] == "--postgres-bridge" {
		err = postgresBridge()
	} else if len(os.Args) == 3 && os.Args[1] == "--service-controller" {
		err = servicePreparationController(os.Args[2])
	} else if len(os.Args) == 3 && os.Args[1] == "--service-prepare" {
		err = servicePrepare(os.Args[2])
	} else if len(os.Args) == 2 && os.Args[1] == "--broker-fixture-service" {
		err = brokerFixtureService()
	} else if len(os.Args) == 2 && os.Args[1] == "--browser-broker" {
		err = runFixedBrowserBroker()
	} else if len(os.Args) == 2 && os.Args[1] == "--template-browser-controller" {
		err = browserController(true)
	} else if len(os.Args) == 2 && os.Args[1] == "--template-browser-broker" {
		err = templateBrowserBroker()
	} else if len(os.Args) == 2 && os.Args[1] == "--browser-controller" {
		err = browserController(false)
	} else if filepath.Base(os.Args[0]) == "buildlens-launch" {
		err = browserLauncher()
	} else if len(os.Args) == 6 && os.Args[1] == "--sealed-launch" {
		err = launchSealed(os.Args[2], os.Args[3], os.Args[4], os.Args[5])
	} else if len(os.Args) == 2 && (os.Args[1] == "--workload-probe" ||
		os.Args[1] == "--runtime-probe" || os.Args[1] == "--boundary-probe" || os.Args[1] == "--dependency-probe") {
		err = workload(os.Args[1])
	} else {
		err = supervise()
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "BuildLens supervisor fixture:", err)
		os.Exit(1)
	}
}

func supervise() error {
	if err := os.Mkdir("/run/buildlens", 0700); err != nil {
		return err
	}
	if err := os.WriteFile("/run/buildlens/private-marker", []byte("fixture"), 0600); err != nil {
		return err
	}
	if err := prepareWorkloadRoot(); err != nil {
		return err
	}
	listener, err := listen()
	if err != nil {
		return err
	}
	fmt.Println("BuildLens supervisor ready")
	accepted, _, errno := syscall.Syscall6(syscall.SYS_ACCEPT4, uintptr(listener), 0, 0, syscall.SOCK_CLOEXEC, 0, 0)
	_ = syscall.Close(listener)
	if errno != 0 {
		return errno
	}
	conn := os.NewFile(accepted, "supervisor-transport")
	defer conn.Close()
	session, err := bootstrap(conn)
	if err != nil {
		return err
	}
	defer clear(session.key)
	if err := session.readStart(conn); err != nil {
		return err
	}
	if session.request == servicePreparationDigest || session.request == serviceStackDigest {
		if err := session.runServicePreparationGate(conn); err != nil {
			fmt.Fprintln(os.Stderr, "Service preparation failed:", err)
			_ = session.send(conn, 1, map[string]any{"kind": "gate_failed"})
		}
		for {
			time.Sleep(time.Hour)
		}
	}
	if session.request == browserDigest {
		if err := session.runBrowserGate(conn); err != nil {
			fmt.Fprintln(os.Stderr, "Browser gate failed:", err)
			_ = session.send(conn, 1, map[string]any{"kind": "gate_failed"})
		}
		for {
			time.Sleep(time.Hour)
		}
	}
	if session.request == sealedDigest {
		if err := session.runSealed(conn); err != nil {
			return err
		}
		for {
			time.Sleep(time.Hour)
		}
	}

	mode := "--workload-probe"
	if session.request == runtimeDigest {
		mode = "--runtime-probe"
	} else if session.request == boundaryDigest {
		mode = "--boundary-probe"
	} else if session.request == dependencyDigest {
		mode = "--dependency-probe"
	}
	cmd := exec.Command("/buildlens-supervisor", mode)
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	cmd.Dir = "/scratch"
	cmd.Stderr = os.Stderr // Fixed, trusted diagnostic workload.
	cgroup, err := workloadCgroup()
	if err != nil {
		return err
	}
	defer cgroup.Close()
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Credential:  &syscall.Credential{Uid: probeUID, Gid: probeUID},
		Pdeathsig:   syscall.SIGKILL,
		Chroot:      workloadRoot,
		Setpgid:     true,
		UseCgroupFD: true,
		CgroupFD:    int(cgroup.Fd()),
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	if err := session.send(conn, 0, map[string]any{"kind": "child_started", "child": cmd.Process.Pid}); err != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		return err
	}
	if session.request == boundaryDigest {
		if err := session.probeBoundary(conn); err != nil {
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
			return err
		}
		_ = cmd.Process.Signal(syscall.SIGTERM)
		_ = cmd.Wait()
		if err := session.send(conn, 2, map[string]any{
			"kind": "child_exited", "child": cmd.Process.Pid, "outcome": "cancelled",
		}); err != nil {
			return err
		}
		for {
			time.Sleep(time.Hour)
		}
	}
	waitErr := cmd.Wait()
	if cmd.ProcessState == nil {
		return errors.New("workload process state unavailable")
	}
	code, outcome := cmd.ProcessState.ExitCode(), "exit"
	if code < 0 {
		code, outcome = 0, "signal"
	}
	if code == 0 && outcome == "exit" {
		marker, err := os.ReadFile(workloadRoot + "/scratch/probe-marker")
		if err != nil || string(marker) != "confined" {
			return errors.New("expected workload scratch output unavailable")
		}
	}
	if err := session.send(conn, 1, map[string]any{
		"kind": "child_exited", "child": cmd.Process.Pid, "outcome": outcome, "code": code,
	}); err != nil {
		return err
	}
	// Remain PID 1 while the host confirms the result and stops the VM.
	if waitErr != nil {
		fmt.Fprintln(os.Stderr, "BuildLens workload privilege probe failed")
	}
	// Host closes the transport after verifying the result. Keep PID 1 alive
	// until teardown even if the connection is interrupted.
	for {
		time.Sleep(time.Hour)
	}
}

func workloadCgroup() (*os.File, error) {
	root := "/sys/fs/cgroup"
	if err := os.WriteFile(root+"/cgroup.subtree_control", []byte("+cpu +memory +pids"), 0600); err != nil {
		return nil, err
	}
	directory := root + "/buildlens-workload"
	if err := os.Mkdir(directory, 0700); err != nil {
		return nil, err
	}
	for name, value := range map[string]string{
		"memory.max": "1073741824", "memory.swap.max": "0", "pids.max": "96",
		"cpu.max": "150000 100000",
	} {
		if err := os.WriteFile(directory+"/"+name, []byte(value), 0600); err != nil {
			return nil, err
		}
	}
	fd, err := syscall.Open(directory, syscall.O_DIRECTORY|syscall.O_RDONLY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	return os.NewFile(uintptr(fd), "workload-cgroup"), nil
}

func prepareWorkloadRoot() error {
	if err := os.Mkdir(workloadRoot, 0755); err != nil && !errors.Is(err, os.ErrExist) {
		return err
	}
	image, err := os.ReadFile("/buildlens-supervisor")
	if err != nil {
		return err
	}
	if err := os.WriteFile(workloadRoot+"/buildlens-supervisor", image, 0555); err != nil {
		return err
	}
	if err := os.MkdirAll(workloadRoot+"/dev", 0755); err != nil {
		return err
	}
	for name, minor := range map[string]int{"null": 3, "zero": 5, "random": 8, "urandom": 9} {
		if err := syscall.Mknod(workloadRoot+"/dev/"+name, syscall.S_IFCHR|0666, 0x100|minor); err != nil && !errors.Is(err, os.ErrExist) {
			return err
		}
		// /run is nodev. Bind only these fixed guest pseudo-devices; no
		// block device, host path or general mount interface reaches a child.
		if err := syscall.Mount("/dev/"+name, workloadRoot+"/dev/"+name, "", syscall.MS_BIND, ""); err != nil {
			return err
		}
	}
	scratch := workloadRoot + "/scratch"
	if err := os.Mkdir(scratch, 0700); err != nil {
		return err
	}
	return os.Chown(scratch, probeUID, probeUID)
}

func listen() (int, error) {
	fd, err := syscall.Socket(afVsock, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	// Linux sockaddr_vm. CID_ANY makes the listener reachable from the host
	// device while the workload filter prevents a guest process from dialing it.
	type sockaddrVM struct {
		Family, Reserved uint16
		Port, CID        uint32
		Flags            uint8
		Zero             [3]uint8
	}
	address := sockaddrVM{Family: afVsock, Port: port, CID: ^uint32(0)}
	_, _, errno := syscall.Syscall(syscall.SYS_BIND, uintptr(fd), uintptr(unsafe.Pointer(&address)), unsafe.Sizeof(address))
	runtime.KeepAlive(address)
	if errno != 0 {
		syscall.Close(fd)
		return -1, errno
	}
	if err := syscall.Listen(fd, 1); err != nil {
		syscall.Close(fd)
		return -1, err
	}
	return fd, nil
}

func bootstrap(conn io.Reader) (*session, error) {
	var packed [32 + 36 + 36 + 64]byte
	if _, err := io.ReadFull(conn, packed[:]); err != nil {
		return nil, err
	}
	s := &session{
		key: packed[:32], nonce: string(packed[32:68]),
		job: string(packed[68:104]), request: string(packed[104:]),
	}
	if !uuidPattern.MatchString(s.nonce) || !uuidPattern.MatchString(s.job) ||
		!digestPattern.MatchString(s.request) ||
		(s.request != probeDigest && s.request != runtimeDigest && s.request != boundaryDigest && s.request != dependencyDigest && s.request != sealedDigest && s.request != browserDigest && s.request != servicePreparationDigest && s.request != serviceStackDigest) {
		return nil, errors.New("invalid fixture bootstrap")
	}
	return s, nil
}

func (s *session) mac(role string, body []byte) []byte {
	mac := hmac.New(sha256.New, s.key)
	mac.Write([]byte(channelBase + role + ":"))
	mac.Write(body)
	return mac.Sum(nil)
}

func (s *session) receive(conn io.Reader, sequence int) (frame, error) {
	var length uint32
	if err := binary.Read(conn, binary.BigEndian, &length); err != nil {
		return frame{}, err
	}
	if length <= sha256.Size || length > sha256.Size+16*1024 {
		return frame{}, errors.New("invalid host frame length")
	}
	packet := make([]byte, length)
	if _, err := io.ReadFull(conn, packet); err != nil {
		return frame{}, err
	}
	body := packet[sha256.Size:]
	if !hmac.Equal(packet[:sha256.Size], s.mac("host", body)) {
		return frame{}, errors.New("host frame authentication failed")
	}
	var request frame
	if err := decodeJSON(body, &request); err != nil {
		return frame{}, err
	}
	if request.Nonce != s.nonce || request.Job != s.job || request.Request != s.request || request.Sequence != sequence {
		return frame{}, errors.New("host frame scope mismatch")
	}
	return request, nil
}

func (s *session) readStart(conn io.Reader) error {
	request, err := s.receive(conn, 0)
	if err != nil {
		return err
	}
	var start struct {
		Kind        string `json:"kind"`
		Input       string `json:"input_manifest"`
		Environment string `json:"environment"`
		Recipe      string `json:"recipe"`
		Profile     string `json:"profile,omitempty"`
	}
	if err := decodeJSON(request.Payload, &start); err != nil {
		return err
	}
	if start.Kind != "start" || start.Recipe != s.request ||
		!digestPattern.MatchString(start.Input) || !digestPattern.MatchString(start.Environment) {
		return errors.New("unsupported supervisor operation")
	}
	if ((s.request == servicePreparationDigest || s.request == serviceStackDigest) && !digestPattern.MatchString(start.Profile)) ||
		(s.request != servicePreparationDigest && s.request != serviceStackDigest && s.request != sealedDigest && start.Profile != "") ||
		(start.Profile != "" && !digestPattern.MatchString(start.Profile)) {
		return errors.New("service-profile scope invalid")
	}
	s.profile = start.Profile
	s.input = start.Input
	return nil
}

func decodeJSON(data []byte, target any) error {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return err
	}
	if err := decoder.Decode(new(any)); !errors.Is(err, io.EOF) {
		return errors.New("trailing data in frame")
	}
	return nil
}

func (s *session) send(conn io.Writer, sequence int, observation map[string]any) error {
	payload, err := json.Marshal(observation)
	if err != nil {
		return err
	}
	body, err := json.Marshal(frame{
		Nonce: s.nonce, Job: s.job, Request: s.request, Sequence: sequence, Payload: payload,
	})
	if err != nil {
		return err
	}
	tag := s.mac("supervisor", body)
	if err := binary.Write(conn, binary.BigEndian, uint32(len(tag)+len(body))); err != nil {
		return err
	}
	_, err = conn.Write(append(tag, body...))
	return err
}

func workload(mode string) error {
	if os.Getuid() != probeUID || os.Geteuid() != probeUID || os.Getgid() != probeUID {
		return errors.New("workload has unexpected credentials")
	}
	if err := blockVsock(); err != nil {
		return err
	}
	if fd, err := syscall.Socket(afVsock, syscall.SOCK_STREAM, 0); !errors.Is(err, syscall.EPERM) {
		if err == nil {
			syscall.Close(fd)
		}
		return errors.New("workload could acquire a host transport")
	}
	if _, err := os.ReadFile("/run/buildlens/private-marker"); !errors.Is(err, os.ErrNotExist) {
		return errors.New("supervisor state is present in the workload root")
	}
	if err := workloadNamespaceProbe(); err != nil {
		return err
	}
	if mode == "--boundary-probe" {
		return serveFixture()
	}
	if mode == "--runtime-probe" || mode == "--dependency-probe" {
		if err := runtimeProbe(mode == "--dependency-probe"); err != nil {
			return err
		}
	}
	return os.WriteFile("/scratch/probe-marker", []byte("confined"), 0600)
}

func serveFixture() error {
	handler := http.NewServeMux()
	handler.HandleFunc("GET /probe", func(response http.ResponseWriter, request *http.Request) {
		value, err := strconv.Atoi(request.URL.Query().Get("value"))
		if err != nil || value < -100 || value > 100 {
			http.Error(response, "invalid input", 400)
			return
		}
		response.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(response).Encode(map[string]int{"value": value * 2})
	})
	server := &http.Server{
		Addr: "127.0.0.1:17518", Handler: handler, ReadHeaderTimeout: time.Second,
		ReadTimeout: time.Second, WriteTimeout: time.Second, MaxHeaderBytes: 4096,
	}
	return server.ListenAndServe()
}

func (s *session) probeBoundary(conn io.ReadWriter) error {
	request, err := s.receive(conn, 1)
	if err != nil {
		return err
	}
	var probe struct {
		Kind   string `json:"kind"`
		Target string `json:"target"`
		Value  int    `json:"value"`
	}
	if err := decodeJSON(request.Payload, &probe); err != nil {
		return err
	}
	if probe.Kind != "probe" || probe.Target != targetDigest || probe.Value < -100 || probe.Value > 100 {
		return errors.New("unregistered behavioral probe")
	}
	client := &http.Client{
		Timeout:   time.Second,
		Transport: &http.Transport{Proxy: nil, DisableKeepAlives: true},
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return errors.New("probe redirects are forbidden")
		},
	}
	var response *http.Response
	// An explicit readiness deadline handles the race between process start and bind.
	for attempt := 0; attempt < 20; attempt++ {
		response, err = client.Get("http://127.0.0.1:17518/probe?value=" + strconv.Itoa(probe.Value))
		if err == nil {
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	if err != nil {
		return err
	}
	defer response.Body.Close()
	body, err := io.ReadAll(io.LimitReader(response.Body, 4097))
	if err != nil || len(body) > 4096 {
		return errors.New("probe response exceeds its bound")
	}
	if err := s.send(conn, 1, map[string]any{
		"kind": "probe_result", "target": targetDigest,
		"status": response.StatusCode, "body": string(body),
	}); err != nil {
		return err
	}
	cancel, err := s.receive(conn, 2)
	if err != nil {
		return err
	}
	var payload struct {
		Kind string `json:"kind"`
	}
	if err := decodeJSON(cancel.Payload, &payload); err != nil || payload.Kind != "cancel" {
		return errors.New("expected explicit probe cancellation")
	}
	return nil
}

func runtimeProbe(locked bool) error {
	pythonDependencies := ""
	if locked {
		pip := exec.Command("/usr/bin/python3", "-I", "-m", "pip", "--isolated", "install",
			"--no-index", "--require-hashes", "--no-compile", "--disable-pip-version-check",
			"--target", "/scratch/pylibs", "--find-links", "/fixtures/python", "-r", "/fixtures/python/requirements.txt")
		pip.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch", "PIP_CONFIG_FILE=/dev/null"}
		pip.Stdin, pip.Stdout, pip.Stderr = os.Stdin, os.Stdout, os.Stderr
		if err := pip.Run(); err != nil {
			return fmt.Errorf("locked Python install: %w", err)
		}
		pythonDependencies = "import sys; sys.path.insert(0, '/scratch/pylibs'); " +
			"import jinja2, markupsafe._speedups as native; " +
			"assert native.__file__.endswith('.so'); " +
			"assert jinja2.Environment(autoescape=True).from_string('{{ value }}').render(value='<') == '&lt;'; "
	}
	python := exec.Command("/usr/bin/python3", "-I", "-c",
		pythonDependencies+"import sqlite3, zlib, ssl; c=sqlite3.connect('/scratch/state.db'); "+
			"c.execute('create table example(value integer)'); c.execute('insert into example values (7)'); "+
			"c.commit(); c.close(); c=sqlite3.connect('/scratch/state.db'); "+
			"assert c.execute('select value from example').fetchone()[0] == 7; "+
			"assert zlib.decompress(zlib.compress(b'fixture')) == b'fixture'; "+
			"assert ssl.OPENSSL_VERSION")
	python.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch"}
	python.Stdin, python.Stdout, python.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := python.Run(); err != nil {
		return fmt.Errorf("Python runtime probe: %w", err)
	}
	if err := os.MkdirAll("/scratch/packages/shared", 0700); err != nil {
		return err
	}
	if err := os.WriteFile("/scratch/packages/shared/index.ts",
		[]byte("export function add(a: number, b: number): number { return a + b }\n"), 0600); err != nil {
		return err
	}
	if err := os.WriteFile("/scratch/main.ts",
		[]byte("import {add} from './packages/shared/index'; if (add(2, 3) !== 5) throw new Error('fixture');\n"), 0600); err != nil {
		return err
	}
	workspace := map[string]string{
		"/scratch/package.json":                 `{"name":"probe","version":"1.0.0","private":true,"workspaces":["packages/shared"],"dependencies":{"@buildlens/shared":"file:packages/shared"}}`,
		"/scratch/packages/shared/package.json": `{"name":"@buildlens/shared","version":"1.0.0","main":"index.js"}`,
		"/scratch/packages/shared/index.js":     `exports.add = (a, b) => a + b;`,
		"/scratch/package-lock.json":            `{"name":"probe","version":"1.0.0","lockfileVersion":3,"requires":true,"packages":{"":{"name":"probe","version":"1.0.0","workspaces":["packages/shared"],"dependencies":{"@buildlens/shared":"file:packages/shared"}},"node_modules/@buildlens/shared":{"resolved":"packages/shared","link":true},"packages/shared":{"name":"@buildlens/shared","version":"1.0.0"}}}`,
	}
	for path, content := range workspace {
		if err := os.WriteFile(path, []byte(content), 0600); err != nil {
			return err
		}
	}
	if locked {
		for _, name := range []string{"package.json", "package-lock.json"} {
			data, err := os.ReadFile("/fixtures/" + name)
			if err != nil {
				return err
			}
			if err := os.WriteFile("/scratch/"+name, data, 0600); err != nil {
				return err
			}
		}
		archives, err := filepath.Glob("/fixtures/npm/*.tgz")
		if err != nil || len(archives) != 8 {
			return errors.New("locked npm artifacts unavailable")
		}
		args := []string{"/usr/lib/node_modules/npm/bin/npm-cli.js", "cache", "add", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", "--cache", "/scratch/npm-cache"}
		cache := exec.Command("/usr/bin/node", append(args, archives...)...)
		cache.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch"}
		cache.Stdin, cache.Stdout, cache.Stderr = os.Stdin, os.Stdout, os.Stderr
		if err := cache.Run(); err != nil {
			return fmt.Errorf("locked npm cache: %w", err)
		}
	}
	npm := exec.Command("/usr/bin/node", "/usr/lib/node_modules/npm/bin/npm-cli.js",
		"ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", "--cache", "/scratch/npm-cache")
	npm.Dir = "/scratch"
	npm.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch"}
	npm.Stdin, npm.Stdout, npm.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := npm.Run(); err != nil {
		return fmt.Errorf("frozen workspace installation: %w", err)
	}
	workspaceNode := exec.Command("/usr/bin/node", "-e",
		"if(require('@buildlens/shared').add(2,3)!==5)throw Error('workspace');")
	workspaceNode.Dir = "/scratch"
	workspaceNode.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch"}
	workspaceNode.Stdin, workspaceNode.Stdout, workspaceNode.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := workspaceNode.Run(); err != nil {
		return fmt.Errorf("workspace package resolution: %w", err)
	}
	if locked {
		dependencies := exec.Command("/usr/bin/node", "-e",
			"if(typeof require('chalk').green('fixture')!=='string')throw Error('transitive');"+
				"if(!require('esbuild').transformSync('let x: number = 1',{loader:'ts'}).code.includes('x = 1'))throw Error('native ARM64');")
		dependencies.Dir = "/scratch"
		dependencies.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch"}
		dependencies.Stdin, dependencies.Stdout, dependencies.Stderr = os.Stdin, os.Stdout, os.Stderr
		if err := dependencies.Run(); err != nil {
			return fmt.Errorf("locked transitive/native dependencies: %w", err)
		}
	}
	typescript := exec.Command("/usr/bin/node", "/usr/share/node_modules/typescript/bin/tsc",
		"--strict", "--target", "ES2020", "--module", "commonjs", "--outDir", "/scratch/compiled",
		"/scratch/main.ts")
	typescript.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch"}
	typescript.Stdin, typescript.Stdout, typescript.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := typescript.Run(); err != nil {
		return fmt.Errorf("TypeScript compile probe: %w", err)
	}
	node := exec.Command("/usr/bin/node", "/scratch/compiled/main.js")
	node.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch"}
	node.Stdin, node.Stdout, node.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := node.Run(); err != nil {
		return fmt.Errorf("TypeScript runtime probe: %w", err)
	}
	return nil
}

func blockVsock() error {
	const (
		noNewPrivs = 38
		setFilter  = 1
		threadSync = 1
		archARM64  = 0xc00000b7
		retKill    = 0x80000000
		retErrno   = 0x00050000
		retAllow   = 0x7fff0000
	)
	_, _, errno := syscall.Syscall6(syscall.SYS_PRCTL, noNewPrivs, 1, 0, 0, 0, 0)
	if errno != 0 {
		return errno
	}
	const loadWord, jumpEqual, returnValue = 0x20, 0x15, 0x06
	filter := []syscall.SockFilter{
		{Code: loadWord, K: 4}, // seccomp_data.arch
		{Code: jumpEqual, Jt: 1, K: archARM64},
		{Code: returnValue, K: retKill},
		{Code: loadWord, K: 0}, // seccomp_data.nr
		{Code: jumpEqual, Jf: 3, K: syscall.SYS_SOCKET},
		{Code: loadWord, K: 16}, // low word of seccomp_data.args[0]
		{Code: jumpEqual, Jf: 1, K: afVsock},
		{Code: returnValue, K: retErrno | uint32(syscall.EPERM)},
		{Code: returnValue, K: retAllow},
	}
	// Reject privileged escape and tracing operations even where a kernel
	// configuration might otherwise permit unprivileged namespace creation.
	denied := []uint32{
		syscall.SYS_MOUNT, syscall.SYS_UMOUNT2, syscall.SYS_PIVOT_ROOT, syscall.SYS_CHROOT,
		syscall.SYS_PTRACE, syscall.SYS_PROCESS_VM_READV, syscall.SYS_PROCESS_VM_WRITEV,
		syscall.SYS_UNSHARE, syscall.SYS_SETNS, syscall.SYS_BPF, syscall.SYS_PERF_EVENT_OPEN,
	}
	prefix := append([]syscall.SockFilter(nil), filter[:4]...)
	for _, number := range denied {
		prefix = append(prefix, syscall.SockFilter{Code: jumpEqual, Jf: 1, K: number},
			syscall.SockFilter{Code: returnValue, K: retErrno | uint32(syscall.EPERM)})
	}
	// clone3 flags live behind a pointer that classic seccomp cannot inspect.
	// ENOSYS makes libc fall back to clone. Permit ordinary threads and deny
	// every namespace flag on that inspectable fallback path.
	const clone3ARM64 = 435
	const namespaceFlags = 0x7e020000
	prefix = append(prefix,
		syscall.SockFilter{Code: jumpEqual, Jf: 1, K: clone3ARM64},
		syscall.SockFilter{Code: returnValue, K: retErrno | uint32(syscall.ENOSYS)},
		syscall.SockFilter{Code: jumpEqual, Jf: 4, K: syscall.SYS_CLONE},
		syscall.SockFilter{Code: loadWord, K: 16},
		syscall.SockFilter{Code: 0x45, Jf: 1, K: namespaceFlags},
		syscall.SockFilter{Code: returnValue, K: retErrno | uint32(syscall.EPERM)},
		syscall.SockFilter{Code: loadWord, K: 0},
	)
	filter = append(prefix, filter[4:]...)
	program := syscall.SockFprog{Len: uint16(len(filter)), Filter: &filter[0]}
	result, _, errno := syscall.Syscall(syscall.SYS_SECCOMP, setFilter, threadSync, uintptr(unsafe.Pointer(&program)))
	runtime.KeepAlive(filter)
	if errno != 0 {
		return errno
	}
	if result != 0 {
		return fmt.Errorf("workload filter rejected thread %d", result)
	}
	return nil
}

// Fixed trusted qualification, never a repository-supplied syscall program.
func workloadNamespaceProbe() error {
	for _, flag := range []uintptr{syscall.CLONE_NEWUSER, syscall.CLONE_NEWNET, syscall.CLONE_NEWNS,
		syscall.CLONE_NEWIPC, syscall.CLONE_NEWUTS, syscall.CLONE_NEWPID, 0x02000000} {
		pid, _, errno := syscall.RawSyscall6(syscall.SYS_CLONE, flag|uintptr(syscall.SIGCHLD), 0, 0, 0, 0, 0)
		if errno == 0 {
			if pid == 0 {
				syscall.RawSyscall(syscall.SYS_EXIT, 99, 0, 0)
			}
			var status syscall.WaitStatus
			_, _ = syscall.Wait4(int(pid), &status, 0, nil)
			return errors.New("workload namespace clone unexpectedly admitted")
		}
		if errno != syscall.EPERM {
			return fmt.Errorf("workload namespace filter returned %v", errno)
		}
	}
	_, _, errno := syscall.RawSyscall(435, 0, 0, 0)
	if errno != syscall.ENOSYS {
		return fmt.Errorf("workload clone3 fallback returned %v", errno)
	}
	ready, release, done := make(chan struct{}, 8), make(chan struct{}), make(chan struct{}, 8)
	for index := 0; index < 8; index++ {
		go func() {
			runtime.LockOSThread()
			defer runtime.UnlockOSThread()
			ready <- struct{}{}
			<-release
			done <- struct{}{}
		}()
	}
	for index := 0; index < 8; index++ {
		<-ready
	}
	close(release)
	for index := 0; index < 8; index++ {
		<-done
	}
	return nil
}
