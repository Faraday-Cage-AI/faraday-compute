package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// Inference routes: the OpenAI-compatible gateway and the reads around it.
// Model dispatch for AWS, managed GPU and traced endpoints stays in Python and
// is refused before anything is reserved. See backend/README.md.

var (
	endpointRoute = regexp.MustCompile(`^/v1/inference/endpoints/([^/]+?)(?:/(budget))?$`)
	requestRoute  = regexp.MustCompile(`^/v1/inference/requests/([^/]+)$`)
)

const chatBodyLimit = 2_097_152

func (a *api) inference(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path := r.URL.Path
	switch {
	case path == "/v1/chat/completions":
		a.chat(w, r, ws, p)
	case path == "/v1/inference/endpoints":
		a.endpointList(w, r, ws)
	case endpointRoute.MatchString(path):
		m := endpointRoute.FindStringSubmatch(path)
		if m[2] == "budget" {
			a.bindBudget(w, r, ws, m[1])
		} else {
			a.endpointGet(w, r, ws, m[1])
		}
	case path == "/v1/inference/requests":
		a.requestList(w, r, ws)
	case requestRoute.MatchString(path) && r.Method == "GET":
		a.requestGet(w, r, ws, p, requestRoute.FindStringSubmatch(path)[1])
	default:
		return false
	}
	return true
}

// --- Reads ----------------------------------------------------------------------

// available answers 503 when the operator runs without a database, as the
// chat handler does, instead of dereferencing it.
func (a *api) available(w http.ResponseWriter) bool {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return false
	}
	return true
}

func (a *api) endpointGet(w http.ResponseWriter, r *http.Request, ws workspace, name string) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	if !a.available(w) {
		return
	}
	var out object
	err := a.db.Read(r.Context(), ws.schema, func(q database.Queries) error {
		var err error
		out, err = describeWithFunding(r.Context(), q, name, &fundingPreview{})
		return err
	})
	inferenceResult(w, 200, out, err)
}

func describeWithFunding(ctx context.Context, q database.Queries, name string, funding *fundingPreview) (object, error) {
	p, err := readEndpoint(ctx, q, name, true, false)
	if err != nil {
		return nil, err
	}
	out := p.render()
	funding.describe(ctx, q, p, out)
	return out, nil
}

func (a *api) endpointList(w http.ResponseWriter, r *http.Request, ws workspace) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	if !a.available(w) {
		return
	}
	ctx := r.Context()
	out := []object{}
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		rows, err := q.Query(ctx, "SELECT name,enabled,body FROM inference_endpoints ORDER BY rowid DESC LIMIT 200")
		if err != nil {
			return err
		}
		type stored struct {
			name, body string
			enabled    int64
		}
		var list []stored
		for rows.Next() {
			var s stored
			if err := rows.Scan(&s.name, &s.enabled, &s.body); err != nil {
				rows.Close()
				return err
			}
			list = append(list, s)
		}
		rows.Close()
		if err := rows.Err(); err != nil {
			return err
		}
		funding := &fundingPreview{}
		for _, s := range list {
			p, err := describeEndpoint(ctx, q, s.name, s.enabled != 0, s.body, true, true)
			if err != nil {
				return err
			}
			item := p.render()
			funding.describe(ctx, q, p, item)
			out = append(out, item)
		}
		return nil
	})
	inferenceResult(w, 200, out, err)
}

func (a *api) requestList(w http.ResponseWriter, r *http.Request, ws workspace) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	if !a.available(w) {
		return
	}
	ctx := r.Context()
	out := []object{}
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		rows, err := q.Query(ctx, "SELECT id FROM inference_requests ORDER BY rowid DESC LIMIT 50")
		if err != nil {
			return err
		}
		var ids []string
		for rows.Next() {
			var id string
			if err := rows.Scan(&id); err != nil {
				rows.Close()
				return err
			}
			ids = append(ids, id)
		}
		rows.Close()
		if err := rows.Err(); err != nil {
			return err
		}
		for _, id := range ids {
			item, err := readRequest(ctx, q, id)
			if err != nil {
				return err
			}
			out = append(out, item)
		}
		return nil
	})
	inferenceResult(w, 200, out, err)
}

