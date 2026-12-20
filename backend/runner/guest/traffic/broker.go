// Package traffic enforces frozen HTTP envelopes below a browser's event hooks.
// Route transports are supplied only by the protected namespace composition.
package traffic

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"mime/multipart"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

type Rule struct {
	CaptureBearer, UseObservedBearer        bool
	Origin, Method, Path, Query, BodyDigest string
	BodyEncoding                            string
	HeaderDigests                           map[string]string
	RequestBytes, ResponseBytes, Requests   int
}
type Event struct {
	Sequence                                            int
	Origin, Method, Path, RequestDigest, ResponseDigest string
	TargetDigest                                        string
	Status                                              int
	Allowed                                             bool
}
type Broker struct {
	rules                                          []Rule
	routes                                         map[string]http.RoundTripper
	mutex                                          sync.Mutex
	used                                           []int
	events                                         []Event
	requests, bytes, maximumRequests, maximumBytes int
	deadline                                       time.Time
	bearer                                         map[string]string
}

func Hash(data []byte) string { value := sha256.Sum256(data); return hex.EncodeToString(value[:]) }

func New(rules []Rule, routes map[string]http.RoundTripper, requests, maximumBytes int, deadline time.Time) (*Broker, error) {
	if len(rules) == 0 || len(rules) > 64 || requests < 1 || requests > 128 || maximumBytes < 1 || maximumBytes > 4*1024*1024 || deadline.IsZero() {
		return nil, errors.New("invalid broker bounds")
	}
	copied := make([]Rule, len(rules))
	registered := map[string]http.RoundTripper{}
	for index, rule := range rules {
		origin, err := url.Parse(rule.Origin)
		if err != nil || len(rule.Origin) > 256 || origin.Scheme != "http" || origin.User != nil || origin.Path != "" || origin.RawQuery != "" || origin.Fragment != "" || !strings.HasSuffix(origin.Hostname(), ".guest") || origin.String() != rule.Origin || routes[rule.Origin] == nil {
			return nil, errors.New("unregistered guest origin")
		}
		if rule.Method != "GET" && rule.Method != "POST" && rule.Method != "PUT" && rule.Method != "DELETE" && rule.Method != "PATCH" && rule.Method != "HEAD" && rule.Method != "OPTIONS" {
			return nil, errors.New("unregistered method")
		}
		parsed, err := url.ParseRequestURI(rule.Path)
		if err != nil || parsed.Path != rule.Path || parsed.RawPath != "" || parsed.RawQuery != "" || !strings.HasPrefix(rule.Path, "/") || len(rule.Path) > 1024 {
			return nil, errors.New("invalid exact path")
		}
		if len(rule.Query) > 4096 || strings.ContainsAny(rule.Query, "\r\n#") || rule.RequestBytes < 0 || rule.RequestBytes > 65536 || rule.ResponseBytes < 0 || rule.ResponseBytes > 1024*1024 || rule.Requests < 1 || rule.Requests > 64 {
			return nil, errors.New("invalid rule bounds")
		}
		if digest, err := hex.DecodeString(rule.BodyDigest); err != nil || len(digest) != 32 {
			return nil, errors.New("invalid body identity")
		}
		if rule.BodyEncoding != "" && (rule.BodyEncoding != "form" || rule.RequestBytes == 0 || rule.Method != "POST") {
			return nil, errors.New("invalid body encoding")
		}
		headers := map[string]string{}
		for name, value := range rule.HeaderDigests {
			canonical := http.CanonicalHeaderKey(name)
			if canonical != name || canonical == "Host" || canonical == "Proxy-Authorization" || canonical == "Connection" || canonical == "Transfer-Encoding" || canonical == "Content-Length" || canonical == "Trailer" || canonical == "Upgrade" || canonical == "Te" || canonical == "Proxy-Connection" || len(headers) >= 16 || len(name) == 0 || len(name) > 128 || strings.ContainsAny(name, " \t\r\n:") {
				return nil, errors.New("invalid admitted header")
			}
			if digest, err := hex.DecodeString(value); err != nil || len(digest) != 32 {
				return nil, errors.New("invalid header identity")
			}
			headers[name] = value
		}
		if rule.CaptureBearer && (rule.Method != "POST" || rule.RequestBytes == 0 || rule.UseObservedBearer) {
			return nil, errors.New("invalid credential source")
		}
		if rule.UseObservedBearer && headers["Authorization"] != "" {
			return nil, errors.New("ambiguous credential binding")
		}
		rule.HeaderDigests = headers
		copied[index] = rule
		registered[rule.Origin] = routes[rule.Origin]
	}
	for _, rule := range copied {
		if rule.UseObservedBearer {
			sources := 0
			for _, source := range copied {
				if source.Origin == rule.Origin && source.CaptureBearer {
					sources++
				}
			}
			if sources != 1 {
				return nil, errors.New("credential binding requires one same-origin source")
			}
		}
	}
	return &Broker{bearer: map[string]string{}, rules: copied, routes: registered, used: make([]int, len(rules)), maximumRequests: requests, maximumBytes: maximumBytes, deadline: deadline}, nil
}

