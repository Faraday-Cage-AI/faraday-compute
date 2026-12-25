package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// These tests run the whole inference path (validation, admission, dispatch to
// a fake upstream, settlement) against a migrated Postgres. The fake upstream
// is an httptest server speaking the OpenAI chat protocol, so no provider is
// ever called and every failure mode can be produced on purpose.

const inferenceKeyEnv = "FAR76_TEST_KEY"

// fakeUpstream is a scripted provider. Each request is counted; handler
// decides what the provider does.
type fakeUpstream struct {
	*httptest.Server
	calls   atomic.Int64
	mu      sync.Mutex
	headers []http.Header
	bodies  []string
}

func newFake(t *testing.T, handler func(w http.ResponseWriter, r *http.Request, body string)) *fakeUpstream {
	t.Helper()
	f := &fakeUpstream{}
	f.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		f.calls.Add(1)
		f.mu.Lock()
		f.headers = append(f.headers, r.Header.Clone())
		f.bodies = append(f.bodies, string(raw))
		f.mu.Unlock()
		handler(w, r, string(raw))
	}))
	t.Cleanup(f.Close)
	return f
}

func completionReply(text string) string {
	return `{"id":"cmpl-1","object":"chat.completion","model":"upstream-model","choices":[{"index":0,"message":{"role":"assistant","content":` +
		quoteJSON(text) + `},"finish_reason":"stop"}],"usage":{"prompt_tokens":11,"completion_tokens":7,"total_tokens":18}}`
}

func quoteJSON(s string) string {
	b, _ := json.Marshal(s)
	return string(b)
}

func okReply(w http.ResponseWriter, _ *http.Request, _ string) {
	w.Header().Set("Content-Type", "application/json")
	io.WriteString(w, completionReply("hello"))
}

// inferenceFixture is an operator with one registered endpoint on a funded budget.
type inferenceFixture struct {
	a      *api
	call   func(method, path, body string, status int) any
	server *httptest.Server
	url    string
	token  string
}

type endpointOptions struct {
	name        string
	timeout     int
	concurrency int
	maxRequests int
	extra       string // extra top-level config members, with a leading comma
	budget      string // budget name, "" for none
	edit        func(config string) string
}

func (o endpointOptions) defaults() endpointOptions {
	if o.name == "" {
		o.name = "ep"
	}
	if o.timeout == 0 {
		o.timeout = 5
	}
	if o.concurrency == 0 {
		o.concurrency = 4
	}
	if o.maxRequests == 0 {
		o.maxRequests = 100
	}
	return o
}

func newInferenceFixture(t *testing.T) *inferenceFixture {
	t.Helper()
	t.Setenv(inferenceKeyEnv, "test-secret")
	a, call := budgetAPI(t)
	f := &inferenceFixture{a: a, call: call, token: a.token}
	f.server = httptest.NewServer(a)
	t.Cleanup(f.server.Close)
	f.url = f.server.URL
	return f
}

