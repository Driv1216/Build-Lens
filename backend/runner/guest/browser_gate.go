// Fixed real-image qualification. This does not admit an application browser profile.
package main

import (
	"buildlens.local/guest/traffic"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

//go:embed browser_gate.py
var browserGateController []byte

//go:embed browser_observer.py
var browserObserver []byte

//go:embed browser_policy.py
var browserPolicy []byte

//go:embed browser_driver.py
var frozenBrowserController []byte

//go:embed template_browser.py
var templateBrowserController []byte

var browserDigest = hashText("buildlens-browser-renderer-gate.v1")

func hashText(text string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(text))) }

// The controller and browser have distinct identities, no inherited host-channel
// descriptors, a new PID/mount/network namespace and a separate read-only root.
func (s *session) runBrowserGate(conn io.Writer) error {
	if err := prepareBrowserRoot(browserGateController); err != nil {
		return err
	}
	_, serviceNamespace, stopService, err := startBrokerGateService()
	if err != nil {
		return err
	}
	defer serviceNamespace.Close()
	serviceStopped := false
	defer func() {
		if !serviceStopped {
			stopService()
		}
	}()
	cmd := exec.Command("/buildlens-supervisor", "--browser-controller")
	cmd.ExtraFiles = []*os.File{serviceNamespace}
	cgroup, err := browserGateCgroup()
	if err != nil {
		return err
	}
	defer cgroup.Close()
	cmd.SysProcAttr = &syscall.SysProcAttr{UseCgroupFD: true, CgroupFD: int(cgroup.Fd()), Cloneflags: syscall.CLONE_NEWPID | syscall.CLONE_NEWNS | syscall.CLONE_NEWNET | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS, Setpgid: true, Pdeathsig: syscall.SIGKILL}
	// The supervisor executable is available at the measured runtime path inside root.
	cmd.Path = "/buildlens-supervisor"
	cmd.Env = []string{"PATH=/usr/bin:/bin", "HOME=/run/controller", "LANG=C.UTF-8", "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright", "PYTHONDONTWRITEBYTECODE=1"}
	var captured bytes.Buffer
	cmd.Stdout = &boundedGateWriter{target: &captured, remaining: 16384}
	cmd.Stderr = os.Stderr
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
	case <-time.After(50 * time.Second):
		cmd.Process.Kill()
		err = <-done
		return errors.New("browser gate deadline")
	}
	if err != nil {
		return fmt.Errorf("protected browser gate: %w", err)
	}
	population, err := os.ReadFile("/sys/fs/cgroup/buildlens-browser-gate/cgroup.events")
	if err != nil {
		return err
	}
	if !bytes.Contains(population, []byte("populated 0")) {
		return errors.New("browser controller cgroup not empty")
	}
	stopService()
	serviceStopped = true
	servicePopulation, err := os.ReadFile("/sys/fs/cgroup/buildlens-workload/cgroup.events")
	if err != nil {
		return err
	}
	if !bytes.Contains(servicePopulation, []byte("populated 0")) {
		return errors.New("fixture service cgroup not empty")
	}
	var report map[string]any
	if err := decodeJSON(captured.Bytes(), &report); err != nil {
		return err
	}
	if report["renderer_isolation"] != true || report["browser_children_stopped"] != true || report["traffic_confined"] != true {
		return errors.New("browser isolation not observed")
	}
	return s.send(conn, 1, map[string]any{"kind": "child_exited", "child": cmd.Process.Pid, "outcome": "exit", "code": 0, "browser_gate": report, "cgroup_empty": true, "service_cgroup_empty": true})
}

type boundedGateWriter struct {
	target    io.Writer
	remaining int
}

func (w *boundedGateWriter) Write(data []byte) (int, error) {
	if len(data) > w.remaining {
		return 0, errors.New("gate capture exceeded")
	}
	n, e := w.target.Write(data)
	w.remaining -= n
	return n, e
}