// pathUUID is a UUID path parameter in its canonical form.
func pathUUID(raw string) (string, bool) {
	text := strings.ToLower(raw)
	text = strings.TrimPrefix(text, "urn:uuid:")
	text = strings.Trim(text, "{}")
	hex := strings.ReplaceAll(text, "-", "")
	if len(hex) != 32 || strings.Trim(hex, "0123456789abcdef") != "" {
		return "", false
	}
	return hex[:8] + "-" + hex[8:12] + "-" + hex[12:16] + "-" + hex[16:20] + "-" + hex[20:], true
}

func (a *api) requestGet(w http.ResponseWriter, r *http.Request, ws workspace, p principal, raw string) {
	id, ok := pathUUID(raw)
	if !ok {
		respondValidation(w, validationErrors{{[]any{"request_id"}, "uuid_parsing"}})
		return
	}
	if !a.available(w) {
		return
	}
	ctx := r.Context()
	var out object
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		if p.method == "inference_credential" {
			// A credential reads only requests it made, and only while its
			// own policy still verifies.
			g, err := a.readGrant(ctx, q, ws, p)
			if err != nil {
				return err
			}
			var linked bool
			if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM inference_credential_requests WHERE credential_id=$1 AND request_id=$2)", g.id, id).Scan(&linked); err != nil {
				return err
			}
			if !linked {
				return errNoRecord
			}
			record, err := readRequest(ctx, q, id)
			if err != nil {
				return err
			}
			out = credentialReceipt(record)
			return nil
		}
		var err error
		out, err = readRequest(ctx, q, id)
		return err
	})
	inferenceResult(w, 200, out, err)
}

var errNoRecord = fmt.Errorf("%w", errors.New("not found"))

// credentialReceipt is InferenceCredentials.receipt: only what an application
// may see of its own request.
func credentialReceipt(record object) object {
	out := object{}
	for _, key := range []string{"id", "endpoint", "model", "alias_revision", "status", "started_at", "finished_at",
		"max_output_tokens", "usage", "estimated_token_cost_usd", "elapsed_ms", "service_ms", "streaming",
		"time_to_first_token_ms", "finish_reason", "failure_code"} {
		if v, ok := record[key]; ok {
			out[key] = v
		}
	}
	return out
}

func inferenceResult(w http.ResponseWriter, status int, out any, err error) {
	if errors.Is(err, errNoRecord) {
		reject(w, 404, "Resource not found")
		return
	}
	if err != nil {
		inferenceFailure(w, err)
		return
	}
	respond(w, status, out)
}

// bindBudget is POST /v1/inference/endpoints/{name}/budget: the one-time
// binding of a reviewed budget to an endpoint.
func (a *api) bindBudget(w http.ResponseWriter, r *http.Request, ws workspace, name string) {
	if r.Method != "POST" {
		methodNotAllowed(w, "POST")
		return
	}
	if !a.available(w) {
		return
	}
	body, errs, ok := decodeForm(w, r)
	if !ok {
		return
	}
	var which string
	if len(errs) == 0 {
		which, _ = text(&errs, body, "budget", true, 1, 63, nameShape)
		extras(&errs, body, "budget")
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	ctx := r.Context()
	err := budgetLedger.Write(ctx, a.db, ws.schema, func(q database.Queries) error {
		// One-time binding; destination, request limits and credentials stay immutable.
		if _, err := readEndpoint(ctx, q, name, true, false); err != nil {
			return err
		}
		return budgetLedger.Bind(ctx, q, name, which)
	})
	if err != nil {
		inferenceFailure(w, err)
		return
	}
	var out object
	err = a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var err error
		out, err = describeWithFunding(ctx, q, name, &fundingPreview{})
		return err
	})
	inferenceResult(w, 200, out, err)
}

