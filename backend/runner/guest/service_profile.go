// Registered service preparation. Project/package code always runs unprivileged,
// without host shares/NICs, in its own cgroup, filesystem and PID/network scopes.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
)

var servicePreparationDigest = hashText("buildlens-service-preparation-gate.v1")

const profileDisk = "/profile-disk"

var serviceSourceRoot = profileDisk + "/source"

type serviceProfileDescriptor struct {
	Version            string `json:"version"`
	ID                 string `json:"id"`
	Purpose            string `json:"purpose"`
	Commit             string `json:"commit"`
	SourceArchive      string `json:"source_archive"`
	PythonRequirements string `json:"python_requirements"`
	FrontendLock       string `json:"frontend_lock"`
	BackendLock        string `json:"backend_lock"`
}

func servicePreparationController(profileHash string) error {
	facts, err := prepareRegisteredServices(profileHash)
	if err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(facts)
}

func prepareRegisteredServices(profileHash string) (map[string]any, error) {
	if os.Getuid() != 0 {
		return nil, errors.New("protected service controller required")
	}
	if err := syscall.Mount("", "/", "", syscall.MS_PRIVATE|syscall.MS_REC, ""); err != nil {
		return nil, err
	}
	if err := syscall.Mount("proc", "/proc", "proc", syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC, "hidepid=2"); err != nil {
		return nil, err
	}
	if err := os.Mkdir(profileDisk, 0700); err != nil {
		return nil, err
	}
	if err := syscall.Mount("/dev/vdc", profileDisk, "squashfs", syscall.MS_RDONLY|syscall.MS_NOSUID|syscall.MS_NODEV, ""); err != nil {
		return nil, err
	}
	file, err := os.Open(profileDisk + "/profile.json")
	if err != nil {
		return nil, err
	}
	data, err := io.ReadAll(io.LimitReader(file, 65537))
	file.Close()
	if err != nil || len(data) > 65536 || hashText(string(data)) != profileHash {
		return nil, errors.New("registered service descriptor identity changed")
	}
	var profile serviceProfileDescriptor
	if err := json.Unmarshal(data, &profile); err != nil {
		return nil, err
	}
	if profile.Version != "template09-service-profile.v1" || profile.ID != "template09" || profile.Purpose != "qualification_only" || profile.Commit != "e4022a9502a6b61c857e3cbdaddc69e7219c9d53" || profile.SourceArchive != "f7ab9220d25c804623677877d621d7c945ca7a78aaac31d66631b6ea759db23b" {
		return nil, errors.New("unregistered service profile")
	}
	for path, expected := range map[string]string{"artifacts/python/requirements.txt": profile.PythonRequirements, "source/frontend/package-lock.json": profile.FrontendLock, "source/backend/uv.lock": profile.BackendLock} {
		input, err := os.Open(profileDisk + "/" + path)
		if err != nil {
			return nil, err
		}
		hash := sha256.New()
		_, err = io.Copy(hash, io.LimitReader(input, 8*1024*1024+1))
		input.Close()
		if err != nil || fmt.Sprintf("%x", hash.Sum(nil)) != expected {
			return nil, errors.New("profile dependency lock changed")
		}
	}
	if serviceSourceRoot != profileDisk+"/source" {
		for path, expected := range map[string]string{"frontend/package-lock.json": profile.FrontendLock, "backend/uv.lock": profile.BackendLock} {
			data, err := os.ReadFile(serviceSourceRoot + "/" + path)
			if err != nil || hashText(string(data)) != expected {
				return nil, errors.New("candidate dependency closure changed")
			}
		}
	}
	started := time.Now()
	facts := map[string]any{"version": "template09-preparation-gate.v1", "profile": profileHash}
	for _, role := range []string{"frontend", "backend"} {
		uid := uint32(65532)
		if role == "backend" {
			uid = 65534
		}
		root, err := prepareProfileRoleRoot(role, uid)
		if err != nil {
			return nil, err
		}
		group, err := profileCgroup(role+"-prepare", 1536*1024*1024, 192)
		if err != nil {
			return nil, err
		}
		cmd := exec.Command("/buildlens-supervisor", "--service-prepare", role)
		cmd.Dir = "/scratch"
		cmd.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch", "TMPDIR=/scratch", "PIP_CONFIG_FILE=/dev/null", "NODE_OPTIONS=--max-old-space-size=1024", "VITE_API_URL=http://api.guest:8000", "PYTHONDONTWRITEBYTECODE=1"}
		cmd.SysProcAttr = &syscall.SysProcAttr{Chroot: root, Cloneflags: syscall.CLONE_NEWNET | syscall.CLONE_NEWPID | syscall.CLONE_NEWNS | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS, Setpgid: true, Pdeathsig: syscall.SIGKILL, UseCgroupFD: true, CgroupFD: int(group.Fd())}
		var output bytes.Buffer
		cmd.Stdout = &boundedGateWriter{target: &output, remaining: 32768}
		cmd.Stderr = os.Stderr
		if err := cmd.Start(); err != nil {
			group.Close()
			return nil, err
		}
		done := make(chan error, 1)
		go func() { done <- cmd.Wait() }()
		select {
		case err = <-done:
		case <-time.After(100*time.Second - time.Since(started)):
			_ = os.WriteFile("/sys/fs/cgroup/profile-"+role+"-prepare/cgroup.kill", []byte("1"), 0600)
			<-done
			group.Close()
			return nil, errors.New("service preparation deadline")
		}
		group.Close()
		if err != nil {
			return nil, fmt.Errorf("%s registered preparation: %w", role, err)
		}
		events, err := os.ReadFile("/sys/fs/cgroup/profile-" + role + "-prepare/cgroup.events")
		if err != nil || !bytes.Contains(events, []byte("populated 0")) {
			return nil, errors.New("preparation cgroup not empty")
		}
		peak, err := os.ReadFile("/sys/fs/cgroup/profile-" + role + "-prepare/memory.peak")
		if err != nil {
			return nil, err
		}
		facts[role+"_peak_bytes"] = strings.TrimSpace(string(peak))
		if role == "frontend" {
			manifest, err := profileDistInventory(root)
			if err != nil {
				return nil, err
			}
			if _, ok := manifest["index.html"]; !ok {
				return nil, errors.New("frontend build omitted public entrypoint")
			}
			encoded, _ := json.Marshal(manifest)
			facts["frontend_assets"] = len(manifest)
			facts["frontend_inventory"] = hashText(string(encoded))
			facts["frontend_build"] = true
		} else {
			if strings.TrimSpace(output.String()) != "protected-import-check-complete" {
				return nil, errors.New("native Python import check missing")
			}
			facts["python_imports"] = true
		}
	}
	facts["active_seconds"] = time.Since(started).Seconds()
	return facts, nil
}