func browserController(template bool) error {
	runtime.LockOSThread()
	if os.Getuid() != 0 {
		return errors.New("protected browser controller required")
	}
	syscall.CloseOnExec(3)
	if template {
		syscall.CloseOnExec(4)
	}
	if err := syscall.Mount("", "/", "", syscall.MS_PRIVATE|syscall.MS_REC, ""); err != nil {
		return err
	}
	// Move the measured mount onto the namespace root before chroot. A
	// standalone chroot forbids CLONE_NEWUSER, and initramfs rootfs cannot
	// be pivot_root'ed. This is switch_root's mount transition in a private
	// namespace. No path or inherited fd exposes the covered former root.
	if err := syscall.Chdir("/browser-disk"); err != nil {
		return fmt.Errorf("root cwd: %w", err)
	}
	if err := syscall.Mount(".", "/", "", syscall.MS_MOVE, ""); err != nil {
		return fmt.Errorf("move browser root: %w", err)
	}
	if err := syscall.Chroot("."); err != nil {
		return fmt.Errorf("install browser root: %w", err)
	}
	if err := syscall.Chdir("/"); err != nil {
		return err
	}
	if err := syscall.Mount("proc", "/proc", "proc", syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC, "hidepid=2"); err != nil {
		return err
	}
	if err := loopbackUp(); err != nil {
		return err
	}
	namespace := os.NewFile(3, "admitted-service-namespace")
	mode := "--browser-broker"
	if template {
		mode = "--template-browser-broker"
	}
	broker := exec.Command("/run/buildlens-launch", mode)
	broker.ExtraFiles = []*os.File{namespace}
	var backend *os.File
	if template {
		backend = os.NewFile(4, "admitted-backend-namespace")
		broker.ExtraFiles = append(broker.ExtraFiles, backend)
	}
	broker.Stderr = os.Stderr
	broker.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Pdeathsig: syscall.SIGKILL}
	if err := broker.Start(); err != nil {
		return err
	}
	namespace.Close()
	if backend != nil {
		backend.Close()
	}
	ready := false
	for attempt := 0; attempt < 50; attempt++ {
		connection, err := net.DialTimeout("tcp", "127.0.0.1:3128", 20*time.Millisecond)
		if err == nil {
			connection.Close()
			ready = true
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if !ready {
		return errors.New("protected broker readiness failed")
	}
	if err := browserFilter(); err != nil {
		return err
	}
	return syscall.Exec("/usr/bin/python3.12", []string{"python3.12", "-B", "/run/controller/gate.py"}, os.Environ())
}

func browserLauncher() error {
	runtime.LockOSThread()
	if os.Getuid() != 0 {
		return errors.New("protected browser launcher required")
	}
	profile := ""
	for _, arg := range os.Args[1:] {
		if strings.HasPrefix(arg, "--user-data-dir=") {
			if profile != "" {
				return errors.New("duplicate browser profile")
			}
			profile = strings.TrimPrefix(arg, "--user-data-dir=")
		}
	}
	if !regexp.MustCompile(`^/tmp/playwright_chromiumdev_profile-[A-Za-z0-9]+$`).MatchString(profile) {
		return errors.New("unregistered ephemeral profile path")
	}
	entry, err := os.Lstat(profile)
	if err != nil {
		return err
	}
	identity, ok := entry.Sys().(*syscall.Stat_t)
	if !ok || !entry.IsDir() || entry.Mode()&os.ModeSymlink != 0 || identity.Uid != 0 {
		return errors.New("browser profile ownership changed")
	}
	if err := os.Chown(profile, 65533, 65533); err != nil {
		return err
	}

	if err := syscall.Setgroups([]int{}); err != nil {
		return err
	}
	if err := syscall.Setgid(65533); err != nil {
		return err
	}
	if err := syscall.Setuid(65533); err != nil {
		return err
	}
	if err := browserFilter(); err != nil {
		return err
	}
	for _, path := range []string{"/run/controller/secret", "/proc/1/mem"} {
		file, err := os.Open(path)
		if err == nil {
			file.Close()
			return errors.New("browser read protected controller")
		}
		if !errors.Is(err, syscall.EACCES) && !errors.Is(err, syscall.EPERM) && !(path == "/proc/1/mem" && errors.Is(err, syscall.ENOENT)) {
			return fmt.Errorf("unexpected denied-path result: %w", err)
		}
	}
	if fd, err := syscall.Socket(afVsock, syscall.SOCK_STREAM, 0); err != syscall.EPERM {
		if err == nil {
			syscall.Close(fd)
		}
		return errors.New("browser vsock denial ineffective")
	}
	// Browser sockets see only its loopback broker. The service has its own
	// namespace; direct loopback and arbitrary DNS endpoints cannot be reached.
	for _, destination := range []string{"127.0.0.1:8080", "8.8.8.8:53"} {
		connection, err := net.DialTimeout("tcp", destination, 200*time.Millisecond)
		if err == nil {
			connection.Close()
			return errors.New("browser direct socket reached denied destination")
		}
		if !errors.Is(err, syscall.ECONNREFUSED) && !errors.Is(err, syscall.ENETUNREACH) && !errors.Is(err, syscall.EHOSTUNREACH) {
			return fmt.Errorf("unconfirmed direct socket denial: %w", err)
		}
	}
	// Check inherited descriptors as well as creation of new vsock sockets.
	descriptors, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		return err
	}
	for _, entry := range descriptors {
		fd, err := strconv.Atoi(entry.Name())
		if err != nil {
			return err
		}
		if family, socketErr := syscall.GetsockoptInt(fd, syscall.SOL_SOCKET, 39); socketErr == nil && family == afVsock {
			return errors.New("browser inherited host transport")
		}
		flags, _, errno := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), syscall.F_GETFD, 0)
		if errno == syscall.EBADF {
			continue
		}
		if errno != 0 {
			return errno
		}
		if fd > 4 && flags&syscall.FD_CLOEXEC == 0 {
			return errors.New("unexpected inherited browser descriptor")
		}
	}
	// Exactly one pinned Chromium path, never a model-selected executable.
	paths, err := filepath.Glob("/ms-playwright/chromium-*/chrome-linux-arm64/chrome")
	if err != nil || len(paths) != 1 {
		return errors.New("pinned Chromium executable missing")
	}
	args := append([]string{paths[0]}, os.Args[1:]...)
	for _, arg := range args {
		if arg == "--no-sandbox" {
			return errors.New("sandbox disabling flag denied")
		}
	}
	return syscall.Exec(paths[0], args, []string{"PATH=/usr/bin:/bin", "HOME=/tmp", "LANG=C.UTF-8"})
}

