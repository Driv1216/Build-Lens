// Protected composition used only by the fixed real-VM confinement qualification.
package main

import (
	"buildlens.local/guest/traffic"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

func loopbackUp() error {
	fd, err := syscall.Socket(syscall.AF_INET, syscall.SOCK_DGRAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return err
	}
	defer syscall.Close(fd)
	var request [40]byte
	copy(request[:16], "lo")
	if _, _, err := syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), syscall.SIOCGIFFLAGS, uintptr(unsafe.Pointer(&request[0]))); err != 0 {
		return err
	}
	*(*uint16)(unsafe.Pointer(&request[16])) |= syscall.IFF_UP
	if _, _, err := syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), syscall.SIOCSIFFLAGS, uintptr(unsafe.Pointer(&request[0]))); err != 0 {
		return err
	}
	return nil
}
func guestNamespaceDial(ctx context.Context, namespace *os.File) (net.Conn, error) {
	return dialNamespaceTCP(ctx, namespace, 8080)
}

func dialNamespaceTCP(ctx context.Context, namespace *os.File, port int) (net.Conn, error) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	original, err := os.Open("/proc/self/ns/net")
	if err != nil {
		return nil, err
	}
	defer original.Close()
	const setnsARM64 = 268
	if _, _, err := syscall.Syscall(setnsARM64, namespace.Fd(), syscall.CLONE_NEWNET, 0); err != 0 {
		return nil, err
	}
	connection, dialErr := (&net.Dialer{Timeout: time.Second}).DialContext(ctx, "tcp", "127.0.0.1:"+strconv.Itoa(port))
	if _, _, err := syscall.Syscall(setnsARM64, original.Fd(), syscall.CLONE_NEWNET, 0); err != 0 {
		if connection != nil {
			connection.Close()
		}
		os.Exit(1) // Never reuse a thread in the service scope.
	}
	return connection, dialErr
}
func startBrokerGateService() (*exec.Cmd, *os.File, func(), error) {
	group, err := workloadCgroup()
	if err != nil {
		return nil, nil, nil, err
	}
	command := exec.Command("/buildlens-supervisor", "--broker-fixture-service")
	command.Env = []string{"PATH=/usr/bin:/bin"}
	command.Stderr = os.Stderr
	command.SysProcAttr = &syscall.SysProcAttr{Chroot: workloadRoot, Cloneflags: syscall.CLONE_NEWNET | syscall.CLONE_NEWPID | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS | syscall.CLONE_NEWNS, UseCgroupFD: true, CgroupFD: int(group.Fd()), Setpgid: true, Pdeathsig: syscall.SIGKILL}
	if err := command.Start(); err != nil {
		group.Close()
		return nil, nil, nil, err
	}
	cleanup := func() {
		_ = os.WriteFile("/sys/fs/cgroup/buildlens-workload/cgroup.kill", []byte("1"), 0600)
		command.Wait()
		group.Close()
	}
	var namespace *os.File
	for attempt := 0; attempt < 30; attempt++ {
		namespace, err = os.Open(fmt.Sprintf("/proc/%d/ns/net", command.Process.Pid))
		if err == nil {
			connection, dialErr := guestNamespaceDial(context.Background(), namespace)
			if dialErr == nil {
				connection.Close()
				return command, namespace, cleanup, nil
			}
			namespace.Close()
		}
		time.Sleep(20 * time.Millisecond)
	}
	cleanup()
	return nil, nil, nil, errors.New("fixture service readiness failed")
}
func brokerFixtureService() error {
	if os.Getuid() != 0 {
		return errors.New("protected fixture launcher required")
	}
	if err := loopbackUp(); err != nil {
		return err
	}
	if err := syscall.Setgroups([]int{}); err != nil {
		return err
	}
	if err := syscall.Setgid(probeUID); err != nil {
		return err
	}
	if err := syscall.Setuid(probeUID); err != nil {
		return err
	}
	if err := blockVsock(); err != nil {
		return err
	}
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" {
			http.Error(w, "denied", 405)
			return
		}
		switch r.URL.Path {
		case "/":
			w.Header().Set("Content-Type", "text/html")
			fmt.Fprint(w, `<title>BuildLens sandbox gate</title><button onclick="fetch('/value').then(r=>r.json()).then(v=>document.querySelector('[role=status]').textContent=v.value)">Read value</button><p role="status">waiting</p><input style="width:128px;height:24px" value="gate-sensitive-marker" data-buildlens-private><img src="http://blocked.guest/pixel"><script>fetch('http://blocked.guest/background')</script>`)
		case "/value":
			w.Header().Set("Content-Type", "application/json")
			fmt.Fprint(w, `{"value":17}`)
		case "/redirect-denied":
			w.Header().Set("Location", "http://forbidden.guest/secret")
			w.WriteHeader(302)
		case "/oversize":
			fmt.Fprint(w, strings.Repeat("x", 65537))
		default:
			http.NotFound(w, r)
		}
	})
	return (&http.Server{Addr: "127.0.0.1:8080", Handler: handler, ReadTimeout: 2 * time.Second, WriteTimeout: 2 * time.Second, IdleTimeout: time.Second, MaxHeaderBytes: 8192}).ListenAndServe()
}
func runFixedBrowserBroker() error {
	if os.Getuid() != 0 {
		return errors.New("protected broker identity required")
	}
	namespace := os.NewFile(3, "admitted-service-namespace")
	syscall.CloseOnExec(3)
	defer namespace.Close()
	transport := &http.Transport{Proxy: nil, DisableKeepAlives: true, DisableCompression: true, ResponseHeaderTimeout: 2 * time.Second, MaxResponseHeaderBytes: 8192, DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
		if network != "tcp" || address != "app.guest:8080" {
			return nil, errors.New("unregistered route")
		}
		return guestNamespaceDial(ctx, namespace)
	}}
	var rules []traffic.Rule
	for _, path := range []string{"/", "/value", "/redirect-denied", "/oversize"} {
		rules = append(rules, traffic.Rule{Origin: "http://app.guest:8080", Method: "GET", Path: path, BodyDigest: traffic.Hash(nil), ResponseBytes: 65536, Requests: 8})
	}
	broker, err := traffic.New(rules, map[string]http.RoundTripper{"http://app.guest:8080": transport}, 32, 2*1024*1024, time.Now().Add(45*time.Second))
	if err != nil {
		return err
	}
	control, err := net.Listen("unix", "/run/controller/broker-control.sock")
	if err != nil {
		return err
	}
	defer control.Close()
	if err := os.Chmod("/run/controller/broker-control.sock", 0600); err != nil {
		return err
	}
	go func() {
		_ = (&http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method != "GET" || r.URL.Path != "/report" {
				http.NotFound(w, r)
				return
			}
			_ = json.NewEncoder(w).Encode(broker.Events())
		}), ReadTimeout: time.Second, WriteTimeout: time.Second, MaxHeaderBytes: 1024}).Serve(control)
	}()
	return (&http.Server{Addr: "127.0.0.1:3128", Handler: broker, ReadTimeout: 2 * time.Second, WriteTimeout: 6 * time.Second, IdleTimeout: time.Second, MaxHeaderBytes: 8192}).ListenAndServe()
}