// register stores an endpoint the way the Python CLI does: a configuration, its
// content digest and the creation time, bound to its budget.
func (f *inferenceFixture) register(t *testing.T, upstream string, o endpointOptions) {
	t.Helper()
	o = o.defaults()
	budgetField := "null"
	if o.budget != "" {
		budgetField = quoteJSON(o.budget)
	}
	config := fmt.Sprintf(`{"name":%q,"base_url":%q,"model":"upstream-model","model_revision":"r1","api_key_env":%q,`+
		`"provider":"custom","completion_limit_parameter":"max_tokens","temperature":null,"reasoning_effort":null,"trace":null,`+
		`"budget":%s,"aws":null,"data_policy_ref":"policy-1","limits":{"max_requests":%d,"max_concurrency":%d,`+
		`"max_input_chars":2000,"max_output_tokens":256,"timeout_seconds":%d},`+
		`"pricing":{"input_usd_per_million":1.5,"output_usd_per_million":6,"cached_input_usd_per_million":null},`+
		`"tool_calling":"disabled","chat_template_ref":null,"chat_template_sha256":null%s}`,
		o.name, upstream, inferenceKeyEnv, budgetField, o.maxRequests, o.concurrency, o.timeout, o.extra)
	if o.edit != nil {
		config = o.edit(config)
	}
	tree, err := looseJSON([]byte(config))
	if err != nil {
		t.Fatal(err)
	}
	body := `{"config":` + config + `,"digest":"` + contentDigest(tree) + `","created_at":"2026-12-01T00:00:00+00:00"}`
	ctx := t.Context()
	err = budgetLedger.Write(ctx, f.a.db, "home", func(q database.Queries) error {
		if _, err := q.Exec(ctx, "INSERT INTO inference_endpoints(name,enabled,body) VALUES ($1,1,$2)", o.name, body); err != nil {
			return err
		}
		if o.budget != "" {
			return budgetLedger.Bind(ctx, q, o.name, o.budget)
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

func (f *inferenceFixture) fund(t *testing.T, name, max, reserve string, concurrency int) {
	t.Helper()
	f.call("POST", "/v1/inference/budgets", fmt.Sprintf(
		`{"name":%q,"project":"proj","max_usd":%q,"reserve_per_request_usd":%q,"max_concurrency":%d,"approval_ref":"ticket"}`,
		name, max, reserve, concurrency), 201)
}

// ready is one endpoint on the upstream with a budget large enough for many calls.
func readyFixture(t *testing.T, handler func(w http.ResponseWriter, r *http.Request, body string)) (*inferenceFixture, *fakeUpstream) {
	t.Helper()
	f := newInferenceFixture(t)
	up := newFake(t, handler)
	f.fund(t, "alpha", "50.00", "0.50", 8)
	f.register(t, up.URL, endpointOptions{budget: "alpha"})
	return f, up
}

const chatBody = `{"model":"ep","messages":[{"role":"user","content":"hi"}],"max_tokens":32}`
const streamBody = `{"model":"ep","stream":true,"messages":[{"role":"user","content":"hi"}],"max_tokens":32}`

func (f *inferenceFixture) post(t *testing.T, body string, headers map[string]string) (*http.Response, string) {
	t.Helper()
	r, _ := http.NewRequestWithContext(t.Context(), "POST", f.url+"/v1/chat/completions", strings.NewReader(body))
	r.Header.Set("Authorization", "Bearer "+f.token)
	r.Header.Set("Content-Type", "application/json")
	for k, v := range headers {
		r.Header.Set(k, v)
	}
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(resp.Body)
	return resp, string(raw)
}

type storedRequest struct {
	ID     string
	Status string
	Body   object
}

func (f *inferenceFixture) requests(t *testing.T) []storedRequest {
	t.Helper()
	var out []storedRequest
	ctx := context.Background()
	err := f.a.db.Read(ctx, "home", func(q database.Queries) error {
		rows, err := q.Query(ctx, "SELECT id,status,body FROM inference_requests ORDER BY rowid")
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var s storedRequest
			var body string
			if err := rows.Scan(&s.ID, &s.Status, &body); err != nil {
				return err
			}
			if err := json.Unmarshal([]byte(body), &s.Body); err != nil {
				return err
			}
			out = append(out, s)
		}
		return rows.Err()
	})
	if err != nil {
		t.Fatal(err)
	}
	return out
}

// settled waits for every stored request to leave pending, which is the
// property every hold depends on: a request settles once, and never stays open.
func (f *inferenceFixture) settled(t *testing.T, want int) []storedRequest {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for {
		list := f.requests(t)
		open := 0
		for _, r := range list {
			if r.Status == "pending" {
				open++
			}
		}
		if len(list) == want && open == 0 {
			return list
		}
		if time.Now().After(deadline) {
			t.Fatalf("want %d settled requests, have %d (%d pending): %+v", want, len(list), open, list)
		}
		time.Sleep(25 * time.Millisecond)
	}
}

func (f *inferenceFixture) budget(t *testing.T, name string) object {
	t.Helper()
	return obj(f.call("GET", "/v1/inference/budgets/"+name, "", 200))
}

func decode(t *testing.T, raw string) object {
	t.Helper()
	var v object
	if err := json.Unmarshal([]byte(raw), &v); err != nil {
		t.Fatalf("%v: %s", err, raw)
	}
	return v
}

// --- Non-streaming ----------------------------------------------------------------

func TestChatCompletionSettlesOnce(t *testing.T) {
	f, up := readyFixture(t, okReply)
	resp, raw := f.post(t, chatBody, nil)
	if resp.StatusCode != 200 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	got := decode(t, raw)
	if got["object"] != "chat.completion" || got["id"] != resp.Header.Get("X-Faraday-Request-ID") {
		t.Errorf("%v", got)
	}
	message := obj(obj(got["choices"].([]any)[0])["message"])
	if message["content"] != "hello" {
		t.Errorf("message %v", message)
	}
	record := obj(got["faraday"])
	if record["status"] != "completed" || record["endpoint"] != "ep" {
		t.Errorf("record %v", record)
	}
	if up.calls.Load() != 1 {
		t.Errorf("upstream called %d times", up.calls.Load())
	}
	// The credential and the request shape reach the provider; the caller's
	// authorization never does.
	h := up.headers[0]
	if h.Get("Authorization") != "Bearer test-secret" || h.Get("Accept-Encoding") != "identity" {
		t.Errorf("upstream headers %v", h)
	}
	var sent object
	if err := json.Unmarshal([]byte(up.bodies[0]), &sent); err != nil {
		t.Fatal(err)
	}
	if sent["model"] != "upstream-model" || sent["max_tokens"] != float64(32) || sent["stream"] != false && sent["stream"] != nil {
		t.Errorf("upstream body %v", sent)
	}
	list := f.settled(t, 1)
	if list[0].Status != "completed" || list[0].Body["finish_reason"] != "stop" {
		t.Errorf("stored %+v", list[0])
	}
	// The hold stays with the request until a charge is reconciled; it is held
	// exactly once.
	b := f.budget(t, "alpha")
	if b["held_usd"] != "0.500000" || b["requests"] != float64(1) {
		t.Errorf("budget %v", b)
	}
}

func TestChatCompletionProviderFailures(t *testing.T) {
	cases := map[string]struct {
		handler func(w http.ResponseWriter, r *http.Request, body string)
		code    string
	}{
		"server error": {func(w http.ResponseWriter, r *http.Request, _ string) { http.Error(w, "boom", 500) }, "response_failed"},
		"gateway timeout": {func(w http.ResponseWriter, r *http.Request, _ string) {
			http.Error(w, "slow", 504)
		}, "provider_timeout"},
		"invalid json": {func(w http.ResponseWriter, r *http.Request, _ string) {
			io.WriteString(w, "not json")
		}, "response_failed"},
		"no choices": {func(w http.ResponseWriter, r *http.Request, _ string) {
			io.WriteString(w, `{"choices":[],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`)
		}, "response_failed"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			f, up := readyFixture(t, c.handler)
			resp, raw := f.post(t, chatBody, nil)
			if resp.StatusCode != 502 {
				t.Fatalf("%d %s", resp.StatusCode, raw)
			}
			got := decode(t, raw)
			if got["detail"] != "The model request did not return a valid response. Usage may be unknown; no automatic retry was made." ||
				got["request_id"] != resp.Header.Get("X-Faraday-Request-ID") {
				t.Errorf("%v", got)
			}
			if up.calls.Load() != 1 {
				t.Errorf("a failed provider call was repeated: %d", up.calls.Load())
			}
			list := f.settled(t, 1)
			if list[0].Status != "failed" || list[0].Body["failure_code"] != c.code {
				t.Errorf("stored %+v want %s", list[0], c.code)
			}
			// A failed call keeps its hold: usage may be unknown, so only a
			// reviewed charge can release it.
			if b := f.budget(t, "alpha"); b["held_usd"] != "0.500000" {
				t.Errorf("budget %v", b)
			}
		})
	}
}

func TestChatCompletionTimeout(t *testing.T) {
	f := newInferenceFixture(t)
	up := newFake(t, func(w http.ResponseWriter, r *http.Request, _ string) {
		select {
		case <-r.Context().Done():
		case <-time.After(5 * time.Second):
		}
	})
	f.fund(t, "alpha", "50.00", "0.50", 8)
	f.register(t, up.URL, endpointOptions{budget: "alpha", timeout: 1})
	started := time.Now()
	resp, raw := f.post(t, chatBody, nil)
	if resp.StatusCode != 502 || time.Since(started) > 4*time.Second {
		t.Fatalf("%d after %v: %s", resp.StatusCode, time.Since(started), raw)
	}
	list := f.settled(t, 1)
	if list[0].Status != "failed" || list[0].Body["failure_code"] != "response_failed" || list[0].Body["error"] != "TimeoutError" {
		t.Errorf("stored %+v", list[0])
	}
}

func TestChatCompletionRefusalsReserveNothing(t *testing.T) {
	f, up := readyFixture(t, okReply)
	cases := []struct {
		name, body string
		headers    map[string]string
		status     int
		code       string
	}{
		{"unknown endpoint", `{"model":"missing","messages":[{"role":"user","content":"hi"}]}`, nil, 404, ""},
		{"context limit", `{"model":"ep","messages":[{"role":"user","content":"` + strings.Repeat("x", 2001) + `"}]}`, nil, 422, "context_limit"},
		{"output limit", `{"model":"ep","max_tokens":257,"messages":[{"role":"user","content":"hi"}]}`, nil, 422, "output_limit"},
		{"native tools", `{"model":"ep","messages":[{"role":"user","content":"hi"}],"tools":[{"type":"function","function":{"name":"f","parameters":{"type":"object"}}}]}`, nil, 422, "native_tools"},
		{"invalid body", `{"model":"ep"}`, nil, 422, ""},
		{"not json", `{`, nil, 422, ""},
		{"bad idempotency key", chatBody, map[string]string{"Idempotency-Key": "nope"}, 422, ""},
		{"queue with stream", streamBody, map[string]string{"X-Faraday-Queue-Seconds": "3"}, 422, ""},
		{"one key header", chatBody, map[string]string{"X-Faraday-Provider": "openai"}, 422, ""},
		{"key on custom endpoint", chatBody, map[string]string{"X-Faraday-Provider": "openai", "X-Faraday-Provider-Key": "sk-test"}, 422, ""},
	}
	for _, c := range cases {
		resp, raw := f.post(t, c.body, c.headers)
		if resp.StatusCode != c.status {
			t.Errorf("%s: %d want %d: %s", c.name, resp.StatusCode, c.status, raw)
			continue
		}
		if c.code != "" {
			// The refusal names its code in the stored detail only for budgets;
			// the message is what callers read.
			if got := decode(t, raw); got["detail"] == nil {
				t.Errorf("%s: %v", c.name, got)
			}
		}
	}
	if up.calls.Load() != 0 {
		t.Errorf("refused requests reached the provider %d times", up.calls.Load())
	}
	if list := f.requests(t); len(list) != 0 {
		t.Errorf("refused requests were stored: %+v", list)
	}
	if b := f.budget(t, "alpha"); b["held_usd"] != "0.000000" {
		t.Errorf("a refused request held money: %v", b)
	}
}

func TestChatCompletionBodyLimit(t *testing.T) {
	f, _ := readyFixture(t, okReply)
	body := `{"model":"ep","messages":[{"role":"user","content":"` + strings.Repeat("x", 2_097_152) + `"}]}`
	resp, raw := f.post(t, body, nil)
	if resp.StatusCode != 413 || !strings.Contains(raw, "maximum body size is 2097152 bytes") {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
}

func TestChatCompletionMissingCredential(t *testing.T) {
	f, up := readyFixture(t, okReply)
	t.Setenv(inferenceKeyEnv, "")
	resp, raw := f.post(t, chatBody, nil)
	if resp.StatusCode != 503 || !strings.Contains(raw, "credential") {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	if up.calls.Load() != 0 || len(f.requests(t)) != 0 {
		t.Error("a request without a credential was admitted")
	}
}

func TestChatCompletionDestinationPolicy(t *testing.T) {
	f := newInferenceFixture(t)
	up := newFake(t, okReply)
	f.fund(t, "alpha", "50.00", "0.50", 8)
	swap := func(from, to string) func(string) string {
		return func(c string) string {
			if !strings.Contains(c, from) {
				t.Fatalf("%q not in config", from)
			}
			return strings.Replace(c, from, to, 1)
		}
	}
	cases := []struct {
		name   string
		edit   func(string) string
		status int
		text   string
	}{
		// A preset provider may only reach its documented endpoint.
		{"preset on another host", swap(`"provider":"custom"`, `"provider":"openai"`), 409, "integrity"},
		{"credentials in url", swap(`"base_url":"http://`, `"base_url":"http://user:pw@`), 409, "integrity"},
		{"hosted aws route", swap(`"aws":null`, `"aws":{"region":"us-east-1"}`), 501, "Python operator"},
		{"trace policy", swap(`"trace":null`, `"trace":{"project":"p"}`), 501, "Python operator"},
		{"shipment policy", swap(`"trace":null`, `"trace":null,"shipment_policy":"qa-stock-v1"`), 501, "Python operator"},
		{"shipment inventory", swap(`"trace":null`, `"trace":null,"shipment_policy":"qa-stock-inventory-v1"`), 501, "Python operator"},
		{"limits out of range", swap(`"max_concurrency":4`, `"max_concurrency":99`), 409, "integrity"},
	}
	for i, c := range cases {
		name := fmt.Sprintf("ep%d", i)
		f.register(t, up.URL, endpointOptions{name: name, budget: "", edit: c.edit})
		resp, raw := f.post(t, strings.Replace(chatBody, `"ep"`, `"`+name+`"`, 1), nil)
		if resp.StatusCode != c.status || !strings.Contains(raw, c.text) {
			t.Errorf("%s: %d %s", c.name, resp.StatusCode, raw)
		}
		if c.status == 501 && decode(t, raw)["code"] != "python_only" {
			t.Errorf("%s: no machine-readable code in %s", c.name, raw)
		}
	}
	if up.calls.Load() != 0 || len(f.requests(t)) != 0 {
		t.Error("a refused destination reached the provider or reserved money")
	}
	// An API key does not apply to a hosted AWS endpoint, so Studio must not
	// read it as a missing key.
	if got := obj(f.call("GET", "/v1/inference/endpoints/ep2", "", 200)); got["credential_configured"] != nil {
		t.Errorf("aws endpoint credential_configured %v", got["credential_configured"])
	}
	// A disabled endpoint is not dispatched to.
	f.register(t, up.URL, endpointOptions{name: "off", budget: "alpha"})
	if got := obj(f.call("GET", "/v1/inference/endpoints/off", "", 200)); got["credential_configured"] != true {
		t.Errorf("direct endpoint credential_configured %v", got["credential_configured"])
	}
	f.a.db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), "UPDATE inference_endpoints SET enabled=0 WHERE name='off'")
		return err
	})
	if resp, raw := f.post(t, strings.Replace(chatBody, `"ep"`, `"off"`, 1), nil); resp.StatusCode < 400 || resp.StatusCode >= 500 {
		t.Errorf("disabled endpoint: %d %s", resp.StatusCode, raw)
	}
	if up.calls.Load() != 0 || len(f.requests(t)) != 0 {
		t.Error("a disabled endpoint was dispatched to")
	}
}