// --- Chat completions -----------------------------------------------------------

// chatCall is one validated request to /v1/chat/completions.
type chatCall struct {
	shadowExpected string
	req            *chatRequest
	id             string
	expectedAlias  string
	key            *providerKey
	queueSeconds   int
	p              principal
}

var (
	aliasDigestShape = regexp.MustCompile(`^[a-f0-9]{64}$`)
	keyProviders     = map[string]bool{"openai": true, "anthropic": true}
)

// readPersonalKey is read_personal_key: one matching provider and key.
func readPersonalKey(providers, keys []string) (*providerKey, bool) {
	if len(providers) != 1 || len(keys) != 1 {
		return nil, false
	}
	provider, key := providers[0], keys[0]
	if !keyProviders[provider] || len(key) < 1 || len(key) > 1024 ||
		strings.HasPrefix(key, "sk-ant-") && provider != "anthropic" ||
		strings.HasPrefix(key, "sk-proj-") && provider != "openai" {
		return nil, false
	}
	for _, c := range key {
		if c < 33 || c > 126 || c == ',' {
			return nil, false
		}
	}
	return &providerKey{provider, key}, true
}

func (a *api) chat(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "POST" {
		methodNotAllowed(w, "POST")
		return
	}
	if !a.available(w) {
		return
	}
	raw, ok := readLimited(w, r, chatBodyLimit)
	if !ok {
		return
	}
	call := &chatCall{p: p}
	tree, errs := decodeChatBody(raw, r.Header.Get("Content-Type"))
	if len(errs) > 0 && tree == nil {
		respondValidation(w, errs)
		return
	}
	errs = nil
	call.id, call.expectedAlias, call.queueSeconds = chatHeaders(r, &errs)
	req, bodyErrs := parseChatRequest(tree)
	errs = append(errs, bodyErrs...)
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	call.req = req
	// Read directly to keep provider credentials out of validation records and chat payloads.
	providers := r.Header.Values("X-Faraday-Provider")
	keys := r.Header.Values("X-Faraday-Provider-Key")
	if len(r.Header.Values("X-Faraday-OpenAI-Key")) > 0 || len(r.Header.Values("X-Faraday-Anthropic-Key")) > 0 {
		reject(w, 422, "Use the single-reply provider headers.")
		return
	}
	if len(providers) > 0 || len(keys) > 0 {
		key, ok := readPersonalKey(providers, keys)
		if len(providers) != 1 {
			reject(w, 422, "Provide one matching provider and key.")
			return
		}
		if !ok {
			reject(w, 422, "Provide one matching provider and key.")
			return
		}
		if req.stream || call.expectedAlias != "" {
			reject(w, 422, "Use a direct endpoint with stream=false for your own key.")
			return
		}
		call.key = key
	}
	if call.id == "" {
		call.id = newUUID()
	}
	if req.stream {
		if call.queueSeconds > 0 {
			reject(w, 422, "Waiting for a slot requires stream=false.")
			return
		}
		a.chatStream(w, r, ws, call)
		return
	}
	a.chatComplete(w, r, ws, call)
}

// decodeChatBody parses the JSON body as FastAPI does for a model. A nil tree
// with errors is a body that could not be read at all.
func decodeChatBody(raw []byte, contentType string) (any, validationErrors) {
	if len(raw) == 0 {
		return nil, validationErrors{{[]any{}, "missing"}}
	}
	media, _, err := mime.ParseMediaType(contentType)
	if err != nil || !strings.HasPrefix(media, "application/") || media != "application/json" && !strings.HasSuffix(media, "+json") {
		return nil, validationErrors{{[]any{}, "model_attributes_type"}}
	}
	tree, err := looseJSON(raw)
	if err != nil {
		position := len(raw)
		dec := json.NewDecoder(bytes.NewReader(raw))
		dec.UseNumber()
		var sink any
		if derr := dec.Decode(&sink); derr != nil {
			if syntax, ok := derr.(*json.SyntaxError); ok {
				position = max(int(syntax.Offset)-1, 0)
			}
		} else {
			position = int(dec.InputOffset())
		}
		return nil, validationErrors{{[]any{position}, "json_invalid"}}
	}
	if _, ok := tree.(*omap); !ok {
		return nil, validationErrors{{[]any{}, "model_attributes_type"}}
	}
	return tree, nil
}

