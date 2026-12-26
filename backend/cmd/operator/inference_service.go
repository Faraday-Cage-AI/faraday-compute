package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"math"
	"math/big"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// The inference gateway: admission under the workspace write lock, one hold
// per request, and a single settlement. A request is reserved, dispatched to
// its registered destination and settled exactly once; an interrupted,
// failed or unreadable reply keeps its hold until an operator reviews it.
// Mirrors src/faraday_compute/inference.py.

// inferenceError is InferenceError and the plain HTTP errors around it.
type inferenceError struct {
	status    int
	message   string
	requestID string
	code      string
	before    bool // raised before this call took a reservation
	plain     bool // body is only {"detail": ...}
	headers   map[string]string
}

func (e *inferenceError) Error() string { return e.message }

func infErr(status int, message, code string) *inferenceError {
	return &inferenceError{status: status, message: message, code: code}
}

func (e *inferenceError) withID(id string) *inferenceError { e.requestID = id; return e }

// credError is InferenceCredentialError: {"detail"} and a retry hint on 429.
func credError(status int, message string) *inferenceError {
	e := &inferenceError{status: status, message: message, plain: true}
	if status == 429 {
		e.headers = map[string]string{"Retry-After": "60"}
	}
	return e
}

// conflictText is store.Conflict.
type conflictText string

func (c conflictText) Error() string { return string(c) }

// inferenceFailure writes an error as the Python operator renders it.
func inferenceFailure(w http.ResponseWriter, err error) {
	var ie *inferenceError
	var refused *budget.RequestError
	var conflicted *budget.Conflict
	var api apiError
	var text conflictText
	switch {
	case errors.As(err, &ie):
		for k, v := range ie.headers {
			w.Header().Set(k, v)
		}
		if ie.plain {
			respond(w, ie.status, map[string]string{"detail": ie.message})
			return
		}
		body := object{"detail": ie.message, "request_id": nil}
		if ie.requestID != "" {
			body["request_id"] = ie.requestID
			w.Header().Set("X-Faraday-Request-ID", ie.requestID)
		}
		if ie.code == "monthly_budget" || ie.code == "python_only" {
			body["code"] = ie.code
		}
		respond(w, ie.status, body)
	case errors.As(err, &refused):
		respond(w, refused.Status, object{"detail": refused.Message, "request_id": nil})
	case errors.As(err, &conflicted):
		reject(w, 409, conflicted.Message)
	case errors.As(err, &text):
		reject(w, 409, string(text))
	case errors.As(err, &api):
		reject(w, api.code, api.message)
	case errors.Is(err, pgx.ErrNoRows), errors.Is(err, budget.ErrNotFound):
		reject(w, 404, "Resource not found")
	default:
		slog.Error("inference request failed", "error", err)
		reject(w, 503, unavailable.detail)
	}
}

// --- Aliases --------------------------------------------------------------------

// aliasBinding is a verified model name that points at one reviewed endpoint.
type aliasBinding struct {
	lane, stage, expected           string
	selected                        object
	name, digest, endpoint, project string
	endpointDigest, budgetDigest    string
	revision                        int64
	enabled                         bool
	rollout                         bool
	body                            *omap
}

func readAlias(raw, name string) (*aliasBinding, error) {
	bad := conflictText("Model name history failed its integrity check")
	tree, err := looseJSON([]byte(raw))
	record, ok := tree.(*omap)
	if err != nil || !ok {
		return nil, bad
	}
	body := newOmap()
	for _, k := range record.keys {
		if k != "digest" {
			body.set(k, record.vals[k])
		}
	}
	b := &aliasBinding{body: record}
	b.name, _ = mustGet(record, "name").(string)
	b.digest, _ = mustGet(record, "digest").(string)
	revision, isInt := mustGet(record, "revision").(pyInt)
	enabled, isBool := mustGet(record, "enabled").(bool)
	if b.name != name || !isInt || !revision.n.IsInt64() || revision.n.Int64() < 1 || !isBool || contentDigest(body) != b.digest {
		return nil, bad
	}
	b.revision, b.enabled = revision.n.Int64(), enabled
	b.endpoint, _ = mustGet(record, "endpoint").(string)
	b.project, _ = mustGet(record, "project").(string)
	b.endpointDigest, _ = mustGet(record, "endpoint_digest").(string)
	b.budgetDigest, _ = mustGet(record, "budget_digest").(string)
	if !nameShape.MatchString(b.endpoint) || !nameShape.MatchString(b.project) ||
		!digestPattern.MatchString(b.endpointDigest) || !digestPattern.MatchString(b.budgetDigest) {
		return nil, bad
	}
	r, _ := record.get("rollout")
	b.rollout = r != nil
	return b, nil
}