func TestChatCompletionIdempotencyKey(t *testing.T) {
	f, up := readyFixture(t, okReply)
	headers := map[string]string{"Idempotency-Key": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}
	if resp, raw := f.post(t, chatBody, headers); resp.StatusCode != 200 || resp.Header.Get("X-Faraday-Request-ID") != headers["Idempotency-Key"] {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	// A repeat never dispatches or holds again.
	if resp, raw := f.post(t, chatBody, headers); resp.StatusCode != 409 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	if up.calls.Load() != 1 {
		t.Errorf("upstream called %d times", up.calls.Load())
	}
	f.settled(t, 1)
	if b := f.budget(t, "alpha"); b["held_usd"] != "0.500000" {
		t.Errorf("budget %v", b)
	}
}

func TestChatCompletionBudgetExhaustion(t *testing.T) {
	f := newInferenceFixture(t)
	up := newFake(t, okReply)
	f.fund(t, "tiny", "1.00", "0.50", 8)
	f.register(t, up.URL, endpointOptions{budget: "tiny"})
	for i := 0; i < 2; i++ {
		if resp, raw := f.post(t, chatBody, nil); resp.StatusCode != 200 {
			t.Fatalf("%d %s", resp.StatusCode, raw)
		}
	}
	resp, raw := f.post(t, chatBody, nil)
	if resp.StatusCode != 429 && resp.StatusCode != 402 && resp.StatusCode != 409 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	if up.calls.Load() != 2 {
		t.Errorf("a request beyond the budget was dispatched: %d", up.calls.Load())
	}
	f.settled(t, 2)
}

func TestChatCompletionConcurrentHoldsSettleOnce(t *testing.T) {
	var inflight, peak atomic.Int64
	f := newInferenceFixture(t)
	up := newFake(t, func(w http.ResponseWriter, r *http.Request, b string) {
		n := inflight.Add(1)
		for {
			p := peak.Load()
			if n <= p || peak.CompareAndSwap(p, n) {
				break
			}
		}
		time.Sleep(60 * time.Millisecond)
		inflight.Add(-1)
		okReply(w, r, b)
	})
	f.fund(t, "alpha", "50.00", "0.50", 8)
	f.register(t, up.URL, endpointOptions{budget: "alpha", concurrency: 3})
	const total = 12
	var wg sync.WaitGroup
	var ok, busy atomic.Int64
	for i := 0; i < total; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			resp, _ := f.post(t, chatBody, nil)
			switch resp.StatusCode {
			case 200:
				ok.Add(1)
			case 429:
				busy.Add(1)
			}
		}()
	}
	wg.Wait()
	if ok.Load()+busy.Load() != total || ok.Load() == 0 {
		t.Fatalf("ok %d busy %d", ok.Load(), busy.Load())
	}
	if peak.Load() > 3 {
		t.Errorf("endpoint concurrency limit exceeded: %d", peak.Load())
	}
	list := f.settled(t, int(ok.Load()))
	for _, r := range list {
		if r.Status != "completed" {
			t.Errorf("%+v", r)
		}
	}
	if b := f.budget(t, "alpha"); fmt.Sprint(b["requests"]) != fmt.Sprint(float64(ok.Load())) {
		t.Errorf("holds %v for %d admitted requests", b["requests"], ok.Load())
	}
	if up.calls.Load() != ok.Load() {
		t.Errorf("upstream calls %d, admitted %d", up.calls.Load(), ok.Load())
	}
}