// chatHeaders reads and checks the request headers Python declares.
func chatHeaders(r *http.Request, errs *validationErrors) (id, alias string, queue int) {
	if v := r.Header.Get("Idempotency-Key"); v != "" {
		if u, ok := pathUUID(v); ok {
			id = u
		} else {
			errs.add("uuid_parsing", "header", "idempotency-key")
		}
	}
	if v := r.Header.Get("X-Faraday-Alias-Digest"); v != "" {
		if aliasDigestShape.MatchString(v) {
			alias = v
		} else {
			errs.add("string_pattern_mismatch", "header", "x-faraday-alias-digest")
		}
	}
	if v := r.Header.Get("X-Faraday-Batch-Window-Ms"); v != "" && v != "auto" {
		if n, err := strconv.Atoi(strings.TrimSpace(v)); err != nil || n < 0 || n > 25 {
			errs.add("int_parsing", "header", "x-faraday-batch-window-ms")
		}
	}
	if v := r.Header.Get("X-Faraday-Queue-Seconds"); v != "" {
		n, err := strconv.Atoi(strings.TrimSpace(v))
		switch {
		case err != nil:
			errs.add("int_parsing", "header", "x-faraday-queue-seconds")
		case n < 0:
			errs.add("greater_than_equal", "header", "x-faraday-queue-seconds")
		case n > 15:
			errs.add("less_than_equal", "header", "x-faraday-queue-seconds")
		default:
			queue = n
		}
	}
	return id, alias, queue
}

// route is InferenceService.route_request: a model name resolves to its
// reviewed endpoint, and a caller that pinned a version gets that version or
// a refusal.
func (a *api) route(ctx context.Context, ws workspace, call *chatCall) (*chatRequest, *aliasBinding, error) {
	req, expected := call.req, call.expectedAlias
	alias, err := a.resolveAlias(ctx, ws, req.model)
	if err != nil {
		return nil, nil, err
	}
	if expected != "" && (alias == nil || alias.digest != expected) {
		e := infErr(409, "The model name changed. Refresh its target before sending.", "model_changed")
		e.before = true
		return nil, nil, e
	}
	if alias == nil {
		return req, nil, nil
	}
	routed := *req
	routed.model, err = alias.selectTarget(call.id, call.shadowExpected)
	if err != nil {
		return nil, nil, err
	}
	return &routed, alias, nil
}

// --- Non-streaming --------------------------------------------------------------

// gate is the bounded pre-dispatch waiting of one operator process. The
// database admits every call; this only decides who retries when.
type queueGate struct {
	mu      sync.Mutex
	waiting []*waiter
	changed chan struct{}
}

type waiter struct{ owner string }

var inferenceGate = &queueGate{changed: make(chan struct{})}

const (
	maxWaiting = 32
	perOwner   = 2
)

func (g *queueGate) notify() {
	g.mu.Lock()
	close(g.changed)
	g.changed = make(chan struct{})
	g.mu.Unlock()
}

func (g *queueGate) join(owner string) (*waiter, <-chan struct{}, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	same := 0
	for _, w := range g.waiting {
		if w.owner == owner {
			same++
		}
	}
	if len(g.waiting)+1 > maxWaiting || same+1 > perOwner {
		return nil, nil, queueRefusal("The waiting list is full. No model call was made.", 429)
	}
	w := &waiter{owner}
	g.waiting = append(g.waiting, w)
	return w, g.changed, nil
}