func profileCgroup(name string, memory int, pids int) (*os.File, error) {
	if strings.ContainsAny(name, "/\\.") {
		return nil, errors.New("invalid role cgroup")
	}
	if err := os.WriteFile("/sys/fs/cgroup/cgroup.subtree_control", []byte("+cpu +memory +pids"), 0600); err != nil {
		return nil, err
	}
	directory := "/sys/fs/cgroup/profile-" + name
	if err := os.Mkdir(directory, 0700); err != nil {
		if !errors.Is(err, os.ErrExist) {
			return nil, err
		}
		existing, readErr := os.ReadFile(directory + "/cgroup.events")
		if readErr != nil || !bytes.Contains(existing, []byte("populated 0")) {
			return nil, errors.New("role cgroup is already active")
		}
	}
	for field, value := range map[string]string{"memory.max": strconv.Itoa(memory), "memory.swap.max": "0", "pids.max": strconv.Itoa(pids), "cpu.max": "200000 100000"} {
		if err := os.WriteFile(directory+"/"+field, []byte(value), 0600); err != nil {
			return nil, err
		}
	}
	return os.Open(directory)
}

func prepareProfileRoleRoot(role string, uid uint32) (string, error) {
	if role != "frontend" && role != "backend" && role != "postgresql" {
		return "", errors.New("unregistered role")
	}
	for _, name := range []string{"tmp", "run", "workspace", "proc", "public"} {
		if err := os.MkdirAll(workloadRoot+"/"+name, 0755); err != nil {
			return "", err
		}
	}
	if err := os.MkdirAll("/run/services", 0700); err != nil {
		return "", err
	}
	root := "/run/services/" + role
	if err := os.Mkdir(root, 0700); err != nil {
		return "", err
	}
	if err := syscall.Mount(workloadRoot, root, "", syscall.MS_BIND|syscall.MS_REC, ""); err != nil {
		return "", err
	}
	for _, name := range []string{"scratch", "tmp", "run", "fixtures", "workspace"} {
		if err := syscall.Mount("tmpfs", root+"/"+name, "tmpfs", syscall.MS_NOSUID|syscall.MS_NODEV, "size=1536m,mode=755"); err != nil {
			return "", err
		}
	}
	if err := os.Chown(root+"/scratch", int(uid), int(uid)); err != nil {
		return "", err
	}
	if role != "postgresql" {
		source := serviceSourceRoot + "/" + role
		if err := syscall.Mount(source, root+"/workspace", "", syscall.MS_BIND|syscall.MS_REC, ""); err != nil {
			return "", err
		}
	}
	if role == "frontend" {
		if err := os.Mkdir(root+"/fixtures/npm", 0755); err != nil {
			return "", err
		}
		if err := syscall.Mount(profileDisk+"/artifacts/npm", root+"/fixtures/npm", "", syscall.MS_BIND|syscall.MS_REC, ""); err != nil {
			return "", err
		}
		if err := os.WriteFile(root+"/fixtures/package-lock.json", nil, 0444); err != nil {
			return "", err
		}
		if err := syscall.Mount(profileDisk+"/source/frontend/package-lock.json", root+"/fixtures/package-lock.json", "", syscall.MS_BIND, ""); err != nil {
			return "", err
		}
	} else if role == "backend" {
		if err := os.Mkdir(root+"/fixtures/python", 0755); err != nil {
			return "", err
		}
		if err := syscall.Mount(profileDisk+"/artifacts/python", root+"/fixtures/python", "", syscall.MS_BIND|syscall.MS_REC, ""); err != nil {
			return "", err
		}
	}
	return root, nil
}

