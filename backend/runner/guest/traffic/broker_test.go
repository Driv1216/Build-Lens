package traffic

import (
	"bytes"
	"encoding/json"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestFormAdmissionIgnoresOnlyVolatileBoundaryAndFieldOrder(t *testing.T) {
	expected := Hash([]byte("password=fixture&username=owner%40example.com"))
	makeForm := func(boundary string, duplicate, extra, file bool) ([]byte, string) {
		var body bytes.Buffer
		writer := multipart.NewWriter(&body)
		if err := writer.SetBoundary(boundary); err != nil {
			t.Fatal(err)
		}
		_ = writer.WriteField("username", "owner@example.com")
		_ = writer.WriteField("password", "fixture")
		if duplicate {
			_ = writer.WriteField("username", "owner@example.com")
		}
		if extra {
			_ = writer.WriteField("extra", "value")
		}
		if file {
			p, _ := writer.CreateFormFile("upload", "file.txt")
			_, _ = p.Write([]byte("data"))
		}
		_ = writer.Close()
		return body.Bytes(), writer.FormDataContentType()
	}
	for _, boundary := range []string{"first-boundary", "another-boundary"} {
		body, media := makeForm(boundary, false, false, false)
		identity, err := bodyIdentity(body, media, "form")
		if err != nil || identity != expected {
			t.Fatal("exact form fields not admitted", err)
		}
	}
	if identity, err := bodyIdentity([]byte("username=owner%40example.com&password=fixture"), "application/x-www-form-urlencoded", "form"); err != nil || identity != expected {
		t.Fatal("equivalent URL-encoded fields rejected")
	}
	for _, variant := range []string{"duplicate", "extra", "file", "epilogue", "malformed"} {
		body, media := makeForm("bounded-boundary", variant == "duplicate", variant == "extra", variant == "file")
		if variant == "epilogue" {
			body = append(body, []byte("hidden data")...)
		}
		if variant == "malformed" {
			body = body[:len(body)-8]
		}
		if identity, err := bodyIdentity(body, media, "form"); err == nil && identity == expected {
			t.Fatalf("unexpected form content admitted: %s", variant)
		}
	}
}

func TestObservedBearerIsBoundToOneOriginAndNeverProjected(t *testing.T) {
	const api = "http://api.guest:8000"
	const app = "http://app.guest:8080"
	const secret = "private-fixture-token"
	calls := 0
	route := transport(func(r *http.Request) (*http.Response, error) {
		calls++
		body := "ok"
		if r.URL.Path == "/login" {
			body = `{"access_token":"` + secret + `"}`
		} else if r.Header.Get("Authorization") != "Bearer "+secret {
			t.Fatal("unbound credential dispatched")
		}
		return &http.Response{StatusCode: 200, Header: http.Header{"Access-Control-Allow-Origin": []string{app}}, Body: io.NopCloser(strings.NewReader(body))}, nil
	})
	rules := []Rule{
		{Origin: api, Method: "POST", Path: "/login", BodyDigest: Hash([]byte("fixture")), RequestBytes: 7, ResponseBytes: 128, Requests: 1, CaptureBearer: true},
		{Origin: api, Method: "GET", Path: "/items", BodyDigest: Hash(nil), ResponseBytes: 32, Requests: 8, UseObservedBearer: true},
		{Origin: app, Method: "GET", Path: "/", BodyDigest: Hash(nil), ResponseBytes: 32, Requests: 1},
	}
	b, err := New(rules, map[string]http.RoundTripper{api: route, app: route}, 16, 4096, time.Now().Add(time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	request := func(method, path, body, token, origin string) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, path, strings.NewReader(body))
		r.Header.Set("Authorization", token)
		r.Header.Set("Origin", origin)
		w := httptest.NewRecorder()
		b.ServeHTTP(w, r)
		return w
	}
	if request("GET", api+"/items", "", "Bearer "+secret, app).Code != 403 || calls != 0 {
		t.Fatal("credential used before observation")
	}
	if request("POST", api+"/login", "fixture", "", app).Code != 200 || calls != 1 {
		t.Fatal("login did not establish private binding")
	}
	for _, token := range []string{"", "Bearer other"} {
		if request("GET", api+"/items", "", token, app).Code != 403 || calls != 1 {
			t.Fatal("unobserved credential forwarded")
		}
	}
	if request("GET", api+"/items", "", "Bearer "+secret, "http://external.example").Code != 403 || calls != 1 {
		t.Fatal("unregistered CORS origin dispatched")
	}
	w := request("GET", api+"/items", "", "Bearer "+secret, app)
	if w.Code != 200 || calls != 2 || w.Header().Get("Access-Control-Allow-Origin") != app {
		t.Fatal("same-origin bearer binding failed")
	}
	if request("GET", app+"/", "", "Bearer "+secret, app).Code != 403 || calls != 2 {
		t.Fatal("credential escaped to another origin")
	}
	data, _ := json.Marshal(b.Events())
	if strings.Contains(string(data), secret) || strings.Contains(string(data), "Bearer") {
		t.Fatal("private credential in event projection")
	}
}

func TestCredentialRulesRejectCrossOriginSource(t *testing.T) {
	route := transport(func(r *http.Request) (*http.Response, error) { t.Fatal("unexpected dispatch"); return nil, nil })
	_, err := New([]Rule{
		{Origin: "http://auth.guest:8000", Method: "POST", Path: "/login", BodyDigest: Hash(nil), RequestBytes: 1, ResponseBytes: 32, Requests: 1, CaptureBearer: true},
		{Origin: "http://api.guest:8000", Method: "GET", Path: "/items", BodyDigest: Hash(nil), ResponseBytes: 32, Requests: 1, UseObservedBearer: true},
	}, map[string]http.RoundTripper{"http://auth.guest:8000": route, "http://api.guest:8000": route}, 8, 1024, time.Now().Add(time.Minute))
	if err == nil {
		t.Fatal("cross-origin credential source admitted")
	}
}

type transport func(*http.Request) (*http.Response, error)

func (f transport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func fixture(t *testing.T, maximum int) (*Broker, *int) {
	t.Helper()
	calls := new(int)
	route := transport(func(r *http.Request) (*http.Response, error) {
		*calls++
		return &http.Response{StatusCode: 200, Header: http.Header{"Content-Type": []string{"text/html"}}, Body: io.NopCloser(strings.NewReader("observed"))}, nil
	})
	broker, err := New([]Rule{{Origin: "http://app.guest:8080", Method: "GET", Path: "/value", BodyDigest: Hash(nil), ResponseBytes: 32, Requests: 8}}, map[string]http.RoundTripper{"http://app.guest:8080": route}, maximum, 128, time.Now().Add(time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	return broker, calls
}
func dispatch(b *Broker, method, url string) int {
	r := httptest.NewRequest(method, url, nil)
	w := httptest.NewRecorder()
	b.ServeHTTP(w, r)
	return w.Code
}
func TestEveryHopRequiresExactAdmission(t *testing.T) {
	for _, url := range []string{"http://external.example/value", "http://127.0.0.1:8080/value", "http://app.guest:8080/value?extra=1", "http://app.guest:8080/%76alue", "http://app.guest:8080/other"} {
		b, c := fixture(t, 8)
		if dispatch(b, "GET", url) != 403 || *c != 0 {
			t.Fatalf("destination escaped: %s", url)
		}
	}
	b, c := fixture(t, 8)
	if dispatch(b, "GET", "http://app.guest:8080/value") != 200 || *c != 1 {
		t.Fatal("admitted route did not execute")
	}
}
func TestInvalidAndSensitiveRequestsConsumeBudgetWithoutDispatch(t *testing.T) {
	b, c := fixture(t, 2)
	r := httptest.NewRequest("GET", "http://app.guest:8080/value", nil)
	r.Header.Set("Cookie", "secret")
	w := httptest.NewRecorder()
	b.ServeHTTP(w, r)
	if w.Code != 403 || *c != 0 {
		t.Fatal("unadmitted cookie released")
	}
	if dispatch(b, "CONNECT", "http://app.guest:8080/value") != 403 {
		t.Fatal("tunnel admitted")
	}
	if dispatch(b, "GET", "http://app.guest:8080/value") != 429 || *c != 0 {
		t.Fatal("denials bypassed request budget")
	}
	for _, e := range b.Events() {
		if strings.Contains(e.Path, "secret") || e.Allowed {
			t.Fatal("secret in projection")
		}
	}
}
func TestResponseBoundsReserveBeforeDispatchAndRejectOversize(t *testing.T) {
	b, c := fixture(t, 16)
	for i := 0; i < 4; i++ {
		if dispatch(b, "GET", "http://app.guest:8080/value") != 200 {
			t.Fatal("valid response refused")
		}
	}
	if dispatch(b, "GET", "http://app.guest:8080/value") != 429 || *c != 4 {
		t.Fatal("global byte envelope exceeded")
	}
	b, c = fixture(t, 8)
	b.routes["http://app.guest:8080"] = transport(func(r *http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 200, Header: http.Header{}, Body: io.NopCloser(strings.NewReader(strings.Repeat("x", 33)))}, nil
	})
	if dispatch(b, "GET", "http://app.guest:8080/value") != 502 {
		t.Fatal("oversize response released")
	}
}
func TestRedirectIsReturnedToBrowserAndNextHopRechecked(t *testing.T) {
	b, _ := fixture(t, 8)
	b.routes["http://app.guest:8080"] = transport(func(r *http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 302, Header: http.Header{"Location": []string{"http://external.example/steal"}}, Body: io.NopCloser(strings.NewReader(""))}, nil
	})
	if dispatch(b, "GET", "http://app.guest:8080/value") != 302 {
		t.Fatal("redirect fixture failed")
	}
	if dispatch(b, "GET", "http://external.example/steal") != 403 {
		t.Fatal("redirect target bypassed admission")
	}
}
