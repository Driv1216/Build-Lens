// Frozen native Verify episodes reuse the qualified managed-service composition.
package main

import (
	"bytes"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"syscall"
	"time"
)

var profileActionID = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,39}$`)

type browserLocator struct {
	By    string `json:"by"`
	Name  string `json:"name"`
	Role  string `json:"role"`
	Index *int   `json:"index"`
	Count int    `json:"count"`
}
type browserAction struct {
	ID      string          `json:"id"`
	Kind    string          `json:"kind"`
	Locator *browserLocator `json:"locator"`
	Value   string          `json:"value"`
}
type browserTraffic struct {
	Path          string `json:"path"`
	Method        string `json:"method"`
	Query         string `json:"query"`
	BodyDigest    string `json:"body_digest"`
	RequestBytes  int    `json:"request_bytes"`
	ResponseBytes int    `json:"response_bytes"`
	Requests      int    `json:"requests"`
	Authenticated bool   `json:"authenticated"`
}
type browserPrediction struct {
	Hypothesis string `json:"hypothesis"`
	Value      string `json:"value"`
	Strength   int    `json:"strength"`
}
type browserProbe struct {
	Action      browserAction       `json:"action"`
	Predictions []browserPrediction `json:"predictions"`
	Cost        int                 `json:"cost"`
	Optional    bool                `json:"optional"`
}
type browserExploration struct {
	Version      string         `json:"version"`
	ExpiresAt    time.Time      `json:"expires_at"`
	Probes       []browserProbe `json:"probes"`
	MaxProbes    int            `json:"max_probes"`
	PrefixGuards []string       `json:"prefix_guards"`
}
type visualCapture struct {
	Version string `json:"version"`
	Width int `json:"width"`
	Height int `json:"height"`
	DSF int `json:"dsf"`
	Target string `json:"target"`
	State string `json:"state"`
	Policy string `json:"policy"`
	Mask string `json:"mask"`
	Interaction string `json:"interaction"`
	Window int `json:"window_ms"`
	Event *string `json:"event"`
}
type browserScenario struct {
	Visual *visualCapture `json:"visual,omitempty"`
	ObservationMode string              `json:"observation_mode,omitempty"`
	Exploration     *browserExploration `json:"exploration,omitempty"`
	Capture         bool                `json:"capture,omitempty"`
	Version         string              `json:"version"`
	Fixture         string              `json:"fixture"`
	Actions         []browserAction     `json:"actions"`
	Traffic         []browserTraffic    `json:"traffic"`
	Restart         string              `json:"restart"`
	ReadbackTitle   string              `json:"readback_title"`
}
type serviceEpisode struct {
	Recipe      string          `json:"recipe"`
	Profile     string          `json:"profile"`
	Target      string          `json:"target"`
	Scenario    browserScenario `json:"scenario"`
	Seconds     int             `json:"seconds"`
	OutputBytes int             `json:"output_bytes"`
}

func (e *serviceEpisode) validate() error {
	if e.Scenario.ObservationMode != "" && e.Scenario.ObservationMode != "standard" && e.Scenario.ObservationMode != "fastapi_boundary.v1" {
		return errors.New("unknown observation variant")
	}
	if e.Recipe != "browser_scenario" || e.Profile != "template09" || e.Target != "backend/app/main.py" || e.Seconds < 1 || e.Seconds > 120 || e.OutputBytes < 8192 || (e.Scenario.Visual == nil && e.OutputBytes > 65536) || e.Scenario.Version != "template09-browser-scenario.v1" || e.Scenario.Fixture != "template09.synthetic-owner.v1" || len(e.Scenario.Actions) < 1 || len(e.Scenario.Actions) > 32 || len(e.Scenario.Traffic) > 24 || e.Scenario.Actions[0].Kind != "fixture_login" {
		return errors.New("unregistered service scenario")
	}
	if v := e.Scenario.Visual; v != nil {
		if e.OutputBytes != 393216 || v.Version != "visual-capture.v1" || v.Mask != "sensitive.v1" ||
			v.Width < 240 || v.Width > 2048 || v.Height < 240 || v.Height > 2048 ||
			v.DSF < 1 || v.DSF > 3 || v.Width*v.Height*v.DSF*v.DSF > 3100000 ||
			v.Width*v.DSF > 4096 || v.Height*v.DSF > 4096 || !profileActionID.MatchString(v.State) ||
			e.Scenario.Capture || e.Scenario.Exploration != nil || e.Scenario.Restart != "none" ||
			e.Scenario.ObservationMode == "fastapi_boundary.v1" {
			return errors.New("invalid visual envelope")
		}
		if v.Interaction != "observe" && v.Interaction != "pointer_trial" && v.Interaction != "tab" {
			return errors.New("unregistered interaction")
		}
		switch v.Policy {
		case "native", "reduced", "normalized":
			if v.Event != nil || v.Window != 0 { return errors.New("unexpected event") }
		case "transient":
			if v.Event == nil || *v.Event != e.Scenario.Actions[len(e.Scenario.Actions)-1].ID || v.Window < 1 || v.Window > 3000 { return errors.New("missing event") }
		default: return errors.New("unknown visual policy")
		}
		found := false
		for _, a := range e.Scenario.Actions {
			switch a.Kind {
			case "fixture_login", "navigate", "click", "dom", "wait":
			default: return errors.New("unsafe visual action")
			}
			if strings.Contains(a.Value,"?") { return errors.New("unsafe visual navigation") }
			if a.ID == v.Target {
				if a.Kind != "dom" || a.Locator == nil || a.Locator.By != "role" || a.Locator.Count != 1 ||
					!regexp.MustCompile("^(button|link|heading|status|cell)$").MatchString(a.Locator.Role) {
					return errors.New("visual target unavailable")
				}
				found = true
			}
		}
		for _, rule := range e.Scenario.Traffic { if rule.Query != "" { return errors.New("visual query denied") } }
		if !found { return errors.New("missing visual target") }
	}
	seen := map[string]bool{}
	observations := 0
	actions := append([]browserAction{}, e.Scenario.Actions...)
	if policy := e.Scenario.Exploration; policy != nil {
		if policy.Version != "browser-discrimination.v1" || !time.Now().Before(policy.ExpiresAt) || policy.MaxProbes < 1 || policy.MaxProbes > 6 || len(policy.Probes) < 1 || len(policy.Probes) > 24 || len(policy.PrefixGuards) > len(e.Scenario.Actions) {
			return errors.New("invalid exploration grant")
		}
		for _, guard := range policy.PrefixGuards {
			if !regexp.MustCompile(`^[a-f0-9]{64}$`).MatchString(guard) {
				return errors.New("invalid prefix guard")
			}
		}
		for _, probe := range policy.Probes {
			if probe.Action.Kind == "fixture_login" || probe.Cost < 1 || probe.Cost > 100 || len(probe.Predictions) > 8 {
				return errors.New("invalid concrete probe")
			}
			predictions := map[string]bool{}
			for _, prediction := range probe.Predictions {
				if !profileActionID.MatchString(prediction.Hypothesis) || predictions[prediction.Hypothesis] || !regexp.MustCompile(`^[a-f0-9]{64}$`).MatchString(prediction.Value) || prediction.Strength < 0 || prediction.Strength > 3 {
					return errors.New("invalid hypothesis prediction")
				}
				predictions[prediction.Hypothesis] = true
			}
			actions = append(actions, probe.Action)
		}
	}
	for _, a := range actions {
		if !profileActionID.MatchString(a.ID) || seen[a.ID] || len(a.Value) > 512 {
			return errors.New("invalid action identity")
		}
		seen[a.ID] = true
		switch a.Kind {
		case "fixture_login":
			if a.Locator != nil || a.Value != "" {
				return errors.New("fixture authority changed")
			}
		case "navigate":
			if a.Locator != nil || !strings.HasPrefix(a.Value, "/") || strings.HasPrefix(a.Value, "//") || strings.ContainsAny(a.Value, "\r\n\\#") {
				return errors.New("invalid navigation")
			}
		case "http", "console", "network":
			if a.Locator != nil || (a.Kind != "http" && a.Value != "") || (a.Kind == "http" && (!strings.HasPrefix(a.Value, "/api/v1/items/") || strings.Contains(a.Value, "..") || strings.ContainsAny(a.Value, "?#\\\r\n"))) {
				return errors.New("unregistered observation probe")
			}
		case "click", "fill", "select", "dom", "wait":
			if a.Locator == nil || len(a.Locator.Name) > 160 {
				return errors.New("missing semantic locator")
			}
			if a.Locator.By != "role" && a.Locator.By != "label" && a.Locator.By != "text" {
				return errors.New("unregistered locator")
			}
			if a.Locator.By == "role" && !strings.Contains("|button|link|textbox|cell|status|heading|combobox|", "|"+a.Locator.Role+"|") {
				return errors.New("unregistered role")
			}
			if a.Kind != "fill" && a.Kind != "select" && a.Value != "" {
				return errors.New("unexpected action value")
			}
			if a.Locator.Count < 1 || a.Locator.Count > 32 || (a.Locator.Index != nil && (*a.Locator.Index < 0 || *a.Locator.Index >= a.Locator.Count)) || (a.Locator.Index == nil && a.Locator.Count != 1) || (a.Locator.Name == "" && (a.Locator.By != "role" || a.Locator.Index == nil)) {
				return errors.New("unguarded locator")
			}
			if a.Kind == "dom" {
				observations++
			}
		default:
			return errors.New("unregistered browser action")
		}
	}
	if e.Scenario.Restart == "none" {
		if e.Scenario.ReadbackTitle != "" {
			return errors.New("unexpected restart parameters")
		}
	} else if (e.Scenario.Restart != "application" && e.Scenario.Restart != "datastore") || len(e.Scenario.ReadbackTitle) == 0 || len(e.Scenario.ReadbackTitle) > 128 || strings.ContainsAny(e.Scenario.ReadbackTitle, "\r\n\x00") {
		return errors.New("invalid independent readback target")
	}
	if observations == 0 {
		return errors.New("missing browser observation")
	}
	for _, r := range e.Scenario.Traffic {
		if !strings.HasPrefix(r.Path, "/api/v1/") || strings.Contains(r.Path, "..") || r.Path == "/api/v1/users/me" || r.Path == "/api/v1/login/access-token" {
			return errors.New("unregistered API envelope")
		}
	}
	return nil
}

func serviceEpisodeController(profile string) error {
	data, err := os.ReadFile("/buildlens-job/job.json")
	if err != nil {
		return err
	}
	var job jobDescriptor
	if err := decodeJSON(data, &job); err != nil {
		return err
	}
	if job.Service == nil {
		return errors.New("missing service scenario")
	}
	if job.Service.OutputBytes != job.OutputBytes { return errors.New("service output binding") }
	if err := job.Service.validate(); err != nil {
		return err
	}
	serviceSourceRoot = workloadRoot + "/workspace"
	return stackController(profile, job.Service)
}

var profileGroups = []string{"controller", "frontend-prepare", "backend-prepare", "postgresql-init", "postgresql-runtime", "postgresql-observe", "backend-migrate", "backend-runtime", "frontend-runtime"}

func stopEpisodeGroups() bool {
	paths := []string{"/sys/fs/cgroup/buildlens-browser-gate"}
	for _, name := range profileGroups {
		paths = append(paths, "/sys/fs/cgroup/profile-"+name)
	}
	for _, path := range paths {
		_ = os.WriteFile(path+"/cgroup.kill", []byte("1"), 0600)
	}
	for tries := 0; tries < 100; tries++ {
		empty := true
		for _, path := range paths {
			events, err := os.ReadFile(path + "/cgroup.events")
			if os.IsNotExist(err) {
				continue
			}
			if err != nil || !bytes.Contains(events, []byte("populated 0")) {
				empty = false
			}
		}
		if empty {
			return true
		}
		time.Sleep(10 * time.Millisecond)
	}
	return false
}

func (s *session) runServiceEpisode(conn *os.File, job jobDescriptor) error {
	if job.Service.OutputBytes != job.OutputBytes { return errors.New("service output binding") }
	if err := job.Service.validate(); err != nil {
		return err
	}
	group, err := profileCgroup("controller", 256*1024*1024, 64)
	if err != nil {
		return err
	}
	defer group.Close()
	cmd := exec.Command("/buildlens-supervisor", "--episode-controller", s.profile)
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	cmd.Stderr = os.Stderr
	var output bytes.Buffer
	cmd.Stdout = &boundedGateWriter{target: &output, remaining: job.OutputBytes}
	cmd.SysProcAttr = &syscall.SysProcAttr{Cloneflags: syscall.CLONE_NEWNS | syscall.CLONE_NEWNET | syscall.CLONE_NEWPID | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS, Setpgid: true, Pdeathsig: syscall.SIGKILL, UseCgroupFD: true, CgroupFD: int(group.Fd())}
	if err := cmd.Start(); err != nil {
		return err
	}
	defer stopEpisodeGroups()
	if err := s.send(conn, 0, map[string]any{"kind": "child_started", "child": cmd.Process.Pid}); err != nil {
		cmd.Process.Kill()
		cmd.Wait()
		return err
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	cancel := make(chan bool, 1)
	go func() {
		frame, err := s.receive(conn, 1)
		var body struct {
			Kind string `json:"kind"`
		}
		cancel <- err == nil && decodeJSON(frame.Payload, &body) == nil && body.Kind == "cancel"
	}()
	timer := time.NewTimer(time.Duration(job.Seconds) * time.Second)
	defer timer.Stop()
	outcome := "exit"
	code := 0
	select {
	case err = <-done:
		if err != nil {
			code = 1
		}
	case <-timer.C:
		outcome = "deadline"
		cmd.Process.Kill()
		<-done
	case <-cancel:
		outcome = "cancelled"
		cmd.Process.Kill()
		<-done
	}
	if !stopEpisodeGroups() {
		return errors.New("service episode cleanup unconfirmed")
	}
	sequence := 1
	data := output.Bytes()
	for len(data) > 0 {
		n := len(data)
		if n > 4096 {
			n = 4096
		}
		if err := s.send(conn, sequence, map[string]any{"kind": "output", "stream": "stdout", "data": base64.StdEncoding.EncodeToString(data[:n])}); err != nil {
			return err
		}
		sequence++
		data = data[n:]
	}
	if code != 0 {
		fmt.Fprintln(os.Stderr, "Protected service episode did not complete")
	}
	return s.send(conn, sequence, map[string]any{"kind": "child_exited", "child": cmd.Process.Pid, "outcome": outcome, "code": code, "truncated": false, "descendants_stopped": true})
}