func servicePrepare(role string) error {
	runtime.LockOSThread()
	if os.Getuid() != 0 {
		return errors.New("protected service launcher required")
	}
	if err := syscall.Mount("", "/", "", syscall.MS_PRIVATE|syscall.MS_REC, ""); err != nil {
		return err
	}
	if err := syscall.Mount("proc", "/proc", "proc", syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC, "hidepid=2"); err != nil {
		return err
	}
	uid := 65532
	if role == "backend" {
		uid = 65534
	} else if role != "frontend" {
		return errors.New("unregistered preparation role")
	}
	if err := syscall.Setgroups([]int{}); err != nil {
		return err
	}
	if err := syscall.Setgid(uid); err != nil {
		return err
	}
	if err := syscall.Setuid(uid); err != nil {
		return err
	}
	if err := blockVsock(); err != nil {
		return err
	}
	run := func(directory string, args ...string) error {
		cmd := exec.Command(args[0], args[1:]...)
		cmd.Dir = directory
		cmd.Env = os.Environ()
		cmd.Stdout = os.Stderr
		cmd.Stderr = os.Stderr
		return cmd.Run()
	}
	if role == "frontend" {
		workspace, err := provisionSealed("npm_locked", "package-lock.json")
		if err != nil {
			return err
		}
		if err := run(workspace, "/usr/bin/node", workspace+"/node_modules/typescript/bin/tsc", "-p", "tsconfig.build.json"); err != nil {
			return err
		}
		if err := run(workspace, "/usr/bin/node", workspace+"/node_modules/vite/bin/vite.js", "build"); err != nil {
			return err
		}
		return nil
	}
	if err := run("/scratch", "/usr/bin/python3", "-I", "-m", "pip", "--isolated", "install", "--no-index", "--require-hashes", "--only-binary=:all:", "--no-compile", "--disable-pip-version-check", "--target", "/scratch/pylibs", "--find-links", "/fixtures/python", "-r", "/fixtures/python/requirements.txt"); err != nil {
		return err
	}
	command := exec.Command("/usr/bin/python3", "-I", "-c", "import sys; sys.path.insert(0,'/scratch/pylibs'); import fastapi,pydantic_core,psycopg,lxml.etree; print('protected-import-check-complete')")
	command.Env = os.Environ()
	command.Dir = "/scratch"
	command.Stdout = os.Stdout
	command.Stderr = os.Stderr
	return command.Run()
}