// currentAlias is InferenceAliases._current: the stored name, and its history
// event for the same revision, must agree.
func currentAlias(ctx context.Context, q database.Queries, name string) (*aliasBinding, error) {
	var raw string
	if err := q.QueryRow(ctx, "SELECT body FROM inference_aliases WHERE name=$1", name).Scan(&raw); err != nil {
		return nil, err
	}
	b, err := readAlias(raw, name)
	if err != nil {
		return nil, err
	}
	var event string
	err = q.QueryRow(ctx, "SELECT body FROM inference_alias_events WHERE name=$1 AND revision=$2", name, b.revision).Scan(&event)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, conflictText("Model name history does not match its current version")
	}
	if err != nil {
		return nil, err
	}
	e, err := readAlias(event, name)
	if err != nil {
		return nil, err
	}
	if e.digest != b.digest {
		return nil, conflictText("Model name history does not match its current version")
	}
	return b, nil
}

// checkAliasBinding is check_binding: the name must still be the version that
// was resolved, enabled, and aim at the endpoint and budget that were reviewed.
func checkAliasBinding(ctx context.Context, q database.Queries, b *aliasBinding) error {
	current, err := currentAlias(ctx, q, b.name)
	if err != nil {
		return err
	}
	if current.digest != b.digest {
		return infErr(409, "The model name changed; review it before retrying", "model_changed")
	}
	if !current.enabled {
		return infErr(403, "This model name is paused", "model_paused")
	}
	p, err := readEndpoint(ctx, q, current.endpoint, false, false)
	if errors.Is(err, pgx.ErrNoRows) {
		return conflictText("Choose an endpoint already registered on this host")
	}
	if err != nil {
		return err
	}
	if p.digest != current.endpointDigest || p.definition == nil || p.definition.Digest != current.budgetDigest {
		return conflictText("The endpoint or budget differs from the version reviewed")
	}
	if p.definition.Config.Project != current.project {
		return conflictText("A model name must stay within its original budget project")
	}
	return nil
}

// resolveAlias is InferenceAliases.resolve; nil means the name is an endpoint.
func (a *api) resolveAlias(ctx context.Context, ws workspace, name string) (*aliasBinding, error) {
	var found *aliasBinding
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var raw string
		err := q.QueryRow(ctx, "SELECT body FROM inference_aliases WHERE name=$1", name).Scan(&raw)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		if err != nil {
			return err
		}
		b, err := readAlias(raw, name)
		if err != nil {
			return err
		}
		if err := checkAliasBinding(ctx, q, b); err != nil {
			return err
		}
		found = b
		return nil
	})
	return found, err
}

// --- Application credentials ----------------------------------------------------

// appGrant is one verified application policy, read inside the caller's
// transaction.
type appGrant struct {
	id                                                           string
	project                                                      string
	models                                                       map[string][2]string // endpoint -> digest, budget digest
	maxUSD                                                       budget.Decimal
	maxRequests, perMinute, maxConcurrency, maxInput, maxOutputs int64
	window                                                       string
	windowUsed                                                   int64
}

func intOf(v any) int64 {
	switch n := v.(type) {
	case int64:
		return n
	case float64:
		return int64(n)
	}
	if s, ok := v.(interface{ Int64() (int64, error) }); ok {
		i, _ := s.Int64()
		return i
	}
	return 0
}