func (g *queueGate) leave(w *waiter) {
	g.mu.Lock()
	defer g.mu.Unlock()
	for i, x := range g.waiting {
		if x == w {
			g.waiting = append(g.waiting[:i], g.waiting[i+1:]...)
			return
		}
	}
}

func queueRefusal(message string, status int) *inferenceError {
	e := &inferenceError{status: status, message: message, plain: true,
		headers: map[string]string{"Retry-After": "1", "X-Faraday-Request-Accepted": "false"}}
	return e
}

// busy reports a refusal that nothing was reserved for and that a wait can fix.
func busy(err error) bool {
	var e *inferenceError
	if errors.As(err, &e) {
		return e.before && (e.code == "endpoint_busy" || e.code == "budget_busy")
	}
	var r *budget.RequestError
	return errors.As(err, &r) && r.Code == "budget_busy"
}

func (a *api) chatComplete(w http.ResponseWriter, r *http.Request, ws workspace, call *chatCall) {
	ctx := r.Context()
	started := time.Now()
	var check func() error
	var deadline time.Time
	owner := call.p.email
	if call.p.method == "inference_credential" {
		owner = call.p.credentialID
	}
	if owner == "" {
		owner = "operator"
	}
	if call.queueSeconds > 0 {
		// Pin the model name's version for every retry, even for a caller who
		// did not ask for one: a promotion while waiting must not send the
		// prompt to the new endpoint.
		_, alias, err := a.route(ctx, ws, call)
		if err != nil {
			inferenceFailure(w, err)
			return
		}
		if alias != nil {
			call.expectedAlias = alias.digest
		}
		deadline = started.Add(time.Duration(call.queueSeconds) * time.Second)
		check = func() error {
			if call.p.expires != 0 && call.p.expires <= time.Now().Unix() {
				return &inferenceError{status: 401, message: "Sign in again. No model call was made.", plain: true}
			}
			if !time.Now().Before(deadline) {
				return queueRefusal("The model is still busy. No model call was made.", 429)
			}
			return nil
		}
	}
	var slot *waiter
	defer func() {
		if slot != nil {
			inferenceGate.leave(slot)
		}
	}()
	for {
		if check != nil {
			if err := check(); err != nil {
				inferenceFailure(w, err)
				return
			}
			if ctx.Err() != nil {
				reject(w, 499, "Client disconnected before admission")
				return
			}
		}
		result, endpoint, err := a.completeOnce(ctx, ws, call, check, started)
		if err == nil {
			inferenceGate.notify()
			w.Header().Set("X-Faraday-Request-ID", call.id)
			respond(w, 200, result)
			_ = endpoint
			return
		}
		if call.queueSeconds == 0 || !busy(err) {
			inferenceFailure(w, err)
			return
		}
		// Only these refusals roll back before dispatch. Never repeat a
		// provider call, an ambiguous result or a denied allowance.
		if slot == nil {
			var changed <-chan struct{}
			var jerr error
			slot, changed, jerr = inferenceGate.join(owner)
			if jerr != nil {
				inferenceFailure(w, jerr)
				return
			}
			_ = changed
		}
		inferenceGate.mu.Lock()
		changed := inferenceGate.changed
		inferenceGate.mu.Unlock()
		wait := time.Until(deadline)
		timer := time.NewTimer(min(wait, time.Second))
		select {
		case <-changed:
		case <-timer.C:
		case <-ctx.Done():
		}
		timer.Stop()
	}
}

