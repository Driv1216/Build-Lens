// The initial managed stack smoke is a closed operator qualification. It is not
// a project execution endpoint and supplies no candidate-owned expectations.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"
)

var serviceStackDigest = hashText("buildlens-template09-stack-smoke.v2")

const pgUID = 65531
const pgBin = "/usr/libexec/postgresql17/"

func fixtureBackendEnvironment(migrate bool) []string {
	user, password := "app_fixture", "fixture-runtime-only"
	if migrate {
		user, password = "app_migrate", "fixture-migration-only"
	}
	return []string{"PATH=/usr/bin:/bin", "HOME=/scratch", "TMPDIR=/scratch", "PYTHONDONTWRITEBYTECODE=1",
		"PROJECT_NAME=BuildLens qualification", "ENVIRONMENT=local", "FRONTEND_HOST=http://app.guest:8080",
		"BACKEND_CORS_ORIGINS=[\"http://app.guest:8080\"]", "POSTGRES_SERVER=127.0.0.1", "POSTGRES_PORT=5432",
		"POSTGRES_DB=app", "POSTGRES_USER=" + user, "POSTGRES_PASSWORD=" + password,
		"SECRET_KEY=qualification-only-c7db0a75ea0618f0e72f4f04c174190d7c01c76030a61a76",
		"FIRST_SUPERUSER=smoke.owner@example.com", "FIRST_SUPERUSER_PASSWORD=QualificationOnly_17"}
}