func TestChatCompletionQueueWaitsForASlot(t *testing.T) {
	release := make(chan struct{})
	var first sync.Once
	f := newInferenceFixture(t)
	up := newFake(t, func(w http.ResponseWriter, r *http.Request, b string) {
		first.Do(func() { <-release })
		okReply(w, r, b)
	})
	f.fund(t, "alpha", "50.00", "0.50", 8)
	f.register(t, up.URL, endpointOptions{budget: "alpha", concurrency: 1})
	done := make(chan int, 1)
	go func() {
		resp, _ := f.post(t, chatBody, nil)
		done <- resp.StatusCode
	}()
	for up.calls.Load() == 0 {
		time.Sleep(10 * time.Millisecond)
	}
	// Without waiting the second call is turned away before it holds anything.
	if resp, raw := f.post(t, chatBody, nil); resp.StatusCode != 429 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	waiting := make(chan int, 1)
	go func() {
		resp, _ := f.post(t, chatBody, map[string]string{"X-Faraday-Queue-Seconds": "5"})
		waiting <- resp.StatusCode
	}()
	time.Sleep(300 * time.Millisecond)
	close(release)
	if code := <-done; code != 200 {
		t.Fatalf("first %d", code)
	}
	select {
	case code := <-waiting:
		if code != 200 {
			t.Fatalf("queued %d", code)
		}
	case <-time.After(8 * time.Second):
		t.Fatal("the queued request never ran")
	}
	f.settled(t, 2)
	if up.calls.Load() != 2 {
		t.Errorf("upstream calls %d", up.calls.Load())
	}
}

// --- Streaming ---------------------------------------------------------------------

func sse(w http.ResponseWriter, lines ...string) {
	w.Header().Set("Content-Type", "text/event-stream")
	for _, l := range lines {
		io.WriteString(w, "data: "+l+"\n\n")
	}
}

func chunk(delta, finish string) string {
	f := "null"
	if finish != "" {
		f = quoteJSON(finish)
	}
	return `{"id":"c","object":"chat.completion.chunk","model":"upstream-model","choices":[{"index":0,"delta":` + delta + `,"finish_reason":` + f + `}]}`
}

const usageChunk = `{"id":"c","object":"chat.completion.chunk","model":"upstream-model","choices":[],"usage":{"prompt_tokens":11,"completion_tokens":7,"total_tokens":18}}`

func goodStream(w http.ResponseWriter, _ *http.Request, _ string) {
	sse(w, chunk(`{"role":"assistant","content":"hel"}`, ""), chunk(`{"content":"lo"}`, ""), chunk(`{}`, "stop"), usageChunk, "[DONE]")
}

type streamEvent struct {
	data string
	json object
}