func (a *api) readGrant(ctx context.Context, q database.Queries, ws workspace, p principal) (*appGrant, error) {
	c, err := lookup(ctx, q, ws, true, p.credentialID, p.binding)
	if errors.Is(err, invalid) || errors.Is(err, pgx.ErrNoRows) {
		return nil, credError(401, "Inference credential is invalid, expired or revoked")
	}
	if err != nil {
		return nil, err
	}
	spec, _ := c.policy["spec"].(map[string]any)
	g := &appGrant{id: c.id, models: map[string][2]string{}}
	g.project, _ = spec["project"].(string)
	for _, m := range asList(spec["models"]) {
		mm, _ := m.(map[string]any)
		endpoint, _ := mm["endpoint"].(string)
		d, _ := mm["digest"].(string)
		bd, _ := mm["budget_digest"].(string)
		g.models[endpoint] = [2]string{d, bd}
	}
	if u, kind := budget.ParseUSD(spec["max_usd"]); kind == "" {
		g.maxUSD = u
	} else {
		return nil, credError(403, "Application policy integrity check failed")
	}
	g.maxRequests, g.perMinute, g.maxConcurrency = intOf(spec["max_requests"]), intOf(spec["requests_per_minute"]), intOf(spec["max_concurrency"])
	g.maxInput, g.maxOutputs = intOf(spec["max_input_chars"]), intOf(spec["max_output_tokens"])
	if g.maxRequests < 1 || g.perMinute < 1 || g.maxConcurrency < 1 || g.maxInput < 1 || g.maxOutputs < 1 {
		return nil, credError(403, "Application policy integrity check failed")
	}
	if err := q.QueryRow(ctx, `SELECT coalesce("window",''),window_used FROM inference_credentials WHERE id=$1`, c.id).Scan(&g.window, &g.windowUsed); err != nil {
		return nil, err
	}
	return g, nil
}

func asList(v any) []any { l, _ := v.([]any); return l }

// checkGrant is _check_grant: the model and budget must be the ones approved.
func (g *appGrant) checkGrant(p *endpointProfile) error {
	grant, ok := g.models[p.cfg.Name]
	if !ok {
		return credError(403, "This model is outside the application's grant")
	}
	cfg := p.budgetConfig()
	if p.digest != grant[0] || cfg == nil || p.budgetDigest() != grant[1] || cfg.Project != g.project {
		return credError(403, "The approved model or budget configuration changed")
	}
	return nil
}

// checkRequest is _check_request; it returns the output limit to use.
func (g *appGrant) checkRequest(p *endpointProfile, req *chatRequest) (int, error) {
	if req.model != p.cfg.Name {
		return 0, credError(403, "This model is outside the application's grant")
	}
	tokens := min(g.maxOutputs, int64(p.cfg.Limits.MaxOutputToks))
	if req.hasMaxTokens {
		tokens = int64(req.maxTokens)
	}
	if int64(req.inputCharacters()) > g.maxInput || tokens > g.maxOutputs {
		return 0, credError(422, "Reduce the request to the application's input and output limits")
	}
	return int(tokens), nil
}

// prepareApplication is InferenceCredentials.prepare: confirm the grant for
// this model and fix the output limit before anything is reserved.
func (a *api) prepareApplication(ctx context.Context, ws workspace, p principal, req *chatRequest) (*chatRequest, error) {
	var out *chatRequest
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		g, err := a.readGrant(ctx, q, ws, p)
		if err != nil {
			return err
		}
		if _, ok := g.models[req.model]; !ok {
			return credError(403, "This model is outside the application's grant")
		}
		profile, err := readEndpoint(ctx, q, req.model, false, false)
		if errors.Is(err, pgx.ErrNoRows) {
			return credError(403, "The approved model configuration is unavailable")
		}
		if err != nil {
			return err
		}
		if err := g.checkGrant(profile); err != nil {
			return err
		}
		tokens, err := g.checkRequest(profile, req)
		if err != nil {
			return err
		}
		copyOf := *req
		copyOf.maxTokens, copyOf.hasMaxTokens = tokens, true
		out = &copyOf
		return nil
	})
	return out, err
}