func serviceActor(role string) error {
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
	if err := loopbackUp(); err != nil {
		return err
	}
	uid := pgUID
	if role == "backend" || role == "backend-migrate" {
		uid = 65534
		syscall.CloseOnExec(3)
		namespace := os.NewFile(3, "admitted-postgresql-namespace")
		bridge := exec.Command("/buildlens-supervisor", "--postgres-bridge")
		bridge.ExtraFiles = []*os.File{namespace}
		bridge.Stderr = os.Stderr
		bridge.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Pdeathsig: syscall.SIGKILL}
		if err := bridge.Start(); err != nil {
			return err
		}
		namespace.Close()
		ready := false
		for attempt := 0; attempt < 100; attempt++ {
			connection, err := net.DialTimeout("tcp", "127.0.0.1:5432", 20*time.Millisecond)
			if err == nil {
				connection.Close()
				ready = true
				break
			}
			time.Sleep(10 * time.Millisecond)
		}
		if !ready {
			return errors.New("admitted database bridge unavailable")
		}
	} else if role == "frontend" {
		uid = 65532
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
	if _, _, err := syscall.Syscall6(syscall.SYS_PRCTL, 4, 0, 0, 0, 0, 0); err != 0 {
		return err
	}
	if err := blockVsock(); err != nil {
		return err
	}
	run := func(args ...string) error {
		command := exec.Command(args[0], args[1:]...)
		command.Env = os.Environ()
		command.Dir = "/workspace"
		command.Stdout = os.Stdout
		command.Stderr = os.Stderr
		return command.Run()
	}
	switch role {
	case "postgres-init":
		if err := os.Mkdir("/scratch/socket", 0700); err != nil {
			return err
		}
		command := exec.Command(pgBin+"initdb", "-D", "/scratch/data", "--username=bootstrap", "--auth-local=trust", "--auth-host=scram-sha-256", "--encoding=UTF8", "--locale=C", "--no-instructions")
		command.Env = os.Environ()
		command.Dir = "/scratch"
		command.Stdout = os.Stderr
		command.Stderr = os.Stderr
		if err := command.Run(); err != nil {
			return err
		}
		hba := "local all bootstrap trust\nlocal app observer_fixture trust\nhost app app_migrate 127.0.0.1/32 scram-sha-256\nhost app app_fixture 127.0.0.1/32 scram-sha-256\nhost all all 0.0.0.0/0 reject\n"
		return os.WriteFile("/scratch/data/pg_hba.conf", []byte(hba), 0600)
	case "postgresql":
		return syscall.Exec(pgBin+"postgres", []string{pgBin + "postgres", "-D", "/scratch/data", "-k", "/scratch/socket", "-h", "127.0.0.1", "-p", "5432", "-c", "max_connections=20", "-c", "shared_buffers=32MB", "-c", "work_mem=2MB", "-c", "maintenance_work_mem=16MB", "-c", "huge_pages=off"}, os.Environ())
	case "sql-bootstrap":
		return run(pgBin+"psql", "-X", "-h", "/scratch/socket", "-U", "bootstrap", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", "CREATE ROLE app_migrate LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 2 PASSWORD 'fixture-migration-only'", "-c", "CREATE ROLE app_fixture LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 6 PASSWORD 'fixture-runtime-only'", "-c", "CREATE ROLE observer_fixture LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 2", "-c", "CREATE DATABASE app OWNER app_migrate", "-c", "REVOKE CONNECT ON DATABASE app FROM PUBLIC", "-c", "GRANT CONNECT ON DATABASE app TO app_migrate, app_fixture, observer_fixture")
	case "sql-grants":
		return run(pgBin+"psql", "-X", "-h", "/scratch/socket", "-U", "bootstrap", "-d", "app", "-v", "ON_ERROR_STOP=1", "-c", "REVOKE ALL ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO app_fixture, observer_fixture; GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO app_fixture; GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO app_fixture; GRANT SELECT ON ALL TABLES IN SCHEMA public TO observer_fixture; ALTER ROLE app_migrate NOLOGIN")
	case "sql-browser-item":
		return run(pgBin+"psql", "-X", "-h", "/scratch/socket", "-U", "observer_fixture", "-d", "app", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT title || '|' || description FROM public.item WHERE title = 'BuildLens scoped item'")
	case "sql-durable-item":
		data, err := os.ReadFile("/run/readback-title.json")
		if err != nil {
			return err
		}
		var title string
		if err := json.Unmarshal(data, &title); err != nil || len(title) == 0 || len(title) > 128 {
			return errors.New("invalid readback selector")
		}
		query := "SELECT json_build_object('count',count(*),'value',min(description))::text FROM public.item WHERE title = '" + strings.ReplaceAll(title, "'", "''") + "'"
		return run(pgBin+"psql", "-X", "-h", "/scratch/socket", "-U", "observer_fixture", "-d", "app", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SET standard_conforming_strings=on", "-c", query)
	case "sql-count-present", "sql-count-absent":
		return run(pgBin+"psql", "-X", "-h", "/scratch/socket", "-U", "observer_fixture", "-d", "app", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT count(*) FROM public.item WHERE title = 'Qualification smoke'")
	case "backend-migrate":
		for _, command := range []string{"from alembic.config import main; main(['upgrade','head'])", "import runpy; runpy.run_path('/workspace/app/initial_data.py',run_name='__main__')"} {
			if err := run("/usr/bin/python3", "-I", "-c", "import sys; sys.path[:0]=['/workspace','/scratch/pylibs']; "+command); err != nil {
				return err
			}
		}
		return nil
	case "backend":
		return syscall.Exec("/usr/bin/python3", []string{"python3", "-I", "-c", "import sys; sys.path[:0]=['/workspace','/scratch/pylibs']; import uvicorn; uvicorn.run('app.main:app',host='127.0.0.1',port=8000,access_log=False,server_header=False)"}, os.Environ())
	case "frontend":
		handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method != "GET" && r.Method != "HEAD" {
				http.Error(w, "denied", 405)
				return
			}
			relative := strings.TrimPrefix(r.URL.Path, "/")
			if relative == "" {
				relative = "index.html"
			}
			if !admittedPath(relative) {
				http.Error(w, "denied", 403)
				return
			}
			if _, err := os.Stat("/public/" + relative); err != nil {
				relative = "index.html"
			}
			http.ServeFile(w, r, "/public/"+relative)
		})
		return (&http.Server{Addr: "127.0.0.1:8080", Handler: handler, ReadTimeout: 2 * time.Second, WriteTimeout: 3 * time.Second, IdleTimeout: time.Second, MaxHeaderBytes: 8192}).ListenAndServe()
	}
	return errors.New("unregistered service operation")
}

// Only the backend namespace receives this fixed PostgreSQL route. The bridge
// has no destination parameter, DNS lookup, host transport or public control API.
func postgresBridge() error {
	if os.Getuid() != 0 {
		return errors.New("protected topology bridge required")
	}
	namespace := os.NewFile(3, "admitted-postgresql-namespace")
	syscall.CloseOnExec(3)
	defer namespace.Close()
	listener, err := net.Listen("tcp", "127.0.0.1:5432")
	if err != nil {
		return err
	}
	defer listener.Close()
	var mutex sync.Mutex
	connections := 0
	remaining := 8 * 1024 * 1024
	active := make(chan struct{}, 4)
	transfer := func(destination, source net.Conn) {
		buffer := make([]byte, 8192)
		for {
			n, err := source.Read(buffer)
			if n > 0 {
				mutex.Lock()
				remaining -= n
				allowed := remaining >= 0
				mutex.Unlock()
				if !allowed {
					return
				}
				if _, writeErr := destination.Write(buffer[:n]); writeErr != nil {
					return
				}
			}
			if err != nil {
				return
			}
		}
	}
	for {
		client, err := listener.Accept()
		if err != nil {
			return err
		}
		mutex.Lock()
		connections++
		allowed := connections <= 32
		mutex.Unlock()
		if !allowed {
			client.Close()
			continue
		}
		select {
		case active <- struct{}{}:
		default:
			client.Close()
			continue
		}
		go func() {
			defer func() { <-active }()
			defer client.Close()
			_ = client.SetDeadline(time.Now().Add(90 * time.Second))
			upstream, err := dialNamespaceTCP(context.Background(), namespace, 5432)
			if err != nil {
				return
			}
			defer upstream.Close()
			_ = upstream.SetDeadline(time.Now().Add(90 * time.Second))
			done := make(chan struct{}, 1)
			go func() { transfer(upstream, client); done <- struct{}{} }()
			transfer(client, upstream)
			upstream.Close()
			client.Close()
			<-done
		}()
	}
}

type profileActor struct {
	command    *exec.Cmd
	namespace  *os.File
	group      *os.File
	root, name string
	done       chan struct{}
	waitErr    error
	stopped    bool
	output     bytes.Buffer
}

func launchProfileActor(root, name, role string, pg *os.File) (*profileActor, error) {
	memory := 384 * 1024 * 1024
	if role == "backend" || role == "backend-migrate" {
		memory = 768 * 1024 * 1024
	}
	if role == "frontend" {
		memory = 128 * 1024 * 1024
	}
	group, err := profileCgroup(name, memory, 128)
	if err != nil {
		return nil, err
	}
	actor := &profileActor{root: root, name: name, group: group, done: make(chan struct{})}
	command := exec.Command("/buildlens-supervisor", "--service-actor", role)
	actor.command = command
	command.Dir = "/scratch"
	command.Env = []string{"PATH=/usr/bin:/bin", "HOME=/scratch", "TMPDIR=/scratch", "LANG=C.UTF-8"}
	if role == "backend" || role == "backend-migrate" {
		command.Env = fixtureBackendEnvironment(role == "backend-migrate")
		command.ExtraFiles = []*os.File{pg}
	}
	command.Stdout = &boundedGateWriter{target: &actor.output, remaining: 65536}
	command.Stderr = os.Stderr
	command.SysProcAttr = &syscall.SysProcAttr{Chroot: root, Cloneflags: syscall.CLONE_NEWPID | syscall.CLONE_NEWNS | syscall.CLONE_NEWNET | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS, Setpgid: true, Pdeathsig: syscall.SIGKILL, UseCgroupFD: true, CgroupFD: int(group.Fd())}
	if err := command.Start(); err != nil {
		group.Close()
		return nil, err
	}
	go func() { actor.waitErr = command.Wait(); close(actor.done) }()
	for attempt := 0; attempt < 100; attempt++ {
		actor.namespace, err = os.Open(fmt.Sprintf("/proc/%d/ns/net", command.Process.Pid))
		if err == nil {
			return actor, nil
		}
		select {
		case <-actor.done:
			group.Close()
			return nil, errors.New("service process exited before namespace admission")
		default:
			time.Sleep(10 * time.Millisecond)
		}
	}
	actor.stop()
	return nil, errors.New("service namespace unavailable")
}
func (actor *profileActor) stop() error {
	if actor.stopped {
		return nil
	}
	actor.stopped = true
	_ = os.WriteFile("/sys/fs/cgroup/profile-"+actor.name+"/cgroup.kill", []byte("1"), 0600)
	<-actor.done
	if actor.namespace != nil {
		actor.namespace.Close()
	}
	actor.group.Close()
	events, err := os.ReadFile("/sys/fs/cgroup/profile-" + actor.name + "/cgroup.events")
	if err != nil {
		return err
	}
	if !bytes.Contains(events, []byte("populated 0")) {
		return errors.New("service cgroup not empty")
	}
	return nil
}
func runProfilePhase(root, name, role string, pg *os.File) (string, error) {
	actor, err := launchProfileActor(root, name, role, pg)
	if err != nil {
		return "", err
	}
	defer actor.stop()
	select {
	case <-actor.done:
	case <-time.After(20 * time.Second):
		return "", errors.New("fixed service phase deadline")
	}
	if actor.waitErr != nil {
		return "", fmt.Errorf("%s: %w", role, actor.waitErr)
	}
	output := actor.output.String()
	if err := actor.stop(); err != nil {
		return "", err
	}
	return output, nil
}
func waitProfileReady(actor *profileActor, port int) error {
	for attempt := 0; attempt < 100; attempt++ {
		connection, err := dialNamespaceTCP(context.Background(), actor.namespace, port)
		if err == nil {
			connection.Close()
			return nil
		}
		select {
		case <-actor.done:
			return errors.New("registered service failed startup")
		default:
			time.Sleep(50 * time.Millisecond)
		}
	}
	return errors.New("registered service readiness deadline")
}

func freezeProfilePublic(root string) (map[string]string, error) {
	manifest, err := profileDistInventory(root)
	if err != nil {
		return nil, err
	}
	if err := syscall.Mount("tmpfs", root+"/public", "tmpfs", syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC, "size=32m,mode=755"); err != nil {
		return nil, err
	}
	for name, expected := range manifest {
		parent, base := filepath.Split(name)
		relative := "scratch/project/dist"
		if parent != "" {
			relative += "/" + strings.TrimSuffix(parent, "/")
		}
		directory, err := openProfileDirectory(root, relative)
		if err != nil {
			return nil, err
		}
		fd, err := syscall.Openat(int(directory.Fd()), base, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
		directory.Close()
		if err != nil {
			return nil, err
		}
		input := os.NewFile(uintptr(fd), "scoped-public-asset")
		data, err := io.ReadAll(io.LimitReader(input, 4*1024*1024+1))
		input.Close()
		if err != nil || hashText(string(data)) != expected {
			return nil, errors.New("public build output changed")
		}
		destination := root + "/public/" + name
		if err := os.MkdirAll(filepath.Dir(destination), 0755); err != nil {
			return nil, err
		}
		if err := os.WriteFile(destination, data, 0444); err != nil {
			return nil, err
		}
	}
	if err := syscall.Mount("", root+"/public", "", syscall.MS_REMOUNT|syscall.MS_RDONLY|syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC, ""); err != nil {
		return nil, err
	}
	return manifest, nil
}

func stackSmokeController(profileHash string) error { return stackController(profileHash, nil) }

func stackController(profileHash string, episode *serviceEpisode) error {
	started := time.Now()
	facts, err := prepareRegisteredServices(profileHash)
	if err != nil {
		return err
	}
	facts["version"] = "template09-stack-smoke-gate.v2"
	facts["episode_protocol"] = "browser-discrimination.v1"
	passwd, err := os.ReadFile(workloadRoot + "/etc/passwd")
	if err != nil {
		return err
	}
	if bytes.Contains(passwd, []byte(":65531:")) {
		return errors.New("managed database UID collision")
	}
	if err := os.WriteFile(workloadRoot+"/etc/passwd", append(passwd, []byte("buildlens-pg:x:65531:65531:BuildLens fixture database:/scratch:/bin/false\n")...), 0644); err != nil {
		return err
	}
	pgRoot, err := prepareProfileRoleRoot("postgresql", pgUID)
	if err != nil {
		return err
	}
	if _, err := runProfilePhase(pgRoot, "postgresql-init", "postgres-init", nil); err != nil {
		return err
	}
	pg, err := launchProfileActor(pgRoot, "postgresql-runtime", "postgresql", nil)
	if err != nil {
		return err
	}
	defer pg.stop()
	if err := waitProfileReady(pg, 5432); err != nil {
		return err
	}
	if _, err := runProfilePhase(pgRoot, "postgresql-observe", "sql-bootstrap", nil); err != nil {
		return err
	}
	backendRoot := "/run/services/backend"
	if _, err := runProfilePhase(backendRoot, "backend-migrate", "backend-migrate", pg.namespace); err != nil {
		return err
	}
	facts["migrations"] = true
	if _, err := runProfilePhase(pgRoot, "postgresql-observe", "sql-grants", nil); err != nil {
		return err
	}
	backend, err := launchProfileActor(backendRoot, "backend-runtime", "backend", pg.namespace)
	if err != nil {
		return err
	}
	defer backend.stop()
	if err := waitProfileReady(backend, 8000); err != nil {
		return err
	}
	if episode == nil {
		request := func(method, path, body, token string) (map[string]any, error) {
			if len(body) > 4096 || len(token) > 4096 || strings.ContainsAny(token, "\r\n") {
				return nil, errors.New("fixed smoke request bound")
			}
			transport := &http.Transport{Proxy: nil, DisableKeepAlives: true, ResponseHeaderTimeout: 2 * time.Second, DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
				if network != "tcp" || address != "api.guest:8000" {
					return nil, errors.New("unregistered smoke destination")
				}
				return dialNamespaceTCP(ctx, backend.namespace, 8000)
			}}
			defer transport.CloseIdleConnections()
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			req, err := http.NewRequestWithContext(ctx, method, "http://api.guest:8000"+path, strings.NewReader(body))
			if err != nil {
				return nil, err
			}
			if strings.HasPrefix(body, "{") {
				req.Header.Set("Content-Type", "application/json")
			} else {
				req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
			}
			if token != "" {
				req.Header.Set("Authorization", "Bearer "+token)
			}
			response, err := transport.RoundTrip(req)
			if err != nil {
				return nil, err
			}
			defer response.Body.Close()
			data, err := io.ReadAll(io.LimitReader(response.Body, 65537))
			if err != nil || len(data) > 65536 {
				return nil, errors.New("smoke response byte bound")
			}
			if response.StatusCode != 200 {
				return nil, fmt.Errorf("fixed smoke HTTP status %d at %s", response.StatusCode, path)
			}
			var value map[string]any
			if err := json.Unmarshal(data, &value); err != nil {
				return nil, err
			}
			return value, nil
		}
		credentials := url.Values{"username": {"smoke.owner@example.com"}, "password": {"QualificationOnly_17"}}.Encode()
		login, err := request("POST", "/api/v1/login/access-token", credentials, "")
		if err != nil {
			return err
		}
		token, ok := login["access_token"].(string)
		if !ok || token == "" {
			return errors.New("synthetic login did not issue credential")
		}
		user, err := request("GET", "/api/v1/users/me", "", token)
		if err != nil || user["email"] != "smoke.owner@example.com" {
			return errors.New("synthetic authentication assertion failed")
		}
		facts["authentication"] = true
		item, err := request("POST", "/api/v1/items/", `{"title":"Qualification smoke","description":"Independent setup smoke, outside scored scenarios"}`, token)
		if err != nil {
			return err
		}
		id, ok := item["id"].(string)
		if !ok || !uuidPattern.MatchString(id) {
			return errors.New("smoke item identifier invalid")
		}
		count, err := runProfilePhase(pgRoot, "postgresql-observe", "sql-count-present", nil)
		if err != nil || strings.TrimSpace(count) != "1" {
			return errors.New("independent datastore write assertion failed")
		}
		if _, err := request("GET", "/api/v1/items/"+id, "", token); err != nil {
			return err
		}
		if _, err := request("DELETE", "/api/v1/items/"+id, "", token); err != nil {
			return err
		}
		count, err = runProfilePhase(pgRoot, "postgresql-observe", "sql-count-absent", nil)
		if err != nil || strings.TrimSpace(count) != "0" {
			return errors.New("independent datastore cleanup assertion failed")
		}
		facts["data_operations"] = true
	}
	frontendRoot := "/run/services/frontend"
	publicManifest, err := freezeProfilePublic(frontendRoot)
	if err != nil {
		return err
	}
	frontend, err := launchProfileActor(frontendRoot, "frontend-runtime", "frontend", nil)
	if err != nil {
		return err
	}
	defer frontend.stop()
	if err := waitProfileReady(frontend, 8080); err != nil {
		return err
	}
	facts["frontend_ready"] = true
	if episode != nil {
		observation, err := runBrowserScenario(frontend.namespace, backend.namespace, frontendRoot, publicManifest, episode.Scenario)
		if err != nil {
			return err
		}
		if episode.Scenario.Restart != "none" {
			oldProcess := backend.command.Process.Pid
			if err := backend.stop(); err != nil {
				return err
			}
			if episode.Scenario.Restart == "datastore" {
				oldProcess = pg.command.Process.Pid
				if err := pg.stop(); err != nil {
					return err
				}
				// Only a protected, proven-empty old process group permits clearing
				// its stale PID/socket files before restarting this disposable store.
				for _, path := range []string{"/scratch/data/postmaster.pid", "/scratch/socket/.s.PGSQL.5432", "/scratch/socket/.s.PGSQL.5432.lock"} {
					if err := os.Remove(pgRoot + path); err != nil && !os.IsNotExist(err) {
						return err
					}
				}
				pg, err = launchProfileActor(pgRoot, "postgresql-runtime", "postgresql", nil)
				if err != nil {
					return err
				}
				defer pg.stop()
				if err := waitProfileReady(pg, 5432); err != nil {
					return err
				}
			}
			backend, err = launchProfileActor(backendRoot, "backend-runtime", "backend", pg.namespace)
			if err != nil {
				return err
			}
			defer backend.stop()
			if err := waitProfileReady(backend, 8000); err != nil {
				return err
			}
			newProcess := backend.command.Process.Pid
			if episode.Scenario.Restart == "datastore" {
				newProcess = pg.command.Process.Pid
			}
			selector, _ := json.Marshal(episode.Scenario.ReadbackTitle)
			if err := os.WriteFile(pgRoot+"/run/readback-title.json", selector, 0444); err != nil {
				return err
			}
			value, err := runProfilePhase(pgRoot, "postgresql-observe", "sql-durable-item", nil)
			if err != nil {
				return err
			}
			var readback struct {
				Count int     `json:"count"`
				Value *string `json:"value"`
			}
			// psql emits SET on its own line before the bounded JSON row.
			lines := strings.Split(strings.TrimSpace(value), "\n")
			if err := json.Unmarshal([]byte(lines[len(lines)-1]), &readback); err != nil || readback.Count < 0 || readback.Count > 1 || (readback.Value != nil && len(*readback.Value) > 1024) {
				return errors.New("independent persistence observation incomplete")
			}
			values, ok := observation["values"].(map[string]any)
			if !ok {
				return errors.New("browser values missing")
			}
			values["datastore"] = nil
			if readback.Value != nil {
				values["datastore"] = *readback.Value
			}
			observation["readback_count"] = readback.Count
			observation["restart"] = map[string]any{"target": episode.Scenario.Restart, "old_process": oldProcess, "new_process": newProcess, "old_cgroup_empty": true, "fresh_client": true}
		}
		for _, actor := range []*profileActor{frontend, backend, pg} {
			if err := actor.stop(); err != nil {
				return err
			}
		}
		return json.NewEncoder(os.Stdout).Encode(observation)
	}
	browser, err := templateBrowserSmoke(frontend.namespace, backend.namespace, frontendRoot, publicManifest)
	if err != nil {
		return err
	}
	value, err := runProfilePhase(pgRoot, "postgresql-observe", "sql-browser-item", nil)
	if err != nil || strings.TrimSpace(value) != "BuildLens scoped item|Controlled fixture value" {
		return errors.New("independent browser write assertion failed")
	}
	facts["browser_item_write"] = true
	facts["browser_login_view"] = true
	facts["browser"] = browser
	for _, actor := range []*profileActor{frontend, backend, pg} {
		if err := actor.stop(); err != nil {
			return err
		}
	}
	facts["stack_smoke"] = true
	facts["active_seconds"] = time.Since(started).Seconds()
	return json.NewEncoder(os.Stdout).Encode(facts)
}