// An untrusted build can plant absolute symlinks in any output ancestor. Open
// every component from a held role-root fd; never resolve its paths as supervisor.
func openProfileDirectory(root, relative string) (*os.File, error) {
	if !admittedPath(relative) {
		return nil, errors.New("invalid scoped profile path")
	}
	fd, err := syscall.Open(root, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	for _, part := range strings.Split(relative, "/") {
		next, err := syscall.Openat(fd, part, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
		syscall.Close(fd)
		if err != nil {
			return nil, err
		}
		fd = next
	}
	return os.NewFile(uintptr(fd), "scoped-profile-directory"), nil
}
func profileDistInventory(root string) (map[string]string, error) {
	directory, err := openProfileDirectory(root, "scratch/project/dist")
	if err != nil {
		return nil, err
	}
	defer directory.Close()
	result := map[string]string{}
	total := int64(0)
	visited := 0
	var visit func(*os.File, string) error
	visit = func(directory *os.File, prefix string) error {
		names, err := directory.Readdirnames(-1)
		if err != nil {
			return err
		}
		for _, name := range names {
			visited++
			if visited > 512 || strings.Count(prefix, "/") > 16 || len(prefix) > 1024 {
				return errors.New("public inventory traversal bound")
			}
			if strings.HasPrefix(name, ".") || !admittedPath(name) || strings.Contains(name, "/") {
				return errors.New("unsupported public asset path")
			}
			path := name
			if prefix != "" {
				path = prefix + "/" + name
			}
			fd, err := syscall.Openat(int(directory.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC|syscall.O_NONBLOCK, 0)
			if err != nil {
				return err
			}
			file := os.NewFile(uintptr(fd), "scoped-profile-asset")
			var info syscall.Stat_t
			if err := syscall.Fstat(fd, &info); err != nil {
				file.Close()
				return err
			}
			if info.Mode&syscall.S_IFMT == syscall.S_IFDIR {
				err = visit(file, path)
				file.Close()
				if err != nil {
					return err
				}
				continue
			}
			if info.Mode&syscall.S_IFMT != syscall.S_IFREG || info.Nlink != 1 || info.Size > 4*1024*1024 || len(result) >= 128 {
				file.Close()
				return errors.New("unsupported public asset object")
			}
			total += info.Size
			if total > 16*1024*1024 {
				file.Close()
				return errors.New("public asset byte bound")
			}
			hash := sha256.New()
			_, err = io.Copy(hash, file)
			file.Close()
			if err != nil {
				return err
			}
			result[path] = fmt.Sprintf("%x", hash.Sum(nil))
		}
		return nil
	}
	return result, visit(directory, "")
}

func (s *session) runServicePreparationGate(conn io.Writer) error {
	group, err := profileCgroup("controller", 256*1024*1024, 64)
	if err != nil {
		return err
	}
	defer group.Close()
	mode := "--service-controller"
	if s.request == serviceStackDigest {
		mode = "--stack-controller"
	}
	cmd := exec.Command("/buildlens-supervisor", mode, s.profile)
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	cmd.Stderr = os.Stderr
	var output bytes.Buffer
	cmd.Stdout = &boundedGateWriter{target: &output, remaining: 16384}
	cmd.SysProcAttr = &syscall.SysProcAttr{Cloneflags: syscall.CLONE_NEWNS | syscall.CLONE_NEWNET | syscall.CLONE_NEWPID | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS, Setpgid: true, Pdeathsig: syscall.SIGKILL, UseCgroupFD: true, CgroupFD: int(group.Fd())}
	if err := cmd.Start(); err != nil {
		return err
	}
	if err := s.send(conn, 0, map[string]any{"kind": "child_started", "child": cmd.Process.Pid}); err != nil {
		cmd.Process.Kill()
		cmd.Wait()
		return err
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case err = <-done:
	case <-time.After(110 * time.Second):
		cmd.Process.Kill()
		<-done
		return errors.New("profile controller deadline")
	}
	if err != nil {
		return fmt.Errorf("protected service preparation: %w", err)
	}
	groups := []string{"controller", "frontend-prepare", "backend-prepare"}
	if s.request == serviceStackDigest {
		groups = append(groups, "postgresql-init", "postgresql-runtime", "postgresql-observe", "backend-migrate", "backend-runtime", "frontend-runtime")
	}
	for _, name := range groups {
		events, err := os.ReadFile("/sys/fs/cgroup/profile-" + name + "/cgroup.events")
		if err != nil || !bytes.Contains(events, []byte("populated 0")) {
			return errors.New("profile cgroup still populated")
		}
	}
	var report map[string]any
	if err := decodeJSON(output.Bytes(), &report); err != nil {
		return err
	}
	if report["frontend_build"] != true || report["python_imports"] != true || report["profile"] != s.profile {
		return errors.New("service preparation facts unavailable")
	}
	if s.request == serviceStackDigest && (report["stack_smoke"] != true || report["migrations"] != true || report["authentication"] != true || report["data_operations"] != true || report["frontend_ready"] != true || report["browser_login_view"] != true || report["browser_item_write"] != true) {
		return errors.New("registered stack facts unavailable")
	}
	if s.request == serviceStackDigest {
		events, err := os.ReadFile("/sys/fs/cgroup/buildlens-browser-gate/cgroup.events")
		if err != nil || !bytes.Contains(events, []byte("populated 0")) {
			return errors.New("template browser cgroup still populated")
		}
	}
	return s.send(conn, 1, map[string]any{"kind": "child_exited", "child": cmd.Process.Pid, "outcome": "exit", "code": 0, "cgroup_empty": true, "service_preparation_gate": report})
}