func readStream(t *testing.T, body io.Reader) []streamEvent {
	t.Helper()
	var events []streamEvent
	scan := bufio.NewScanner(body)
	scan.Buffer(make([]byte, 1<<20), 1<<20)
	for scan.Scan() {
		line := scan.Text()
		if !strings.HasPrefix(line, "data: ") {
			continue
		}
		e := streamEvent{data: strings.TrimPrefix(line, "data: ")}
		if e.data != "[DONE]" {
			e.json = decode(t, e.data)
		}
		events = append(events, e)
	}
	return events
}

func TestChatStreamCompletes(t *testing.T) {
	f, up := readyFixture(t, goodStream)
	r, _ := http.NewRequestWithContext(t.Context(), "POST", f.url+"/v1/chat/completions",
		strings.NewReader(strings.Replace(streamBody, `"stream":true`, `"stream":true,"stream_options":{"include_usage":true}`, 1)))
	r.Header.Set("Authorization", "Bearer "+f.token)
	r.Header.Set("Content-Type", "application/json")
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 || !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") ||
		resp.Header.Get("Cache-Control") != "no-store, no-transform" || resp.Header.Get("X-Accel-Buffering") != "no" {
		t.Fatalf("%d %v", resp.StatusCode, resp.Header)
	}
	events := readStream(t, resp.Body)
	var text strings.Builder
	var receipt object
	var usage bool
	for _, e := range events {
		if e.json == nil {
			continue
		}
		choices := e.json["choices"].([]any)
		if len(choices) == 0 {
			usage = e.json["usage"] != nil
			continue
		}
		delta := obj(obj(choices[0])["delta"])
		if c, ok := delta["content"].(string); ok {
			text.WriteString(c)
		}
		if e.json["faraday"] != nil {
			receipt = obj(e.json["faraday"])
		}
	}
	if text.String() != "hello" || receipt["status"] != "completed" || receipt["streaming"] != true || !usage {
		t.Errorf("text %q receipt %v usage %v", text.String(), receipt, usage)
	}
	if last := events[len(events)-1]; last.data != "[DONE]" {
		t.Errorf("last event %q", last.data)
	}
	if up.calls.Load() != 1 {
		t.Errorf("upstream calls %d", up.calls.Load())
	}
	list := f.settled(t, 1)
	if list[0].Status != "completed" || list[0].Body["streaming"] != true {
		t.Errorf("stored %+v", list[0])
	}
	var sent object
	if err := json.Unmarshal([]byte(up.bodies[0]), &sent); err != nil || sent["stream"] != true || obj(sent["stream_options"])["include_usage"] != true {
		t.Errorf("upstream body %s", up.bodies[0])
	}
	if up.headers[0].Get("Accept") != "text/event-stream" {
		t.Errorf("accept %q", up.headers[0].Get("Accept"))
	}
}

func TestChatStreamInvalidUpstream(t *testing.T) {
	cases := map[string]func(w http.ResponseWriter, r *http.Request, b string){
		"truncated": func(w http.ResponseWriter, _ *http.Request, _ string) {
			sse(w, chunk(`{"content":"hel"}`, ""))
		},
		"no finish reason": func(w http.ResponseWriter, _ *http.Request, _ string) {
			sse(w, chunk(`{"content":"hel"}`, ""), "[DONE]")
		},
		"malformed json": func(w http.ResponseWriter, _ *http.Request, _ string) {
			sse(w, "{nope")
		},
		"wrong content type": func(w http.ResponseWriter, _ *http.Request, _ string) {
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, completionReply("hello"))
		},
		"provider error": func(w http.ResponseWriter, _ *http.Request, _ string) {
			http.Error(w, "boom", 500)
		},
		"tool call": func(w http.ResponseWriter, _ *http.Request, _ string) {
			sse(w, chunk(`{"tool_calls":[{"index":0,"id":"x","type":"function","function":{"name":"f","arguments":"{}"}}]}`, ""))
		},
	}
	for name, handler := range cases {
		t.Run(name, func(t *testing.T) {
			f, up := readyFixture(t, handler)
			resp, raw := f.post(t, streamBody, nil)
			if resp.StatusCode != 200 {
				t.Fatalf("%d %s", resp.StatusCode, raw)
			}
			events := readStream(t, strings.NewReader(raw))
			last := events[len(events)-1]
			errBody := obj(last.json["error"])
			if errBody["type"] != "inference_stream_error" || last.json["request_id"] != resp.Header.Get("X-Faraday-Request-ID") {
				t.Fatalf("last event %s", last.data)
			}
			if strings.Contains(raw, "[DONE]") {
				t.Error("an unfinished stream was marked done")
			}
			if up.calls.Load() != 1 {
				t.Errorf("provider repeated: %d", up.calls.Load())
			}
			list := f.settled(t, 1)
			if list[0].Status != "failed" && list[0].Status != "interrupted" {
				t.Errorf("stored %+v", list[0])
			}
			if list[0].Body["failure_code"] != errBody["code"] {
				t.Errorf("stored code %v, streamed %v", list[0].Body["failure_code"], errBody["code"])
			}
			if b := f.budget(t, "alpha"); b["held_usd"] != "0.500000" {
				t.Errorf("budget %v", b)
			}
		})
	}
}

func TestChatStreamClientDisconnectSettlesInterrupted(t *testing.T) {
	upstreamDone := make(chan struct{})
	f, _ := readyFixture(t, func(w http.ResponseWriter, r *http.Request, _ string) {
		defer close(upstreamDone)
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+chunk(`{"role":"assistant","content":"a"}`, "")+"\n\n")
		w.(http.Flusher).Flush()
		select {
		case <-r.Context().Done():
		case <-time.After(8 * time.Second):
		}
	})
	ctx, cancel := context.WithCancel(t.Context())
	r, _ := http.NewRequestWithContext(ctx, "POST", f.url+"/v1/chat/completions", strings.NewReader(streamBody))
	r.Header.Set("Authorization", "Bearer "+f.token)
	r.Header.Set("Content-Type", "application/json")
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	reader := bufio.NewReader(resp.Body)
	for { // read until the first content has arrived
		line, err := reader.ReadString('\n')
		if err != nil {
			t.Fatal(err)
		}
		if strings.Contains(line, `"content":"a"`) {
			break
		}
	}
	cancel()
	resp.Body.Close()
	list := f.settled(t, 1)
	if list[0].Status != "interrupted" || list[0].Body["failure_code"] != "client_disconnected" {
		t.Errorf("stored %+v", list[0])
	}
	select {
	case <-upstreamDone:
	case <-time.After(5 * time.Second):
		t.Error("provider work continued after the client left")
	}
	if b := f.budget(t, "alpha"); b["held_usd"] != "0.500000" {
		t.Errorf("budget %v", b)
	}
}