// completeOnce is InferenceService.complete plus the call it wraps.
func (a *api) completeOnce(ctx context.Context, ws workspace, call *chatCall, check func() error, serviceStart time.Time) (object, string, error) {
	req, alias, err := a.route(ctx, ws, call)
	if err != nil {
		return nil, "", err
	}
	if call.key != nil && alias != nil {
		return nil, "", infErr(422, "Choose the direct provider endpoint to use your own key", "")
	}
	if call.p.method == "inference_credential" {
		if req, err = a.prepareApplication(ctx, ws, call.p, req); err != nil {
			return nil, "", err
		}
	}
	release, err := a.db.SessionLock(ctx, ws.schema, "inference:"+call.id)
	if err != nil {
		if errors.Is(err, database.ErrLockBusy) {
			return nil, "", infErr(409, "This request still has an active local runner. Wait and refresh.", "").withID(call.id)
		}
		return nil, "", infErr(503, "Request runner tracking is unavailable. Ask the operator to check it.", "").withID(call.id)
	}
	defer release()
	run, err := a.prepare(ctx, ws, call.p, req, call.id, alias, call.key, check)
	if err != nil {
		var ie *inferenceError
		if errors.As(err, &ie) {
			ie.before = true
		}
		return nil, "", err
	}
	run.serviceStart = serviceStart
	// A caller that disconnects cannot cancel a provider call that is already
	// admitted: it runs to a recorded outcome.
	detached := context.WithoutCancel(ctx)
	started := time.Now()
	done, derr := run.up.complete(detached, req.pyWireMessages(), run.limit, req.tools)
	if derr != nil {
		var f *failure
		code, name := "response_failed", "ValueError"
		if errors.As(derr, &f) {
			code, name = f.code, f.name
		}
		detail := fields{}
		detail.set("status", "failed")
		detail.set("error", name)
		detail.set("failure_code", code)
		detail.set("elapsed_ms", elapsed(started))
		if err := run.settleNow(detached, "", detail); err != nil {
			return nil, "", err
		}
		return nil, "", infErr(502, "The model request did not return a valid response. Usage may be unknown; no automatic retry was made.", code).withID(call.id)
	}
	record, err := run.finish(detached, done, started, nil)
	if err != nil {
		return nil, "", err
	}
	if call.shadowExpected != "" {
		return record, run.profile.cfg.Name, nil
	}
	model, _ := record["model"].(string)
	if model == "" {
		model = run.profile.cfg.Name
	}
	message := object{"role": "assistant"}
	switch {
	case done.text != "":
		message["content"] = done.text
	case len(done.toolCalls) > 0:
		message["content"] = nil
	default:
		message["content"] = ""
	}
	if len(done.toolCalls) > 0 {
		message["tool_calls"] = []any{canonical(done.toolCalls[0].dump())}
	}
	var finishReason any
	if done.finishReason != "" {
		finishReason = done.finishReason
	}
	var faraday any = record
	if call.p.method == "inference_credential" {
		faraday = credentialReceipt(record)
	}
	return object{
		"id": call.id, "object": "chat.completion", "created": time.Now().Unix(), "model": model,
		"choices": []any{object{"index": 0, "message": message, "finish_reason": finishReason}},
		"usage":   canonical(usageRecord(done)), "faraday": faraday,
	}, run.profile.cfg.Name, nil
}

// --- Streaming ------------------------------------------------------------------

var activeStreams atomic.Int32

const maxActiveStreams = 8

type streamSession struct {
	a        *api
	run      *admitted
	call     *chatCall
	control  *streamControl
	queue    chan any
	finished chan struct{}
	created  int64
	model    string
	first    atomic.Pointer[float64]
	ctx      context.Context // detached: accounting outlives the connection
}

func (s *streamSession) chunk(delta object, finish any, extra object) object {
	if delta == nil {
		delta = object{}
	}
	out := object{
		"id": s.run.id, "object": "chat.completion.chunk", "created": s.created, "model": s.model,
		"choices": []any{object{"index": 0, "delta": delta, "finish_reason": finish}},
	}
	for k, v := range extra {
		out[k] = v
	}
	return out
}

