package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

var tokenPattern = regexp.MustCompile(`^fc([it])_([0-9a-f]{32})\.[A-Za-z0-9_-]{43}$`)
var revokeRoute = regexp.MustCompile(`^/v1/(trace-credentials|inference/credentials)/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/revoke$`)
var invalid = errors.New("invalid credential")

// encoding/json escapes line separators even with HTML escaping disabled.
// Match escaped backslashes first so literal escape sequences stay literal.
var digestEscapes = strings.NewReplacer(`\\`, `\\`, `\u2028`, "\u2028", `\u2029`, "\u2029")

// Match portable_runtime.content_digest, preserving JSON numbers and UTF-8.
func digest(value any) string {
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if enc.Encode(value) != nil {
		return ""
	}
	return hash(digestEscapes.Replace(strings.TrimSuffix(b.String(), "\n")))
}

type credential struct {
	id, expires, key string
	policy           map[string]any
	used, windowUsed int
	window           string
}

var wrongTraceOwner = apiError{409, "Trace credentials belong to another tenant"}

// Trace policies omit the tenant from their digest. Check the schema owner
// in the same transaction as the credential operation.
func checkTraceOwner(ctx context.Context, q database.Queries, tenant string) error {
	var mismatch bool
	if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM trace_credential_owner WHERE tenant<>$1)", tenant).Scan(&mismatch); err != nil {
		return err
	}
	if mismatch {
		return wrongTraceOwner
	}
	return nil
}

func lookup(ctx context.Context, q database.Queries, ws workspace, inference bool, id, binding string) (credential, error) {
	var c credential
	if !inference {
		if err := checkTraceOwner(ctx, q, ws.tenant); err != nil {
			return c, err
		}
	}
	var raw, stored, created, actor, key string
	field := "spec"
	query := `SELECT id,spec,digest,token_hash,created_at,expires_at,created_by,used,coalesce("window",''),window_used FROM trace_credentials WHERE revoked_at IS NULL AND id=$1`
	if inference {
		field = "body"
		query = `SELECT id,body,digest,token_hash,created_at,expires_at,created_by,0,'',0 FROM inference_credentials WHERE revoked_at IS NULL AND id=$1`
	}
	err := q.QueryRow(ctx, query, id).Scan(&c.id, &raw, &stored, &key, &created, &c.expires, &actor, &c.used, &c.window, &c.windowUsed)
	if err != nil {
		return c, err
	}
	c.key = key
	expiry, err := time.Parse(time.RFC3339Nano, c.expires)
	if err != nil || !expiry.After(time.Now()) || !equal(key, binding) {
		return c, invalid
	}
	dec := json.NewDecoder(strings.NewReader(raw))
	dec.UseNumber()
	if !json.Valid([]byte(raw)) || dec.Decode(&c.policy) != nil || c.policy == nil {
		return c, invalid
	}
	envelope := map[string]any{
		"id": id, field: c.policy,
		"token_hash": key,
		"created_at": created,
		"expires_at": c.expires,
		"created_by": actor,
	}
	if inference {
		envelope["tenant"] = ws.tenant
	}
	if digest(envelope) != stored {
		return c, invalid
	}
	if inference {
		if c.policy["spec"] == nil || c.policy["contracts"] == nil {
			return c, invalid
		}
	} else if c.policy["capture"] == nil {
		return c, invalid
	}
	return c, nil
}

func (a *api) scoped(r *http.Request, ws workspace, token string) (principal, *denial) {
	inference := strings.HasPrefix(token, "fci_")
	name := "Trace"
	if inference {
		name = "Inference"
	}
	bad := &denial{401, name + " credential is invalid, expired or revoked"}
	m := tokenPattern.FindStringSubmatch(token)
	if m == nil || a.db == nil {
		return principal{}, bad
	}
	s := m[2]
	id := s[:8] + "-" + s[8:12] + "-" + s[12:16] + "-" + s[16:20] + "-" + s[20:]
	var c credential
	err := a.db.Read(r.Context(), ws.schema, func(q database.Queries) error {
		var err error
		c, err = lookup(r.Context(), q, ws, inference, id, hash(token))
		return err
	})
	if errors.Is(err, wrongTraceOwner) || errors.Is(err, invalid) || errors.Is(err, pgx.ErrNoRows) {
		return principal{}, bad
	}
	if err != nil {
		return principal{}, unavailable
	}
	path := r.URL.Path
	if inference {
		if !inferenceAllowed(r.Method, path) {
			return principal{}, inferenceDenied
		}
		return principal{method: "inference_credential", credentialID: id, binding: hash(token)}, nil
	}
	capture, _ := c.policy["capture"].(map[string]any)
	consent, _ := capture["consent"].(map[string]any)
	fields, _ := consent["fields"].([]any)
	outcome := path == "/v1/trace-outcomes" && slices.Contains(fields, any("outcomes"))
	if r.Method == "GET" && path == "/v1/trace-credentials/self" || r.Method == "POST" && (path == "/v1/traces" || outcome) {
		return principal{method: "trace_credential", credentialID: id, trace: &c}, nil
	}
	return principal{}, &denial{403, "This credential only submits telemetry or checks its own access"}
}

func (a *api) traceTime() time.Time {
	if a.traceClock != nil {
		return a.traceClock().UTC()
	}
	return time.Now().UTC()
}