// consume is InferenceCredentials.consume: charge the request against the
// grant read in this dispatch transaction.
func (a *api) consume(ctx context.Context, q database.Queries, ws workspace, p principal, id string, profile *endpointProfile, req *chatRequest, reserved budget.Decimal) error {
	g, err := a.readGrant(ctx, q, ws, p)
	if err != nil {
		return err
	}
	if err := g.checkGrant(profile); err != nil {
		return err
	}
	if _, err := g.checkRequest(profile, req); err != nil {
		return err
	}
	t, err := totals(ctx, q, g.id, true)
	var denied apiError
	if errors.As(err, &denied) {
		return credError(denied.code, denied.message)
	}
	if err != nil {
		return err
	}
	available := max(0, g.maxUSD.Micro-t.held-t.charged)
	if max(0, g.maxRequests-int64(t.used)) < 1 || available < reserved.Micro {
		return credError(429, "Application request or spending allowance reached; ask the operator")
	}
	if int64(t.pending)+1 > g.maxConcurrency {
		return credError(429, "Application concurrency limit reached")
	}
	at := time.Now()
	window := at.UTC().Format("2006-01-02T15:04")
	count := int64(0)
	if g.window == window {
		count = g.windowUsed
	}
	if count+1 > g.perMinute {
		return credError(429, "Application rate limit reached; retry next minute")
	}
	if _, err := q.Exec(ctx, "INSERT INTO inference_credential_requests(request_id,credential_id) VALUES($1,$2)", id, g.id); err != nil {
		return err
	}
	_, err = q.Exec(ctx, `UPDATE inference_credentials SET last_used_at=$1,"window"=$2,window_used=$3 WHERE id=$4`, timestamp(at), window, count+1, g.id)
	return err
}

// --- Dispatch -------------------------------------------------------------------

// admitted is one admitted request: its reservation, destination and routing.
type admitted struct {
	serviceStart time.Time
	a            *api
	ws           workspace
	id           string
	req          *chatRequest
	profile      *endpointProfile
	up           *upstream
	limit        int
	alias        *aliasBinding
	p            principal
	model        string
	release      func()
}

func (r *admitted) application() bool { return r.p.method == "inference_credential" }

type providerKey struct{ provider, secret string }

// prepare is InferenceService._prepare: the checks and the reservation for
// one call. Whatever it returns was raised before this call took a hold.
func (a *api) prepare(ctx context.Context, ws workspace, p principal, req *chatRequest, id string, alias *aliasBinding, key *providerKey, check func() error) (*admitted, error) {
	var profile *endpointProfile
	var managed bool
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var err error
		if profile, err = readEndpoint(ctx, q, req.model, false, false); err != nil {
			return err
		}
		var run string
		switch err := q.QueryRow(ctx, "SELECT run_id FROM managed_endpoints WHERE endpoint=$1", req.model).Scan(&run); {
		case err == nil:
			managed = true
		case !errors.Is(err, pgx.ErrNoRows):
			return err
		}
		return nil
	})
	if err != nil {
		return nil, err
	}
	if why := profile.cfg.onPython(); why != "" || managed {
		if managed {
			why = "managed GPU endpoints"
		}
		return nil, infErr(501, "This operator does not serve "+why+" yet. Use the Python operator.", "python_only")
	}
	limit, err := previewRequest(req, profile)
	if err != nil {
		return nil, err
	}
	if profile.cfg.policyFault() != "" {
		return nil, conflictText("Endpoint configuration failed its integrity check")
	}
	secret := ""
	if key != nil {
		if profile.cfg.Provider != key.provider || !personalDestination(profile.cfg) {
			return nil, infErr(422, "The key must match an approved provider endpoint", "")
		}
		secret = key.secret
	}
	up, err := newUpstream(profile.cfg, secret)
	if err != nil {
		return nil, infErr(503, "The endpoint credential is missing or invalid on the operator host.", "credential_missing")
	}
	r := &admitted{a: a, ws: ws, id: id, req: req, profile: profile, up: up, limit: limit, alias: alias, p: p, model: req.model}
	if alias != nil {
		r.model = alias.name
	}
	if err := a.reserve(ctx, r, check); err != nil {
		return nil, err
	}
	return r, nil
}