// offer queues an event. It blocks while the client reads slowly, and gives
// up when the stream is stopped.
func (s *streamSession) offer(item any) error {
	for {
		if err := s.control.check(); err != nil {
			return err
		}
		select {
		case s.queue <- item:
			return nil
		case <-time.After(100 * time.Millisecond):
		case <-s.control.ctx.Done():
		}
	}
}

// fail queues the final error. A slow reader still receives it: the oldest
// queued event is dropped to make room.
func (s *streamSession) fail(code string) {
	value := object{
		"error": object{
			"type": "inference_stream_error", "code": code,
			"message": "The stream did not finish. Keep this request ID and inspect its outcome. " +
				"Provider work or charges may remain; no automatic retry was made.",
		},
		"request_id": s.run.id,
	}
	for {
		select {
		case s.queue <- value:
			return
		default:
			select {
			case <-s.queue:
			default:
			}
		}
	}
}

func (s *streamSession) produce() {
	started := time.Now()
	settled := false
	var final *completion
	var receipt any
	var usage any
	defer func() {
		s.control.close()
		s.run.release()
		activeStreams.Add(-1)
		close(s.finished)
	}()
	err := func() error {
		if err := s.offer(s.chunk(object{"role": "assistant", "content": ""}, nil, nil)); err != nil {
			return err
		}
		done, err := s.run.up.stream(s.control, s.call.req.pyWireMessages(), s.run.limit, s.call.req.includeUsage, func(text string) error {
			if s.first.Load() == nil {
				ms := float64(time.Since(started).Microseconds()) / 1000
				s.first.Store(&ms)
			}
			return s.offer(s.chunk(object{"content": text}, nil, nil))
		})
		if err != nil {
			return err
		}
		extra := fields{}
		extra.set("streaming", true)
		if ms := s.first.Load(); ms != nil {
			extra.set("time_to_first_token_ms", pyFloat(*ms))
		} else {
			extra.set("time_to_first_token_ms", nil)
		}
		record, err := s.run.finish(s.ctx, done, started, extra)
		if err != nil {
			return err
		}
		settled, final = true, done
		receipt = record
		if s.call.p.method == "inference_credential" {
			receipt = credentialReceipt(record)
		}
		usage = canonical(usageRecord(done))
		return nil
	}()
	if err == nil {
		// A downstream disconnect cannot turn a validated provider completion
		// into a failed model trace after it has been accounted for.
		err = s.offer(s.chunk(nil, nilIfEmpty(final.finishReason), object{"faraday": receipt}))
		if err == nil && s.call.req.includeUsage {
			chunk := s.chunk(nil, nil, object{"usage": usage})
			chunk["choices"] = []any{}
			err = s.offer(chunk)
		}
		if err == nil {
			err = s.offer("[DONE]")
		}
	}
	if err == nil {
		return
	}
	code := s.control.reason()
	if code == "" {
		code = "stream_invalid_response"
	}
	if !settled {
		status := "failed"
		if s.control.stopped() || errors.Is(err, errInterrupted) {
			status = "interrupted"
		}
		detail := fields{}
		detail.set("status", status)
		detail.set("failure_code", code)
		detail.set("error", streamErrorName(err))
		detail.set("streaming", true)
		detail.set("provider_outcome_verified", false)
		if ms := s.first.Load(); ms != nil {
			detail.set("time_to_first_token_ms", pyFloat(*ms))
		} else {
			detail.set("time_to_first_token_ms", nil)
		}
		detail.set("elapsed_ms", elapsed(started))
		if serr := s.run.settleNow(s.ctx, "", detail); serr != nil {
			code = "stream_accounting_unavailable"
		}
	}
	s.fail(code)
}

// streamErrorName is the Python exception class recorded with a failed stream.
func streamErrorName(err error) string {
	var named *failure
	switch {
	case errors.As(err, &named):
		return named.name
	case errors.Is(err, errInterrupted):
		return "StreamInterrupted"
	case errors.Is(err, context.DeadlineExceeded):
		return "TimeoutError"
	}
	return "ValueError"
}