func TestChatStreamTimeoutSettlesInterrupted(t *testing.T) {
	f := newInferenceFixture(t)
	up := newFake(t, func(w http.ResponseWriter, r *http.Request, _ string) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+chunk(`{"role":"assistant","content":"a"}`, "")+"\n\n")
		w.(http.Flusher).Flush()
		select {
		case <-r.Context().Done():
		case <-time.After(6 * time.Second):
		}
	})
	f.fund(t, "alpha", "50.00", "0.50", 8)
	f.register(t, up.URL, endpointOptions{budget: "alpha", timeout: 1})
	resp, raw := f.post(t, streamBody, nil)
	if resp.StatusCode != 200 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	events := readStream(t, strings.NewReader(raw))
	last := events[len(events)-1]
	if obj(last.json["error"])["code"] != "stream_timeout" {
		t.Fatalf("last event %s", last.data)
	}
	list := f.settled(t, 1)
	if list[0].Status != "interrupted" || list[0].Body["failure_code"] != "stream_timeout" {
		t.Errorf("stored %+v", list[0])
	}
}

func TestChatStreamLimit(t *testing.T) {
	release := make(chan struct{})
	f := newInferenceFixture(t)
	up := newFake(t, func(w http.ResponseWriter, r *http.Request, _ string) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+chunk(`{"role":"assistant","content":"a"}`, "")+"\n\n")
		w.(http.Flusher).Flush()
		select {
		case <-release:
		case <-r.Context().Done():
		}
		sse(w, chunk(`{}`, "stop"), usageChunk, "[DONE]")
	})
	f.fund(t, "alpha", "50.00", "0.50", 8)
	f.register(t, up.URL, endpointOptions{budget: "alpha", concurrency: 8})
	var bodies []io.ReadCloser
	for i := 0; i < 8; i++ {
		r, _ := http.NewRequestWithContext(t.Context(), "POST", f.url+"/v1/chat/completions", strings.NewReader(streamBody))
		r.Header.Set("Authorization", "Bearer "+f.token)
		r.Header.Set("Content-Type", "application/json")
		resp, err := http.DefaultClient.Do(r)
		if err != nil || resp.StatusCode != 200 {
			t.Fatalf("stream %d: %v %v", i, err, resp)
		}
		bodies = append(bodies, resp.Body)
	}
	resp, raw := f.post(t, streamBody, nil)
	if resp.StatusCode != 429 || !strings.Contains(raw, "eight streams") {
		t.Errorf("%d %s", resp.StatusCode, raw)
	}
	close(release)
	for _, b := range bodies {
		io.Copy(io.Discard, b)
		b.Close()
	}
	f.settled(t, 8)
}

// --- Reads -------------------------------------------------------------------------

func TestInferenceReads(t *testing.T) {
	f, _ := readyFixture(t, okReply)
	resp, _ := f.post(t, chatBody, nil)
	id := resp.Header.Get("X-Faraday-Request-ID")
	f.settled(t, 1)

	list := f.call("GET", "/v1/inference/endpoints", "", 200).([]any)
	if len(list) != 1 || obj(list[0])["requests_used"] != float64(1) {
		t.Errorf("endpoints %v", list)
	}
	one := obj(f.call("GET", "/v1/inference/endpoints/ep", "", 200))
	if one["credential_configured"] != true || one["pending"] != float64(0) || obj(one["config"])["name"] != "ep" {
		t.Errorf("endpoint %v", one)
	}
	f.call("GET", "/v1/inference/endpoints/missing", "", 404)
	f.call("POST", "/v1/inference/endpoints/ep", "", 405)
	requests := f.call("GET", "/v1/inference/requests", "", 200).([]any)
	if len(requests) != 1 || obj(requests[0])["id"] != id {
		t.Errorf("requests %v", requests)
	}
	got := obj(f.call("GET", "/v1/inference/requests/"+id, "", 200))
	if got["status"] != "completed" || got["id"] != id {
		t.Errorf("request %v", got)
	}
	f.call("GET", "/v1/inference/requests/22222222-2222-4222-8222-222222222222", "", 404)
	f.call("GET", "/v1/inference/requests/not-a-uuid", "", 422)
}

func TestBindBudgetOnce(t *testing.T) {
	f := newInferenceFixture(t)
	up := newFake(t, okReply)
	f.fund(t, "alpha", "5.00", "0.50", 2)
	f.fund(t, "beta", "5.00", "0.50", 2)
	f.register(t, up.URL, endpointOptions{})
	f.call("POST", "/v1/inference/endpoints/missing/budget", `{"budget":"alpha"}`, 404)
	f.call("POST", "/v1/inference/endpoints/ep/budget", `{}`, 422)
	f.call("POST", "/v1/inference/endpoints/ep/budget", `{"budget":"alpha","x":1}`, 422)
	f.call("GET", "/v1/inference/endpoints/ep/budget", "", 405)
	bound := obj(f.call("POST", "/v1/inference/endpoints/ep/budget", `{"budget":"alpha"}`, 200))
	if obj(bound["budget"])["config"] == nil || obj(obj(bound["budget"])["config"])["name"] != "alpha" {
		t.Errorf("%v", bound)
	}
	// The binding is one-time: another budget cannot replace it.
	f.call("POST", "/v1/inference/endpoints/ep/budget", `{"budget":"beta"}`, 409)
}