// personalDestination is provider_config.personal_destination: a caller's own
// key is accepted only for the provider's canonical endpoint.
func personalDestination(c endpointConfig) bool {
	return (c.Provider == "openai" || c.Provider == "anthropic") && !present(c.AWS) && c.BaseURL == providerPresets[c.Provider].baseURL
}

// previewRequest is InferenceService.preview for a validated request: the
// limits that hold before any reservation. It returns the output token limit.
func previewRequest(req *chatRequest, p *endpointProfile) (int, error) {
	length := req.inputCharacters()
	if len(req.tools) > 0 && p.cfg.ToolCalling != "native" {
		return 0, infErr(422, "Register native tool support and a template reference for this endpoint.", "native_tools")
	}
	tokens := p.cfg.Limits.MaxOutputToks
	if req.hasMaxTokens {
		tokens = req.maxTokens
	}
	if length > p.cfg.Limits.MaxInputChars {
		return 0, infErr(422, "The conversation is too long for this endpoint. Start a new chat or shorten it.", "context_limit")
	}
	if tokens > p.cfg.Limits.MaxOutputToks {
		return 0, infErr(422, "Reduce the output token limit to this endpoint's maximum.", "output_limit")
	}
	return tokens, nil
}

// reserve is _reserve_group for one request: the admission, atomic under the
// workspace write lock. Nothing here holds the lock during generation.
func (a *api) reserve(ctx context.Context, r *admitted, check func() error) error {
	return a.db.Write(ctx, r.ws.schema, func(q database.Queries) error {
		if err := budget.BeginWrite(ctx, q); err != nil {
			return err
		}
		var used bool
		if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM inference_requests WHERE id=$1)", r.id).Scan(&used); err != nil {
			return err
		}
		if used {
			return infErr(409, "This request ID was already used. Inspect its outcome before sending again.", "").withID(r.id)
		}
		if r.alias != nil {
			if err := checkAliasBinding(ctx, q, r.alias); err != nil {
				return err
			}
		}
		profile, err := readEndpoint(ctx, q, r.req.model, true, false)
		if err != nil {
			return err
		}
		if r.alias != nil {
			s := aliasStore{ctx: ctx, q: q}
			if err := r.verifyAlias(&s, profile); err != nil {
				return err
			}
		}
		if !profile.enabled {
			return infErr(403, "This endpoint is disabled.", "endpoint_paused")
		}
		if profile.remaining < 1 {
			return infErr(429, "This endpoint has used its request allowance. Review usage with the operator.", "request_allowance")
		}
		if profile.pending > 0 {
			var batched bool
			if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM inference_requests WHERE endpoint=$1 AND status='pending' AND json_extract(body, '$.batch_id') IS NOT NULL)", profile.cfg.Name).Scan(&batched); err != nil {
				return err
			}
			if batched {
				return infErr(429, "Wait for the active requests to finish.", "endpoint_busy")
			}
		}
		if profile.pending+1 > int64(profile.cfg.Limits.MaxConcurrency) {
			return infErr(429, "This model already has its allowed requests in flight. Check recent requests.", "endpoint_busy")
		}
		if check != nil {
			if err := check(); err != nil {
				return err
			}
		}
		if profile.budget != nil {
			cfg := profile.budget.Config
			amount, _ := budget.ParseUSD(cfg.ReservePerRequestUSD)
			if err := monthlyBudget.RequireFunds(ctx, q, map[string]int64{cfg.Project: amount.Micro}, 0); err != nil {
				var exceeded *budget.BudgetExceeded
				if errors.As(err, &exceeded) {
					detail := exceeded.Error()
					if r.application() {
						detail = "Monthly budget reached. Ask a workspace admin to review Budgets."
					}
					return infErr(429, detail, "monthly_budget")
				}
				return err
			}
		}
		snapshot, err := budgetLedger.Reserve(ctx, q, profile.budget, []string{r.id})
		if err != nil {
			return err
		}
		if r.application() {
			reserved, _ := budget.ParseUSD(snapshot["reserved_usd"])
			if err := r.a.consume(ctx, q, r.ws, r.p, r.id, profile, r.req, reserved); err != nil {
				return err
			}
		}
		body := newOmap()
		body.set("endpoint", profile.cfg.Name)
		body.set("model", r.model)
		body.set("endpoint_digest", profile.digest)
		snap := newOmap()
		for _, k := range []string{"name", "digest", "reserved_usd"} {
			snap.set(k, snapshot[k])
		}
		body.set("budget_snapshot", snap)
		body.set("status", "pending")
		body.set("started_at", timestamp(time.Now()))
		body.set("max_output_tokens", r.limit)
		body.set("usage", nil)
		body.set("estimated_token_cost_usd", nil)
		body.set("elapsed_ms", nil)
		body.set("runner_tracking", "advisory-lock-v1")
		if r.alias != nil {
			body.set("alias_revision", int64(r.alias.revision))
			body.set("alias_digest", r.alias.digest)
			if r.alias.rollout {
				body.set("rollout_stage", r.alias.stage)
				body.set("rollout_lane", r.alias.lane)
			}
		}
		if r.application() {
			body.set("application_credential_id", r.p.credentialID)
		}
		body.set("id", r.id)
		if _, err := q.Exec(ctx, "INSERT INTO inference_requests(id,endpoint,status,body) VALUES ($1,$2,'pending',$3)", r.id, profile.cfg.Name, pyDumps(body)); err != nil {
			return err
		}
		if r.alias != nil && r.alias.rollout {
			if _, err := q.Exec(ctx, "INSERT INTO rollout_observations(request_id,stage_id,lane) VALUES($1,$2,$3)", r.id, r.alias.stage, r.alias.lane); err != nil {
				return err
			}
		}
		if check != nil {
			// Verification and accounting can outlast a caller's deadline.
			return check()
		}
		return nil
	})
}