func (b *Broker) Events() []Event {
	b.mutex.Lock()
	defer b.mutex.Unlock()
	return append([]Event(nil), b.events...)
}
func (b *Broker) deny(writer http.ResponseWriter, request *http.Request, status int) {
	b.mutex.Lock()
	if len(b.events) < 128 {
		target := ""
		if request.URL != nil {
			target = Hash([]byte(request.URL.String()))
		}
		b.events = append(b.events, Event{Sequence: len(b.events), Method: deniedMethod(request.Method), Status: status, TargetDigest: target})
	}
	b.mutex.Unlock()
	http.Error(writer, "Guest traffic denied", status)
}
func (b *Broker) ServeHTTP(writer http.ResponseWriter, request *http.Request) {
	b.mutex.Lock()
	b.requests++
	admitted := b.requests <= b.maximumRequests && time.Now().Before(b.deadline)
	b.mutex.Unlock()
	if !admitted {
		b.deny(writer, request, 429)
		return
	}

	// CONNECT, upgrades, ambiguous routing, encoded paths and arbitrary proxy
	// destinations never reach a route transport. There is no DNS fallback.
	if request.Method == "CONNECT" || request.URL == nil || request.URL.Scheme != "http" || request.URL.User != nil || request.URL.Fragment != "" || request.URL.RawPath != "" || request.Host != request.URL.Host || request.Header.Get("Upgrade") != "" || strings.Contains(strings.ToLower(request.Header.Get("Connection")), "upgrade") || request.Header.Get("Proxy-Authorization") != "" {
		b.deny(writer, request, 403)
		return
	}
	origin := "http://" + request.URL.Host
	b.mutex.Lock()
	if !time.Now().Before(b.deadline) {
		b.mutex.Unlock()
		b.deny(writer, request, 429)
		return
	}
	index := -1
	for i, rule := range b.rules {
		if rule.Origin == origin && rule.Method == request.Method && rule.Path == request.URL.Path && rule.Query == request.URL.RawQuery && b.used[i] < rule.Requests {
			index = i
			break
		}
	}
	if index < 0 {
		b.mutex.Unlock()
		b.deny(writer, request, 403)
		return
	}
	rule := b.rules[index]
	if b.bytes+rule.RequestBytes+rule.ResponseBytes > b.maximumBytes {
		b.mutex.Unlock()
		b.deny(writer, request, 429)
		return
	}
	// Reserve the entire response bound before dispatch. Rejected/uncertain traffic
	// retains its charge, including a service that sends too many bytes.
	b.bytes += rule.RequestBytes + rule.ResponseBytes
	b.used[index]++
	b.mutex.Unlock()
	requestOrigin := request.Header.Get("Origin")
	if requestOrigin != "" && b.routes[requestOrigin] == nil {
		b.deny(writer, request, 403)
		return
	}
	if rule.UseObservedBearer {
		b.mutex.Lock()
		expected := b.bearer[origin]
		b.mutex.Unlock()
		if expected == "" || !hmac.Equal([]byte(request.Header.Get("Authorization")), []byte(expected)) {
			b.deny(writer, request, 403)
			return
		}
	}
	for _, name := range []string{"Authorization", "Cookie"} {
		if value := request.Header.Get(name); value != "" && !(name == "Authorization" && rule.UseObservedBearer) && rule.HeaderDigests[name] != Hash([]byte(value)) {
			b.deny(writer, request, 403)
			return
		}
	}
	for name, expected := range rule.HeaderDigests {
		if Hash([]byte(strings.Join(request.Header.Values(name), "\x00"))) != expected {
			b.deny(writer, request, 403)
			return
		}
	}
	if request.ContentLength > int64(rule.RequestBytes) {
		b.deny(writer, request, 413)
		return
	}
	body, err := io.ReadAll(io.LimitReader(request.Body, int64(rule.RequestBytes)+1))
	identity, identityErr := bodyIdentity(body, request.Header.Get("Content-Type"), rule.BodyEncoding)
	if err != nil || identityErr != nil || len(body) > rule.RequestBytes || identity != rule.BodyDigest {
		b.deny(writer, request, 403)
		return
	}
	deadline := time.Now().Add(5 * time.Second)
	if b.deadline.Before(deadline) {
		deadline = b.deadline
	}
	ctx, cancel := context.WithDeadline(request.Context(), deadline)
	defer cancel()
	outbound, err := http.NewRequestWithContext(ctx, rule.Method, rule.Origin+rule.Path+querySuffix(rule.Query), strings.NewReader(string(body)))
	if err != nil {
		b.deny(writer, request, 403)
		return
	}
	for _, name := range []string{"Accept", "Content-Type"} {
		if value := request.Header.Get(name); len(value) <= 1024 {
			outbound.Header.Set(name, value)
		}
	}
	for name := range rule.HeaderDigests {
		outbound.Header[name] = append([]string(nil), request.Header.Values(name)...)
	}
	if rule.UseObservedBearer {
		outbound.Header.Set("Authorization", request.Header.Get("Authorization"))
	}
	if requestOrigin != "" {
		outbound.Header.Set("Origin", requestOrigin)
	}
	if rule.Method == "OPTIONS" {
		for _, name := range []string{"Access-Control-Request-Method", "Access-Control-Request-Headers"} {
			value := request.Header.Get(name)
			if len(value) > 256 {
				b.deny(writer, request, 403)
				return
			}
			outbound.Header.Set(name, value)
		}
	}
	response, err := b.routes[origin].RoundTrip(outbound)
	if err != nil || response == nil || response.Body == nil {
		b.deny(writer, request, 502)
		return
	}
	defer response.Body.Close()
	data, err := io.ReadAll(io.LimitReader(response.Body, int64(rule.ResponseBytes)+1))
	if err != nil || len(data) > rule.ResponseBytes || response.StatusCode == 101 {
		b.deny(writer, request, 502)
		return
	}
	if rule.CaptureBearer && response.StatusCode == 200 {
		var credential struct {
			AccessToken string `json:"access_token"`
		}
		if err := json.Unmarshal(data, &credential); err != nil || len(credential.AccessToken) == 0 || len(credential.AccessToken) > 4096 || strings.ContainsAny(credential.AccessToken, "\r\n\t ") {
			b.deny(writer, request, 502)
			return
		}
		b.mutex.Lock()
		b.bearer[origin] = "Bearer " + credential.AccessToken
		b.mutex.Unlock()
	}
	b.mutex.Lock()

	if len(b.events) < 128 {
		b.events = append(b.events, Event{Sequence: len(b.events), Origin: origin, Method: rule.Method, Path: rule.Path, RequestDigest: Hash(body), ResponseDigest: Hash(data), Status: response.StatusCode, Allowed: true})
	}
	b.mutex.Unlock()
	for _, name := range []string{"Content-Type", "Location"} {
		if value := response.Header.Get(name); len(value) <= 4096 {
			writer.Header().Set(name, value)
		}
	}
	if requestOrigin != "" && response.Header.Get("Access-Control-Allow-Origin") == requestOrigin {
		writer.Header().Set("Access-Control-Allow-Origin", requestOrigin)
		for _, name := range []string{"Access-Control-Allow-Credentials", "Access-Control-Allow-Methods", "Access-Control-Allow-Headers", "Access-Control-Expose-Headers"} {
			if value := response.Header.Get(name); len(value) <= 4096 {
				writer.Header().Set(name, value)
			}
		}
	}
	writer.Header().Set("Content-Security-Policy", "sandbox allow-scripts allow-same-origin allow-forms; frame-src 'none'; worker-src 'none'; object-src 'none'; base-uri 'none'; form-action 'self'")
	writer.Header().Set("X-Content-Type-Options", "nosniff")
	writer.Header().Set("Connection", "close")
	writer.WriteHeader(response.StatusCode)
	_, _ = writer.Write(data)
}