func TestStreamWithoutUsageStillCompletes(t *testing.T) {
	f, _ := readyFixture(t, func(w http.ResponseWriter, _ *http.Request, _ string) {
		sse(w, chunk(`{"content":"hi"}`, ""), chunk(`{}`, "stop"), "[DONE]")
	})
	resp, raw := f.post(t, streamBody, nil)
	events := readStream(t, strings.NewReader(raw))
	if resp.StatusCode != 200 || events[len(events)-1].data != "[DONE]" {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	list := f.settled(t, 1)
	if list[0].Status != "completed" || list[0].Body["token_cost_basis"] != "unknown_usage_or_rates" {
		t.Errorf("stored %+v", list[0])
	}
}

func TestChatCompletionWithoutUsageIsAccepted(t *testing.T) {
	f, _ := readyFixture(t, func(w http.ResponseWriter, _ *http.Request, _ string) {
		io.WriteString(w, `{"choices":[{"message":{"role":"assistant","content":"x"},"finish_reason":"stop"}]}`)
	})
	resp, raw := f.post(t, chatBody, nil)
	if resp.StatusCode != 200 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	list := f.settled(t, 1)
	if list[0].Status != "completed" || list[0].Body["usage"] != nil || list[0].Body["token_cost_basis"] != "unknown_usage_or_rates" {
		t.Errorf("stored %+v", list[0])
	}
}

// --- Application credentials --------------------------------------------------------

// application issues a credential for the endpoint "ep" on budget "alpha".
func (f *inferenceFixture) application(t *testing.T, maxUSD string, extra string) (id, token string) {
	t.Helper()
	endpoint := obj(f.call("GET", "/v1/inference/endpoints/ep", "", 200))
	b := obj(endpoint["budget"])
	body := fmt.Sprintf(`{"request_id":"%s","name":"app","project":"proj","models":[{"endpoint":"ep","digest":%q,"budget_digest":%q}],"max_usd":%q,"approval_ref":"review"%s}`,
		newUUID(), endpoint["digest"], b["digest"], maxUSD, extra)
	made := obj(f.call("POST", "/v1/inference/credentials", body, 201))
	return made["id"].(string), made["token"].(string)
}

func (f *inferenceFixture) postAs(t *testing.T, token, path, body string) (*http.Response, string) {
	t.Helper()
	r, _ := http.NewRequestWithContext(t.Context(), "POST", f.url+path, strings.NewReader(body))
	r.Header.Set("Authorization", "Bearer "+token)
	r.Header.Set("Content-Type", "application/json")
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(resp.Body)
	return resp, string(raw)
}

func (f *inferenceFixture) getAs(t *testing.T, token, path string) (*http.Response, string) {
	t.Helper()
	r, _ := http.NewRequestWithContext(t.Context(), "GET", f.url+path, nil)
	r.Header.Set("Authorization", "Bearer "+token)
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(resp.Body)
	return resp, string(raw)
}

func TestApplicationCredentialChat(t *testing.T) {
	f, up := readyFixture(t, okReply)
	id, token := f.application(t, "5.00", "")
	resp, raw := f.postAs(t, token, "/v1/chat/completions", chatBody)
	if resp.StatusCode != 200 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	got := decode(t, raw)
	receipt := obj(got["faraday"])
	for _, internal := range []string{"endpoint_digest", "budget_snapshot", "runner_tracking", "budget"} {
		if _, ok := receipt[internal]; ok {
			t.Errorf("an application sees %q in its receipt", internal)
		}
	}
	if receipt["status"] != "completed" {
		t.Errorf("receipt %v", receipt)
	}
	requestID := got["id"].(string)
	// The credential reads its own request, and only its own.
	if resp, raw := f.getAs(t, token, "/v1/inference/requests/"+requestID); resp.StatusCode != 200 {
		t.Errorf("own request: %d %s", resp.StatusCode, raw)
	}
	other, _ := f.post(t, chatBody, nil)
	if resp, raw := f.getAs(t, token, "/v1/inference/requests/"+other.Header.Get("X-Faraday-Request-ID")); resp.StatusCode != 404 {
		t.Errorf("someone else's request: %d %s", resp.StatusCode, raw)
	}
	// It cannot list or inspect endpoints or bind budgets.
	for _, path := range []string{"/v1/inference/endpoints", "/v1/inference/endpoints/ep", "/v1/inference/requests"} {
		if resp, _ := f.getAs(t, token, path); resp.StatusCode != 403 {
			t.Errorf("GET %s: %d", path, resp.StatusCode)
		}
	}
	if resp, _ := f.postAs(t, token, "/v1/inference/endpoints/ep/budget", `{"budget":"alpha"}`); resp.StatusCode != 403 {
		t.Errorf("bind: %d", resp.StatusCode)
	}
	// A revoked credential is refused before anything is reserved.
	f.call("POST", "/v1/inference/credentials/"+id+"/revoke", "", 200)
	calls, held := up.calls.Load(), len(f.requests(t))
	if resp, raw := f.postAs(t, token, "/v1/chat/completions", chatBody); resp.StatusCode != 401 {
		t.Errorf("revoked: %d %s", resp.StatusCode, raw)
	}
	if up.calls.Load() != calls || len(f.requests(t)) != held {
		t.Error("a revoked credential reserved money or reached the provider")
	}
	f.settled(t, held)
}

func TestApplicationCredentialLimits(t *testing.T) {
	f, up := readyFixture(t, okReply)
	// The allowance covers exactly one reserve of 0.50.
	_, token := f.application(t, "0.50", "")
	if resp, raw := f.postAs(t, token, "/v1/chat/completions", chatBody); resp.StatusCode != 200 {
		t.Fatalf("%d %s", resp.StatusCode, raw)
	}
	resp, raw := f.postAs(t, token, "/v1/chat/completions", chatBody)
	if resp.StatusCode < 400 || resp.StatusCode >= 500 || up.calls.Load() != 1 {
		t.Errorf("over allowance: %d %s (provider calls %d)", resp.StatusCode, raw, up.calls.Load())
	}
	// Model outside the grant, and limits tighter than the endpoint's.
	f.register(t, up.URL, endpointOptions{name: "other", budget: "alpha"})
	if resp, raw := f.postAs(t, token, "/v1/chat/completions", strings.Replace(chatBody, `"ep"`, `"other"`, 1)); resp.StatusCode != 403 {
		t.Errorf("ungranted model: %d %s", resp.StatusCode, raw)
	}
	f.settled(t, 1)
	_, narrow := f.application(t, "5.00", `,"max_input_chars":10`)
	if resp, raw := f.postAs(t, narrow, "/v1/chat/completions", `{"model":"ep","messages":[{"role":"user","content":"this is longer than ten"}]}`); resp.StatusCode != 422 {
		t.Errorf("input limit: %d %s", resp.StatusCode, raw)
	}
	if up.calls.Load() != 1 {
		t.Errorf("provider calls %d", up.calls.Load())
	}
}

// --- Settlement ---------------------------------------------------------------------

// admit reserves one request through the same path a call takes, then stops
// before dispatch so a test decides how it ends.
func (f *inferenceFixture) admit(t *testing.T, id string) *admitted {
	t.Helper()
	tree, err := looseJSON([]byte(chatBody))
	if err != nil {
		t.Fatal(err)
	}
	req, errs := parseChatRequest(tree)
	if len(errs) > 0 {
		t.Fatal(errs)
	}
	ws := workspace{space: "home", schema: "home", tenant: "demo"}
	run, err := f.a.prepare(t.Context(), ws, principal{method: "operator_token", role: "admin"}, req, id, nil, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	return run
}

func TestRequestSettlesExactlyOnce(t *testing.T) {
	f, _ := readyFixture(t, okReply)
	const id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
	run := f.admit(t, id)
	if pending := f.requests(t); len(pending) != 1 || pending[0].Status != "pending" {
		t.Fatalf("admitted %+v", pending)
	}
	if b := f.budget(t, "alpha"); b["held_usd"] != "0.500000" {
		t.Fatalf("budget %v", b)
	}
	ctx := t.Context()
	var first fields
	first.set("status", "failed")
	first.set("failure_code", "response_failed")
	if err := run.settleNow(ctx, "", first); err != nil {
		t.Fatal(err)
	}
	// Each later outcome (a late provider reply, a disconnect, a retry of the
	// settlement) is refused and leaves the first one in place.
	var late fields
	late.set("status", "completed")
	for _, err := range []error{
		run.settleNow(ctx, "0.000001", late),
		run.settleNow(ctx, "", first),
	} {
		if _, ok := err.(conflictText); !ok {
			t.Errorf("second settlement: %v", err)
		}
	}
	list := f.requests(t)
	if len(list) != 1 || list[0].Status != "failed" || list[0].Body["failure_code"] != "response_failed" {
		t.Errorf("stored %+v", list)
	}
	if b := f.budget(t, "alpha"); b["held_usd"] != "0.500000" || b["recorded_charges_usd"] != "0.000000" {
		t.Errorf("budget %v", b)
	}
}

func TestDuplicateAdmissionHoldsOnce(t *testing.T) {
	f, _ := readyFixture(t, okReply)
	const id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
	f.admit(t, id)
	tree, _ := looseJSON([]byte(chatBody))
	req, _ := parseChatRequest(tree)
	ws := workspace{space: "home", schema: "home", tenant: "demo"}
	_, err := f.a.prepare(t.Context(), ws, principal{method: "operator_token", role: "admin"}, req, id, nil, nil, nil)
	if err == nil {
		t.Fatal("a repeated request ID was admitted")
	}
	if b := f.budget(t, "alpha"); b["held_usd"] != "0.500000" || b["requests"] != float64(1) {
		t.Errorf("budget %v", b)
	}
	if list := f.requests(t); len(list) != 1 {
		t.Errorf("stored %+v", list)
	}
}

// --- Availability and retries -------------------------------------------------------

func TestInferenceRoutesWithoutDatabase(t *testing.T) {
	a := &api{rootSchema: "home", tenant: "demo", token: "secret"}
	for _, c := range []struct{ method, path, body string }{
		{"GET", "/v1/inference/endpoints", ""},
		{"GET", "/v1/inference/endpoints/ep", ""},
		{"POST", "/v1/inference/endpoints/ep/budget", `{"budget":"alpha"}`},
		{"GET", "/v1/inference/requests", ""},
		{"GET", "/v1/inference/requests/22222222-2222-4222-8222-222222222222", ""},
		{"POST", "/v1/chat/completions", chatBody},
	} {
		r := httptest.NewRequest(c.method, c.path, strings.NewReader(c.body))
		r.Header.Set("Authorization", "Bearer secret")
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		if w.Code != 503 {
			t.Errorf("%s %s: %d %s", c.method, c.path, w.Code, w.Body.String())
		}
	}
}

// putAlias stores a model name pointing at an endpoint, with its history event.
func (f *inferenceFixture) putAlias(t *testing.T, name, endpoint string, revision int) {
	t.Helper()
	ep := obj(f.call("GET", "/v1/inference/endpoints/"+endpoint, "", 200))
	body := fmt.Sprintf(`{"name":%q,"revision":%d,"enabled":true,"endpoint":%q,"project":"proj","endpoint_digest":%q,"budget_digest":%q}`,
		name, revision, endpoint, ep["digest"], obj(ep["budget"])["digest"])
	tree, err := looseJSON([]byte(body))
	if err != nil {
		t.Fatal(err)
	}
	full := body[:len(body)-1] + `,"digest":"` + contentDigest(tree) + `"}`
	ctx := t.Context()
	err = f.a.db.Write(ctx, "home", func(q database.Queries) error {
		if _, err := q.Exec(ctx, "INSERT INTO inference_aliases(name,body) VALUES($1,$2) ON CONFLICT(name) DO UPDATE SET body=excluded.body", name, full); err != nil {
			return err
		}
		_, err := q.Exec(ctx, "INSERT INTO inference_alias_events(name,revision,body) VALUES($1,$2,$3)", name, revision, full)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
}

func TestQueuedRetryKeepsTheModelNameVersion(t *testing.T) {
	release := make(chan struct{})
	var first sync.Once
	f := newInferenceFixture(t)
	old := newFake(t, func(w http.ResponseWriter, r *http.Request, b string) {
		first.Do(func() { <-release })
		okReply(w, r, b)
	})
	promoted := newFake(t, okReply)
	f.fund(t, "alpha", "50.00", "0.50", 8)
	f.register(t, old.URL, endpointOptions{name: "ep", budget: "alpha", concurrency: 1})
	f.register(t, promoted.URL, endpointOptions{name: "ep-next", budget: "alpha"})
	f.putAlias(t, "chat", "ep", 1)
	aliased := strings.Replace(chatBody, `"ep"`, `"chat"`, 1)

	holder := make(chan int, 1)
	go func() {
		resp, _ := f.post(t, aliased, nil)
		holder <- resp.StatusCode
	}()
	for old.calls.Load() == 0 {
		time.Sleep(10 * time.Millisecond)
	}
	// This caller named no version, and waits for the endpoint to free up.
	waiting := make(chan struct {
		code int
		body string
	}, 1)
	go func() {
		resp, raw := f.post(t, aliased, map[string]string{"X-Faraday-Queue-Seconds": "8"})
		waiting <- struct {
			code int
			body string
		}{resp.StatusCode, raw}
	}()
	time.Sleep(400 * time.Millisecond)
	// The name is promoted to another endpoint while it waits.
	f.putAlias(t, "chat", "ep-next", 2)
	close(release)
	<-holder
	got := <-waiting
	if got.code != 409 || decode(t, got.body)["detail"] == nil {
		t.Fatalf("queued retry: %d %s", got.code, got.body)
	}
	if promoted.calls.Load() != 0 {
		t.Errorf("a prompt written for the old version reached the promoted endpoint %d times", promoted.calls.Load())
	}
}