func (a *api) chatStream(w http.ResponseWriter, r *http.Request, ws workspace, call *chatCall) {
	serviceStart := time.Now()
	ctx := r.Context()
	req, alias, err := a.route(ctx, ws, call)
	if err == nil && call.p.method == "inference_credential" {
		req, err = a.prepareApplication(ctx, ws, call.p, req)
	}
	if err != nil {
		inferenceFailure(w, err)
		return
	}
	if activeStreams.Add(1) > maxActiveStreams {
		activeStreams.Add(-1)
		inferenceFailure(w, infErr(429, "The host already has eight streams in flight", "").withID(call.id))
		return
	}
	started := false
	defer func() {
		if !started {
			activeStreams.Add(-1)
		}
	}()
	release, err := a.db.SessionLock(ctx, ws.schema, "inference:"+call.id)
	if err != nil {
		if errors.Is(err, database.ErrLockBusy) {
			inferenceFailure(w, infErr(409, "This request still has an active runner", "").withID(call.id))
			return
		}
		inferenceFailure(w, infErr(503, "Request runner tracking is unavailable. Ask the operator to check it.", "").withID(call.id))
		return
	}
	run, err := a.prepare(ctx, ws, call.p, req, call.id, alias, nil, nil)
	if err != nil {
		release()
		inferenceFailure(w, err)
		return
	}
	run.serviceStart = serviceStart
	run.release = release
	detached := context.WithoutCancel(ctx)
	s := &streamSession{
		a: a, run: run, call: call, queue: make(chan any, 32), finished: make(chan struct{}),
		created: time.Now().Unix(), model: run.model, ctx: detached,
	}
	window := time.Duration(run.profile.cfg.Limits.TimeoutSeconds) * time.Second
	s.control = newStreamControl(ctx, window)
	started = true
	go s.produce()

	h := w.Header()
	h.Set("Content-Type", "text/event-stream; charset=utf-8")
	h.Set("Cache-Control", "no-store, no-transform")
	h.Set("X-Accel-Buffering", "no")
	h.Set("X-Faraday-Request-ID", call.id)
	w.WriteHeader(200)
	flusher, _ := w.(http.Flusher)
	flush := func() {
		if flusher != nil {
			flusher.Flush()
		}
	}
	flush()
	last := time.Now()
	tick := time.NewTicker(250 * time.Millisecond)
	defer tick.Stop()
	defer func() {
		// The connection ended or the stream did: stop provider work that is
		// still running. A finished stream ignores this.
		select {
		case <-s.finished:
		default:
			s.control.stop("client_disconnected")
		}
	}()
	for {
		select {
		case item := <-s.queue:
			if err := writeEvent(w, item); err != nil {
				s.control.stop("client_disconnected")
				return
			}
			flush()
			last = time.Now()
			if text, ok := item.(string); ok && text == "[DONE]" {
				return
			}
			if m, ok := item.(object); ok && m["error"] != nil {
				return
			}
		case <-tick.C:
			select {
			case <-s.finished:
				if len(s.queue) == 0 {
					return
				}
				continue
			default:
			}
			if time.Since(last) >= 10*time.Second {
				if _, err := io.WriteString(w, ": waiting\n\n"); err != nil {
					s.control.stop("client_disconnected")
					return
				}
				flush()
				last = time.Now()
			}
		case <-ctx.Done():
			s.control.stop("client_disconnected")
			return
		}
	}
}

func writeEvent(w io.Writer, item any) error {
	var data string
	if text, ok := item.(string); ok {
		data = text
	} else {
		var b bytes.Buffer
		enc := json.NewEncoder(&b)
		enc.SetEscapeHTML(false)
		if err := enc.Encode(item); err != nil {
			return err
		}
		data = strings.TrimSuffix(b.String(), "\n")
	}
	_, err := io.WriteString(w, "data: "+data+"\n\n")
	return err
}