// --- Settlement -----------------------------------------------------------------

type fields []struct {
	key   string
	value any
}

func (f *fields) set(key string, value any) {
	for i := range *f {
		if (*f)[i].key == key {
			(*f)[i].value = value
			return
		}
	}
	*f = append(*f, struct {
		key   string
		value any
	}{key, value})
}

// settle ends a pending request exactly once. The row must still be pending:
// a request that was already finalized, or acknowledged by an operator in the
// meantime, is never changed again.
func (r *admitted) settle(ctx context.Context, q database.Queries, cost string, detail fields) error {
	var stored string
	err := q.QueryRow(ctx, "SELECT body FROM inference_requests WHERE id=$1 AND status='pending' FOR UPDATE", r.id).Scan(&stored)
	if errors.Is(err, pgx.ErrNoRows) {
		return conflictText("Request is missing or already finalized")
	}
	if err != nil {
		return err
	}
	tree, err := looseJSON([]byte(stored))
	body, ok := tree.(*omap)
	if err != nil || !ok {
		return errIntegrity
	}
	status := ""
	for _, f := range detail {
		body.set(f.key, f.value)
		if f.key == "status" {
			status, _ = f.value.(string)
		}
	}
	// All terminal outcomes contribute to the release latency gate.
	if r.alias != nil && r.alias.rollout && !r.serviceStart.IsZero() {
		body.set("service_ms", elapsed(r.serviceStart))
	}
	body.set("finished_at", timestamp(time.Now()))
	if _, err := q.Exec(ctx, "UPDATE inference_requests SET status=$1, body=$2 WHERE id=$3", status, pyDumps(body), r.id); err != nil {
		return err
	}
	return budgetLedger.Estimate(ctx, q, r.id, cost)
}

// settleNow settles in its own write transaction, after the call returned.
func (r *admitted) settleNow(ctx context.Context, cost string, detail fields) error {
	return r.a.db.Write(ctx, r.ws.schema, func(q database.Queries) error {
		if err := budget.BeginWrite(ctx, q); err != nil {
			return err
		}
		return r.settle(ctx, q, cost, detail)
	})
}

func elapsed(started time.Time) pyFloat {
	return pyFloat(math.Round(float64(time.Since(started).Microseconds())) / 1000)
}