func browserFilter() error {
	const load, jump, ret = 0x20, 0x15, 0x06
	const deny = 0x00050000 | uint32(syscall.EPERM)
	if _, _, e := syscall.Syscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0); e != 0 {
		return e
	}
	filter := []syscall.SockFilter{{Code: load, K: 4}, {Code: jump, Jt: 1, K: 0xc00000b7}, {Code: ret, K: 0x80000000}, {Code: load, K: 0}}
	for _, nr := range []uint32{syscall.SYS_PTRACE, syscall.SYS_PROCESS_VM_READV, syscall.SYS_PROCESS_VM_WRITEV, syscall.SYS_SETNS, syscall.SYS_BPF, syscall.SYS_PERF_EVENT_OPEN} {
		filter = append(filter, syscall.SockFilter{Code: jump, Jf: 1, K: nr}, syscall.SockFilter{Code: ret, K: deny})
	}
	filter = append(filter, syscall.SockFilter{Code: jump, Jf: 3, K: syscall.SYS_SOCKET}, syscall.SockFilter{Code: load, K: 16}, syscall.SockFilter{Code: jump, Jf: 1, K: afVsock}, syscall.SockFilter{Code: ret, K: deny}, syscall.SockFilter{Code: ret, K: 0x7fff0000})
	program := syscall.SockFprog{Len: uint16(len(filter)), Filter: &filter[0]}
	_, _, err := syscall.Syscall(syscall.SYS_SECCOMP, 1, 1, uintptr(unsafe.Pointer(&program)))
	runtime.KeepAlive(filter)
	if err != 0 {
		return err
	}
	return nil
}

func browserGateCgroup() (*os.File, error) {
	const root = "/sys/fs/cgroup"
	if err := os.WriteFile(root+"/cgroup.subtree_control", []byte("+cpu +memory +pids"), 0600); err != nil {
		return nil, err
	}
	const directory = root + "/buildlens-browser-gate"
	if err := os.Mkdir(directory, 0700); err != nil {
		return nil, err
	}
	for name, value := range map[string]string{"memory.max": "2147483648", "memory.swap.max": "0", "pids.max": "256", "cpu.max": "200000 100000"} {
		if err := os.WriteFile(directory+"/"+name, []byte(value), 0600); err != nil {
			return nil, err
		}
	}
	return os.Open(directory)
}