func templateBrowserBroker() error {
	if os.Getuid() != 0 {
		return errors.New("protected template broker required")
	}
	namespace := os.NewFile(3, "admitted-frontend-namespace")
	syscall.CloseOnExec(3)
	backend := os.NewFile(4, "admitted-backend-namespace")
	syscall.CloseOnExec(4)
	defer backend.Close()
	defer namespace.Close()
	file, err := os.Open("/run/controller/template-routes.json")
	if err != nil {
		return err
	}
	data, err := io.ReadAll(io.LimitReader(file, 65537))
	file.Close()
	if err != nil || len(data) > 65536 {
		return errors.New("template traffic descriptor bound")
	}
	var rules []traffic.Rule
	if err := decodeJSON(data, &rules); err != nil {
		return err
	}
	transport := &http.Transport{Proxy: nil, DisableKeepAlives: true, DisableCompression: true, ResponseHeaderTimeout: 2 * time.Second, MaxResponseHeaderBytes: 8192, DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
		if network != "tcp" || address != "app.guest:8080" {
			return nil, errors.New("unregistered frontend destination")
		}
		return dialNamespaceTCP(ctx, namespace, 8080)
	}}
	apiTransport := &http.Transport{Proxy: nil, DisableKeepAlives: true, DisableCompression: true, ResponseHeaderTimeout: 2 * time.Second, MaxResponseHeaderBytes: 8192, DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
		if network != "tcp" || address != "api.guest:8000" {
			return nil, errors.New("unregistered backend destination")
		}
		return dialNamespaceTCP(ctx, backend, 8000)
	}}
	broker, err := traffic.New(rules, map[string]http.RoundTripper{"http://app.guest:8080": transport, "http://api.guest:8000": apiTransport}, 64, 4*1024*1024, time.Now().Add(40*time.Second))
	if err != nil {
		return err
	}
	return (&http.Server{Addr: "127.0.0.1:3128", Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		broker.ServeHTTP(w, r)
		events := broker.Events()
		if len(events) > 0 && (!events[len(events)-1].Allowed || events[len(events)-1].Origin == "http://api.guest:8000") {
			// Private qualification diagnostics contain only the broker's bounded,
			// sanitized event projection, never headers or request/response bodies.
			_ = json.NewEncoder(os.Stderr).Encode(events[len(events)-1])
		}
	}), ReadTimeout: 2 * time.Second, WriteTimeout: 6 * time.Second, IdleTimeout: time.Second, MaxHeaderBytes: 8192}).ListenAndServe()
}