// usageRecord is the usage document a settled request keeps.
func usageRecord(done *completion) any {
	if !done.usageReported {
		return nil
	}
	usage := newOmap()
	usage.set("prompt_tokens", done.promptTokens)
	usage.set("completion_tokens", done.completionTokens)
	usage.set("total_tokens", done.promptTokens+done.completionTokens)
	if done.cachedPromptTokens != nil {
		d := newOmap()
		d.set("cached_tokens", *done.cachedPromptTokens)
		usage.set("prompt_tokens_details", d)
	}
	if done.reasoningTokens != nil {
		d := newOmap()
		d.set("reasoning_tokens", *done.reasoningTokens)
		usage.set("completion_tokens_details", d)
	}
	return usage
}

// finish settles a completed reply and returns its stored record.
func (r *admitted) finish(ctx context.Context, done *completion, started time.Time, extra fields) (object, error) {
	cost, basis := tokenCost(r.profile.cfg, done)
	detail := fields{}
	detail.set("status", "completed")
	detail.set("usage", usageRecord(done))
	if cost != nil {
		detail.set("estimated_token_cost_usd", pyFloat(cost.float()))
	} else {
		detail.set("estimated_token_cost_usd", nil)
	}
	detail.set("token_cost_basis", basis)
	detail.set("elapsed_ms", elapsed(started))
	detail.set("finish_reason", nilIfEmpty(done.finishReason))
	detail.set("provider_request_id", nilIfEmpty(done.requestID))
	detail.set("response_model", nilIfEmpty(done.responseModel))
	for _, f := range extra {
		detail.set(f.key, f.value)
	}
	costText := ""
	if cost != nil {
		costText = cost.String()
	}
	var record object
	err := r.a.db.Write(ctx, r.ws.schema, func(q database.Queries) error {
		if err := budget.BeginWrite(ctx, q); err != nil {
			return err
		}
		if err := r.settle(ctx, q, costText, detail); err != nil {
			return err
		}
		var err error
		if r.alias != nil && r.alias.lane == "shadow" {
			s := aliasStore{ctx: ctx, q: q, actor: actorOf(r.p)}
			record, err = s.verdict(r.alias.stage, "shadow", r.id, strings.TrimSpace(done.text) == strings.TrimSpace(r.alias.expected))
			return err
		}
		record, err = readRequest(ctx, q, r.id)
		return err
	})
	return record, err
}

func nilIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func hasField(f fields, key string) bool {
	for _, x := range f {
		if x.key == key {
			return true
		}
	}
	return false
}

// readRequest is InferenceService.request: the stored record and its hold.
func readRequest(ctx context.Context, q database.Queries, id string) (object, error) {
	var stored string
	if err := q.QueryRow(ctx, "SELECT body FROM inference_requests WHERE id=$1", id).Scan(&stored); err != nil {
		return nil, err
	}
	tree, err := looseJSON([]byte(stored))
	body, ok := tree.(*omap)
	if err != nil || !ok {
		return nil, errIntegrity
	}
	out, _ := canonical(body).(map[string]any)
	reservation, err := budget.ReservationOf(ctx, q, id)
	if err != nil {
		return nil, err
	}
	out["budget"] = reservation
	return out, nil
}

// --- Cost -----------------------------------------------------------------------

// pyDecimal is the Decimal arithmetic the estimate needs: an exact coefficient
// and exponent, rounded to Python's default 28 digits.
type pyDecimal struct {
	coef *big.Int
	exp  int
}

func pow10(n int) *big.Int { return new(big.Int).Exp(big.NewInt(10), big.NewInt(int64(n)), nil) }

func decimalOf(text string) pyDecimal {
	mant, exp := text, 0
	if i := strings.IndexAny(text, "eE"); i >= 0 {
		exp, _ = strconv.Atoi(text[i+1:])
		mant = text[:i]
	}
	if i := strings.IndexByte(mant, '.'); i >= 0 {
		exp -= len(mant) - i - 1
		mant = mant[:i] + mant[i+1:]
	}
	c, _ := new(big.Int).SetString(strings.TrimLeft(mant, "+"), 10)
	if c == nil {
		c = new(big.Int)
	}
	return pyDecimal{c, exp}
}