func prepareBrowserRoot(script []byte) error {
	const root = "/browser-disk"
	if err := os.Mkdir(root, 0700); err != nil {
		return err
	}
	if err := syscall.Mount("/dev/vdb", root, "squashfs", syscall.MS_RDONLY|syscall.MS_NOSUID|syscall.MS_NODEV, ""); err != nil {
		return err
	}
	for _, item := range []struct {
		name, kind, opts string
		flags            uintptr
	}{
		{"run", "tmpfs", "size=64m,mode=755", syscall.MS_NOSUID | syscall.MS_NODEV},
		{"tmp", "tmpfs", "size=512m,mode=1777", syscall.MS_NOSUID | syscall.MS_NODEV},
		{"dev", "tmpfs", "size=64m,mode=755", syscall.MS_NOSUID},
	} {
		if err := syscall.Mount(item.kind, root+"/"+item.name, item.kind, item.flags, item.opts); err != nil {
			return err
		}
	}
	for _, item := range []struct {
		name  string
		minor uint32
	}{{"null", 3}, {"zero", 5}, {"random", 8}, {"urandom", 9}} {
		if err := syscall.Mknod(root+"/dev/"+item.name, syscall.S_IFCHR|0666, int(1<<8|item.minor)); err != nil {
			return err
		}
	}
	if err := os.Mkdir(root+"/dev/shm", 01777); err != nil {
		return err
	}
	if err := syscall.Mount("tmpfs", root+"/dev/shm", "tmpfs", syscall.MS_NOSUID|syscall.MS_NODEV, "size=64m,mode=1777"); err != nil {
		return err
	}
	if err := os.Mkdir(root+"/run/controller", 0700); err != nil {
		return err
	}
	if err := os.WriteFile(root+"/run/controller/gate.py", script, 0400); err != nil {
		return err
	}
	if err := os.WriteFile(root+"/run/controller/browser_policy.py", browserPolicy, 0400); err != nil {
		return err
	}
	if err := os.WriteFile(root+"/run/controller/browser_observer.py", browserObserver, 0400); err != nil {
		return err
	}
	if err := os.WriteFile(root+"/run/controller/secret", []byte("protected gate marker"), 0400); err != nil {
		return err
	}
	source, err := os.Open("/buildlens-supervisor")
	if err != nil {
		return err
	}
	defer source.Close()
	output, err := os.OpenFile(root+"/run/buildlens-launch", os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0555)
	if err != nil {
		return err
	}
	_, err = io.Copy(output, source)
	output.Close()
	if err != nil {
		return err
	}

	return nil
}