// Browser FormData chooses a fresh MIME boundary. Admission binds the exact
// unique string fields rather than that volatile delimiter; the original wire
// body still reaches the admitted service unchanged and is hashed in its event.
func bodyIdentity(body []byte, contentType, encoding string) (string, error) {
	if encoding == "" {
		return Hash(body), nil
	}
	media, parameters, err := mime.ParseMediaType(contentType)
	if err != nil {
		return "", err
	}
	fields := url.Values{}
	switch media {
	case "application/x-www-form-urlencoded":
		if len(parameters) != 0 {
			return "", errors.New("unexpected form parameters")
		}
		fields, err = url.ParseQuery(string(body))
		if err != nil {
			return "", err
		}
	case "multipart/form-data":
		boundary := parameters["boundary"]
		if len(parameters) != 1 || boundary == "" || len(boundary) > 70 || !strings.HasPrefix(string(body), "--"+boundary+"\r\n") || !strings.HasSuffix(string(body), "\r\n--"+boundary+"--\r\n") {
			return "", errors.New("unexpected multipart framing")
		}
		reader := multipart.NewReader(strings.NewReader(string(body)), boundary)
		for {
			part, err := reader.NextRawPart()
			if err == io.EOF {
				break
			}
			if err != nil {
				return "", err
			}
			kind, disposition, err := mime.ParseMediaType(part.Header.Get("Content-Disposition"))
			name := disposition["name"]
			if err != nil || kind != "form-data" || len(disposition) != 1 || name == "" || len(part.Header) != 1 || len(part.Header.Values("Content-Disposition")) != 1 || len(fields) >= 16 {
				part.Close()
				return "", errors.New("unexpected form part")
			}
			value, err := io.ReadAll(io.LimitReader(part, 4097))
			part.Close()
			if err != nil || len(value) > 4096 {
				return "", errors.New("form value limit")
			}
			fields[name] = append(fields[name], string(value))
		}
	default:
		return "", errors.New("unexpected form content type")
	}
	if len(fields) == 0 || len(fields) > 16 {
		return "", errors.New("form field count")
	}
	for name, values := range fields {
		if name == "" || len(name) > 128 || len(values) != 1 || len(values[0]) > 4096 {
			return "", errors.New("ambiguous form fields")
		}
	}
	return Hash([]byte(fields.Encode())), nil
}
func querySuffix(query string) string {
	if query == "" {
		return ""
	}
	return "?" + query
}

func deniedMethod(method string) string {
	if len(method) > 16 {
		return "unregistered"
	}
	return method
}