func (d pyDecimal) fix() pyDecimal {
	digits := len(new(big.Int).Abs(d.coef).String())
	if d.coef.Sign() == 0 || digits <= 28 {
		return d
	}
	drop := digits - 28
	q, r := new(big.Int).QuoRem(d.coef, pow10(drop), new(big.Int))
	twice := new(big.Int).Mul(new(big.Int).Abs(r), big.NewInt(2))
	half := pow10(drop)
	switch cmp := twice.Cmp(half); {
	case cmp > 0, cmp == 0 && q.Bit(0) == 1:
		q.Add(q, big.NewInt(int64(d.coef.Sign())))
	}
	return pyDecimal{q, d.exp + drop}.fix()
}

func (d pyDecimal) times(n int64) pyDecimal {
	return pyDecimal{new(big.Int).Mul(d.coef, big.NewInt(n)), d.exp}.fix()
}

func (d pyDecimal) plus(o pyDecimal) pyDecimal {
	exp := min(d.exp, o.exp)
	a := new(big.Int).Mul(d.coef, pow10(d.exp-exp))
	b := new(big.Int).Mul(o.coef, pow10(o.exp-exp))
	return pyDecimal{a.Add(a, b), exp}.fix()
}

// overMillion is Decimal / 1_000_000, exact for any coefficient this size.
func (d pyDecimal) overMillion() pyDecimal {
	if d.coef.Sign() == 0 {
		return d
	}
	c, exp := new(big.Int).Set(d.coef), d.exp-6
	for step := 0; step < 6; step++ {
		q, r := new(big.Int).QuoRem(c, big.NewInt(10), new(big.Int))
		if r.Sign() != 0 {
			break
		}
		c, exp = q, exp+1
	}
	return pyDecimal{c, exp}.fix()
}

// float is float(Decimal): the nearest double.
func (d pyDecimal) float() float64 {
	r := new(big.Rat).SetInt(d.coef)
	if d.exp >= 0 {
		r.Mul(r, new(big.Rat).SetInt(pow10(d.exp)))
	} else {
		r.Quo(r, new(big.Rat).SetInt(pow10(-d.exp)))
	}
	f, _ := r.Float64()
	return f
}

// String is str(Decimal).
func (d pyDecimal) String() string {
	sign := ""
	coef := new(big.Int).Set(d.coef)
	if coef.Sign() < 0 {
		sign, coef = "-", coef.Neg(coef)
	}
	digits := coef.String()
	adjusted := d.exp + len(digits) - 1
	if d.exp <= 0 && adjusted >= -6 {
		if d.exp == 0 {
			return sign + digits
		}
		point := len(digits) + d.exp
		if point <= 0 {
			return sign + "0." + strings.Repeat("0", -point) + digits
		}
		return sign + digits[:point] + "." + digits[point:]
	}
	text := digits[:1]
	if len(digits) > 1 {
		text += "." + digits[1:]
	}
	if adjusted != 0 {
		text += fmt.Sprintf("E%+d", adjusted)
	}
	return sign + text
}

// tokenCost is the estimated cost of a reply and how it was reached. It is
// nil when usage or rates are unknown, and then the hold is left as it is.
func tokenCost(c endpointConfig, done *completion) (*pyDecimal, string) {
	if !done.usageReported || c.Pricing == nil {
		return nil, "unknown_usage_or_rates"
	}
	p := c.Pricing
	hasCache := p.Cached != nil
	if hasCache && done.cachedPromptTokens == nil {
		return nil, "unknown_cached_usage"
	}
	discounted := int64(0)
	if hasCache {
		discounted = *done.cachedPromptTokens
	}
	cachedRate := decimalOf("0")
	if p.Cached != nil && rationalOf(*p.Cached).Sign() != 0 {
		cachedRate = decimalOf(string(*p.Cached))
	}
	sum := decimalOf(string(p.Input)).times(done.promptTokens - discounted).
		plus(cachedRate.times(discounted)).
		plus(decimalOf(string(p.Output)).times(done.completionTokens))
	cost := sum.overMillion()
	basis := "all_input_at_standard_rate"
	if hasCache {
		basis = "reported_cache_split"
	}
	return &cost, basis
}