func templateBrowserSmoke(frontend, backend *os.File, publicRoot string, manifest map[string]string) (map[string]any, error) {
	return templateBrowserRun(frontend, backend, publicRoot, manifest, nil)
}
func runBrowserScenario(frontend, backend *os.File, publicRoot string, manifest map[string]string, scenario browserScenario) (map[string]any, error) {
	return templateBrowserRun(frontend, backend, publicRoot, manifest, &scenario)
}
func templateBrowserRun(frontend, backend *os.File, publicRoot string, manifest map[string]string, scenario *browserScenario) (map[string]any, error) {
	controller := templateBrowserController
	if scenario != nil {
		controller = frozenBrowserController
	}
	if err := prepareBrowserRoot(controller); err != nil {
		return nil, err
	}
	var rules []traffic.Rule
	for name := range manifest {
		info, err := os.Stat(publicRoot + "/public/" + name)
		if err != nil {
			return nil, err
		}
		if info.Size() > 1024*1024 {
			return nil, errors.New("template asset exceeds admitted response bound")
		}
		rules = append(rules, traffic.Rule{Origin: "http://app.guest:8080", Method: "GET", Path: "/" + name, BodyDigest: traffic.Hash(nil), ResponseBytes: int(info.Size()), Requests: 2})
	}
	index, err := os.Stat(publicRoot + "/public/index.html")
	if err != nil {
		return nil, err
	}
	for _, path := range []string{"/", "/login", "/items"} {
		rules = append(rules, traffic.Rule{Origin: "http://app.guest:8080", Method: "GET", Path: path, BodyDigest: traffic.Hash(nil), ResponseBytes: int(index.Size()), Requests: 2})
	}
	api := "http://api.guest:8000"
	loginBody := "password=QualificationOnly_17&username=smoke.owner%40example.com"
	rules = append(rules, traffic.Rule{Origin: api, Method: "POST", Path: "/api/v1/login/access-token", BodyDigest: traffic.Hash([]byte(loginBody)), BodyEncoding: "form", RequestBytes: 4096, ResponseBytes: 65536, Requests: 2, CaptureBearer: true})
	rules = append(rules, traffic.Rule{Origin: api, Method: "GET", Path: "/api/v1/users/me", BodyDigest: traffic.Hash(nil), ResponseBytes: 65536, Requests: 4, UseObservedBearer: true})
	if scenario == nil {
		for _, query := range []string{"skip=0&limit=100", "limit=100&skip=0"} {
			rules = append(rules, traffic.Rule{Origin: api, Method: "GET", Path: "/api/v1/items/", Query: query, BodyDigest: traffic.Hash(nil), ResponseBytes: 65536, Requests: 4, UseObservedBearer: true})
			rules = append(rules, traffic.Rule{Origin: api, Method: "OPTIONS", Path: "/api/v1/items/", Query: query, BodyDigest: traffic.Hash(nil), ResponseBytes: 4096, Requests: 4})
		}
		itemBody := `{"title":"BuildLens scoped item","description":"Controlled fixture value"}`
		rules = append(rules, traffic.Rule{Origin: api, Method: "POST", Path: "/api/v1/items/", BodyDigest: traffic.Hash([]byte(itemBody)), RequestBytes: 4096, ResponseBytes: 65536, Requests: 1, UseObservedBearer: true})
		for _, path := range []string{"/api/v1/login/access-token", "/api/v1/users/me", "/api/v1/items/"} {
			rules = append(rules, traffic.Rule{Origin: api, Method: "OPTIONS", Path: path, BodyDigest: traffic.Hash(nil), ResponseBytes: 4096, Requests: 4})
		}
	} else {
		for _, r := range scenario.Traffic {
			rules = append(rules, traffic.Rule{Origin: api, Method: r.Method, Path: r.Path, Query: r.Query, BodyDigest: r.BodyDigest, RequestBytes: r.RequestBytes, ResponseBytes: r.ResponseBytes, Requests: r.Requests, UseObservedBearer: r.Authenticated})
		}
		for _, path := range []string{"/api/v1/login/access-token", "/api/v1/users/me"} {
			rules = append(rules, traffic.Rule{Origin: api, Method: "OPTIONS", Path: path, BodyDigest: traffic.Hash(nil), ResponseBytes: 4096, Requests: 4})
		}
		encoded, err := json.Marshal(scenario)
		if err != nil {
			return nil, err
		}
		if err := os.WriteFile("/browser-disk/run/controller/scenario.json", encoded, 0400); err != nil {
			return nil, err
		}
	}
	data, err := json.Marshal(rules)
	if err != nil {
		return nil, err
	}
	if err := os.WriteFile("/browser-disk/run/controller/template-routes.json", data, 0400); err != nil {
		return nil, err
	}
	group, err := browserGateCgroup()
	if err != nil {
		return nil, err
	}
	defer group.Close()
	command := exec.Command("/buildlens-supervisor", "--template-browser-controller")
	command.ExtraFiles = []*os.File{frontend, backend}
	command.Env = []string{"PATH=/usr/bin:/bin", "HOME=/run/controller", "LANG=C.UTF-8", "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright", "PYTHONDONTWRITEBYTECODE=1"}
	command.SysProcAttr = &syscall.SysProcAttr{UseCgroupFD: true, CgroupFD: int(group.Fd()), Cloneflags: syscall.CLONE_NEWNS | syscall.CLONE_NEWNET | syscall.CLONE_NEWPID | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS, Setpgid: true, Pdeathsig: syscall.SIGKILL}
	var output bytes.Buffer
	maximum := 65536
	if scenario != nil && scenario.Visual != nil {
		maximum = 393216
	}
	command.Stdout = &boundedGateWriter{target: &output, remaining: maximum}
	command.Stderr = os.Stderr
	if err := command.Start(); err != nil {
		return nil, err
	}
	done := make(chan error, 1)
	go func() { done <- command.Wait() }()
	select {
	case err = <-done:
	case <-time.After(40 * time.Second):
		command.Process.Kill()
		<-done
		return nil, errors.New("template browser deadline")
	}
	if err != nil {
		return nil, fmt.Errorf("actual template browser: %w", err)
	}
	events, err := os.ReadFile("/sys/fs/cgroup/buildlens-browser-gate/cgroup.events")
	if err != nil || !bytes.Contains(events, []byte("populated 0")) {
		return nil, errors.New("template browser cgroup not empty")
	}
	var report map[string]any
	if err := decodeJSON(output.Bytes(), &report); err != nil {
		return nil, err
	}
	if report["renderer_isolation"] != true || report["browser_children_stopped"] != true || (scenario == nil && (report["login_view"] != true || report["item_visible"] != true)) || (scenario != nil && report["observer"] != "protected_browser") {
		return nil, errors.New("actual browser item journey not observed")
	}
	return report, nil
}