func (a *api) traceStatus(w http.ResponseWriter, p principal) {
	c := p.trace
	if c == nil {
		reject(w, 403, "Use the service's scoped application credential")
		return
	}
	now := a.traceTime()
	limit, _ := c.policy["records_per_minute"].(json.Number)
	total, _ := c.policy["max_records"].(json.Number)
	rate, e1 := limit.Int64()
	records, e2 := total.Int64()
	if e1 != nil || e2 != nil {
		reject(w, 403, "Credential policy integrity check failed")
		return
	}
	remaining := rate
	if c.window == now.Format("2006-01-02T15:04") {
		remaining = max(0, rate-int64(c.windowUsed))
	}
	retry := 0
	if remaining == 0 {
		retry = 60 - now.Second()
	}
	respond(w, 200, map[string]any{
		"kind":                "faraday_trace_access",
		"version":             1,
		"credential_id":       c.id,
		"policy_sha256":       digest(c.policy["capture"]),
		"checked_at":          strings.Replace(timestamp(now), "+00:00", "Z", 1),
		"expires_at":          strings.Replace(c.expires, "+00:00", "Z", 1),
		"records_remaining":   max(0, records-int64(c.used)),
		"records_per_minute":  rate,
		"minute_remaining":    remaining,
		"retry_after_seconds": retry,
	})
}

func timestamp(t time.Time) string { return t.UTC().Format("2006-01-02T15:04:05.000000+00:00") }

func (a *api) revoke(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	m := revokeRoute.FindStringSubmatch(r.URL.Path)
	prefix := "trace"
	if m[1] == "inference/credentials" {
		prefix = "inference"
	}
	id := strings.ToLower(m[2])
	actor := p.email
	if actor == "" {
		actor = "operator-token"
	}
	ctx := r.Context()
	err := a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		if err := a.requireAdmin(ctx, q, ws, p); err != nil {
			return err
		}
		if prefix == "trace" {
			if err := checkTraceOwner(ctx, q, ws.tenant); err != nil {
				return err
			}
		}
		var revoked bool
		if err := q.QueryRow(ctx, "SELECT revoked_at IS NOT NULL FROM "+prefix+"_credentials WHERE id=$1 FOR UPDATE", id).Scan(&revoked); err != nil || revoked {
			return err
		}
		if _, err := q.Exec(ctx, "UPDATE "+prefix+"_credentials SET revoked_at=$1,revoked_by=$2 WHERE id=$3", timestamp(time.Now()), actor, id); err != nil {
			return err
		}
		_, err := q.Exec(ctx, "INSERT INTO "+prefix+"_credential_events(credential_id,at,action,actor) VALUES($1,$2,'revoked',$3)", id, timestamp(time.Now()), actor)
		return err
	})
	result(w, 200, map[string]string{"id": id, "status": "revoked"}, err)
}

// Recheck the policy and aggregate receipts in one repeatable-read snapshot.
func (a *api) inferenceStatus(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if p.method != "inference_credential" {
		reject(w, 403, "Use the application's scoped inference credential")
		return
	}
	ctx := r.Context()
	var used, pending, missing, held, charged, budget, limit int64
	var c credential
	var spec map[string]any
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var err error
		c, err = lookup(ctx, q, ws, true, p.credentialID, p.binding)
		if err != nil {
			return err
		}
		spec, _ = c.policy["spec"].(map[string]any)
		requests, _ := spec["max_requests"].(json.Number)
		limit, err = requests.Int64()
		if err != nil {
			return invalid
		}
		return q.QueryRow(ctx, `SELECT count(*),count(*) FILTER (WHERE r.status='pending'),
 count(*) FILTER (WHERE r.status IS NULL OR b.held_micro IS NULL),
 coalesce(sum(b.held_micro),0)::bigint,coalesce(sum(b.charge_micro),0)::bigint,
 trunc($2::text::numeric*1000000)::bigint
 FROM inference_credential_requests c
 LEFT JOIN inference_requests r ON r.id=c.request_id
 LEFT JOIN inference_budget_reservations b ON b.request_id=c.request_id
 WHERE c.credential_id=$1`, c.id, spec["max_usd"]).Scan(&used, &pending, &missing, &held, &charged, &budget)
	})
	if errors.Is(err, invalid) || errors.Is(err, pgx.ErrNoRows) {
		reject(w, 401, "Inference credential is invalid, expired or revoked")
		return
	}
	if err != nil {
		reject(w, 503, unavailable.detail)
		return
	}
	if missing > 0 {
		reject(w, 403, "Application accounting is incomplete; ask the operator")
		return
	}
	dollars := func(n int64) string { return fmt.Sprintf("%d.%06d", n/1000000, n%1000000) }
	available := budget - held - charged
	status := "active"
	if used >= limit || available <= 0 {
		status = "exhausted"
	}
	result := map[string]any{
		"kind":                 "faraday_inference_access",
		"version":              1,
		"checked_at":           timestamp(time.Now()),
		"id":                   c.id,
		"expires_at":           c.expires,
		"status":               status,
		"contracts":            c.policy["contracts"],
		"used":                 used,
		"pending":              pending,
		"requests_remaining":   max(0, limit-used),
		"held_usd":             dollars(held),
		"recorded_charges_usd": dollars(charged),
		"available_usd":        dollars(max(0, available)),
		"over_limit_usd":       dollars(max(0, -available)),
	}
	for _, key := range []string{"name", "project", "models", "max_requests", "requests_per_minute", "max_concurrency", "max_input_chars", "max_output_tokens", "max_usd"} {
		result[key] = spec[key]
	}
	respond(w, 200, result)
}
