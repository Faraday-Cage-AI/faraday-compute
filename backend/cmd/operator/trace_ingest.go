package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"maps"
	"net/http"
	"strconv"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// Trace and outcome ingestion, ported from traces.py (TraceService.record) and
// trace_outcomes.py. Python holds one BEGIN IMMEDIATE transaction for the whole
// operation; the Go writer lock and a single transaction give the same ordering:
// recheck the credential, expire, look for a retry, then consume and insert.

const (
	maxTraceRecords = 10_000
	maxTraceBody    = 65_536
	maxOutcomeBody  = 16_384
	maxOutcomes     = 16
)

// ingestError carries the status, message and headers of a Python HTTPException
// or credential error out of a transaction.
type ingestError struct {
	status     int
	detail     string
	retryAfter int
}

func (e *ingestError) Error() string { return e.detail }

func credentialError(status int, detail string) *ingestError {
	return &ingestError{status: status, detail: detail}
}

var badTraceCredential = credentialError(401, "Trace credential is invalid, expired or revoked")

func writeAPIError(w http.ResponseWriter, e *ingestError) {
	if e.retryAfter > 0 {
		w.Header().Set("Retry-After", strconv.Itoa(e.retryAfter))
	}
	reject(w, e.status, e.detail)
}

// readLimited mirrors InferenceBodyLimit: a body over the limit is refused
// with 413 before any parsing.
func readLimited(w http.ResponseWriter, r *http.Request, limit int) ([]byte, bool) {
	body, err := io.ReadAll(io.LimitReader(r.Body, int64(limit)+1))
	if err != nil {
		reject(w, 400, "Could not read the request body")
		return nil, false
	}
	if len(body) > limit {
		reject(w, 413, "Shorten the request; maximum body size is "+strconv.Itoa(limit)+" bytes.")
		return nil, false
	}
	return body, true
}

func newUUID() string {
	var b [16]byte
	rand.Read(b[:])
	b[6], b[8] = b[6]&0x0f|0x40, b[8]&0x3f|0x80
	h := hex.EncodeToString(b[:])
	return h[:8] + "-" + h[8:12] + "-" + h[12:16] + "-" + h[16:20] + "-" + h[20:]
}

func ingestActor(p principal) string {
	if p.method == "trace_credential" {
		return "trace-credential:" + p.credentialID
	}
	if p.email != "" {
		return p.email
	}
	return "operator-token"
}

// claimTraceOwner is the per-request form of Python's startup check.
func claimTraceOwner(ctx context.Context, q database.Queries, tenant string) error {
	var mismatch bool
	if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM trace_owner WHERE tenant<>$1)", tenant).Scan(&mismatch); err != nil {
		return err
	}
	if mismatch {
		return traceConflict("Trace state belongs to another tenant; use a separate directory")
	}
	_, err := q.Exec(ctx, "INSERT INTO trace_owner(tenant) VALUES($1) ON CONFLICT DO NOTHING", tenant)
	return err
}

// freshCredential rechecks the policy under the writer lock, serialized with revocation.
func freshCredential(ctx context.Context, q database.Queries, ws workspace, p principal) (credential, error) {
	c, err := lookup(ctx, q, ws, false, p.credentialID, p.trace.key)
	if errors.Is(err, invalid) || errors.Is(err, pgx.ErrNoRows) {
		return c, badTraceCredential
	}
	return c, err
}

// authorizeWorkload applies TraceCredentials.authorize to a trace's normalized fields.
func authorizeWorkload(c credential, view map[string]any) error {
	permitted, _ := c.policy["capture"].(map[string]any)
	for _, field := range []string{"project", "workflow", "evidence_kind", "source_kind", "source_ref"} {
		if view[field] != permitted[field] {
			return credentialError(403, "Trace is outside this credential's workload")
		}
	}
	for _, field := range []string{"model", "release", "code_revision"} {
		if permitted[field] != nil && view[field] != permitted[field] {
			return credentialError(403, "Trace is outside this credential's provenance")
		}
	}
	if view["consent"] != nil && digest(view["consent"]) != digest(permitted["consent"]) {
		return credentialError(403, "Use the capture policy approved for this credential")
	}
	return nil
}

func policyLimit(c credential, key string) int64 {
	n, _ := c.policy[key].(json.Number)
	v, _ := n.Int64()
	return v
}

// consumeTrace records one use. It must run in the same transaction as the insert.
func (a *api) consumeTrace(ctx context.Context, q database.Queries, c credential) error {
	if int64(c.used) >= policyLimit(c, "max_records") {
		return credentialError(409, "Credential capture limit reached; ask the operator")
	}
	now := a.traceTime()
	window := now.Format("2006-01-02T15:04")
	count := 0
	if c.window == window {
		count = c.windowUsed
	}
	if int64(count) >= policyLimit(c, "records_per_minute") {
		return &ingestError{
			status: 429, detail: "Credential rate limit reached; retry next minute",
			retryAfter: 60 - now.Second(),
		}
	}
	_, err := q.Exec(ctx, `UPDATE trace_credentials SET used=used+1,last_used_at=$1,"window"=$2,window_used=$3 WHERE id=$4`, timestamp(now), window, count+1, c.id)
	return err
}

func captureView(c *capture) map[string]any {
	view := map[string]any{
		"project": c.project, "workflow": c.workflow, "evidence_kind": c.evidenceKind,
		"source_kind": c.sourceKind, "source_ref": c.source,
		"model": c.model, "release": c.release, "code_revision": c.codeRevision,
	}
	if c.consent != nil {
		view["consent"] = canonical(c.consent)
	}
	return view
}

func (a *api) captureTrace(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	raw, ok := readLimited(w, r, maxTraceBody)
	if !ok {
		return
	}
	value, err := parseStrict(raw)
	c, valid := (*capture)(nil), false
	if err == nil {
		c, valid = parseCapture(value)
	}
	if !valid {
		reject(w, 422, "Check trace fields, size and explicit capture consent")
		return
	}
	if c.consent != nil && c.policyTenant != ws.tenant {
		reject(w, 422, "Capture consent belongs to another tenant")
		return
	}
	if len(pyDumps(c.body)) > maxTraceBody {
		reject(w, 422, "Each captured trace must fit within 64 KiB")
		return
	}
	metadata := newOmap()
	for _, key := range c.body.keys {
		if key != "content" && key != "input_tokens" && key != "output_tokens" {
			metadata.set(key, c.body.vals[key])
		}
	}
	if _, n := redact(metadata); n > 0 {
		reject(w, 422, "Remove secrets from trace metadata and consent references")
		return
	}
	content, redactions := redact(c.body.vals["content"])
	redactions += c.clientRedactions
	c.body.set("content", content)
	bodyDigest := contentDigest(c.body)
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	captured := time.Now().UTC()
	retention := int64(7)
	if c.consent != nil {
		days, _ := c.consent.get("retention_days")
		retention = int64(days.(int))
	}
	expires := captured.Add(time.Duration(retention) * 24 * time.Hour)
	status := "metadata_only"
	if c.hasContent {
		status = "pending"
	}
	actor := ingestActor(p)
	id := newUUID()

	ctx := r.Context()
	var result object
	err = a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		if err := claimTraceOwner(ctx, q, ws.tenant); err != nil {
			return err
		}
		var cred credential
		if p.method == "trace_credential" {
			var err error
			if cred, err = freshCredential(ctx, q, ws, p); err != nil {
				return err
			}
			if err := authorizeWorkload(cred, captureView(c)); err != nil {
				return err
			}
		}
		if _, err := expireTraces(ctx, q, maxTraceRecords, "retention"); err != nil {
			return err
		}
		existing, err := traceRows(ctx, q, "SELECT id,digest FROM traces WHERE project=$1 AND trace_id=$2", c.project, c.traceID)
		if err != nil {
			return err
		}
		recordID := id
		if len(existing) > 0 {
			recordID = existing[0]["id"].(string)
			if p.method == "trace_credential" {
				var original string
				err := q.QueryRow(ctx, "SELECT actor FROM trace_events WHERE trace_id=$1 AND action='captured' ORDER BY seq LIMIT 1", recordID).Scan(&original)
				if errors.Is(err, pgx.ErrNoRows) || err == nil && original != actor {
					return credentialError(403, "Trace ID belongs to a different producer")
				}
				if err != nil {
					return err
				}
			}
			if existing[0]["digest"] != bodyDigest {
				return traceConflict("This trace ID already names different content")
			}
		} else {
			var total int
			if err := q.QueryRow(ctx, "SELECT count(*) FROM traces").Scan(&total); err != nil {
				return err
			}
			if total >= maxTraceRecords {
				return traceConflict("Trace capacity reached; operator maintenance is required before new captures")
			}
			if c.context != nil {
				var taken bool
				if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM trace_contexts WHERE project=$1 AND evidence_kind=$2 AND trace_id=$3 AND span_id=$4)",
					c.project, c.evidenceKind, c.context.trace, c.context.span).Scan(&taken); err != nil {
					return err
				}
				if taken {
					return traceConflict("This distributed step already names a different capture")
				}
			}
			if p.method == "trace_credential" {
				if err := a.consumeTrace(ctx, q, cred); err != nil {
					return err
				}
			}
			if _, err := q.Exec(ctx, `INSERT INTO traces(id,project,trace_id,digest,status,created_at,expires_at,body,review,redactions) VALUES($1,$2,$3,$4,$5,$6,$7,$8,NULL,$9)`,
				id, c.project, c.traceID, bodyDigest, status, timestamp(captured), timestamp(expires), pyDumps(c.body), redactions); err != nil {
				return err
			}
			detail := newOmap()
			detail.set("digest", bodyDigest)
			detail.set("redactions", redactions)
			if _, err := q.Exec(ctx, "INSERT INTO trace_events(trace_id,at,action,actor,detail) VALUES($1,$2,'captured',$3,$4)", id, timestamp(captured), actor, pyDumps(detail)); err != nil {
				return err
			}
			if c.context != nil {
				var parent any
				if c.context.parent != "" {
					parent = c.context.parent
				}
				if _, err := q.Exec(ctx, "INSERT INTO trace_contexts(record_id,project,evidence_kind,trace_id,span_id,parent_span_id) VALUES($1,$2,$3,$4,$5,$6)",
					id, c.project, c.evidenceKind, c.context.trace, c.context.span, parent); err != nil {
					return err
				}
			}
		}
		rows, err := traceRows(ctx, q, "SELECT "+traceFields+" FROM traces WHERE id=$1", recordID)
		if err != nil {
			return err
		}
		if len(rows) == 0 {
			return errors.New("captured trace is missing")
		}
		if err := verifyTrace(rows[0], true); err != nil {
			return err
		}
		if err := attachComparisons(ctx, q, rows); err != nil {
			return err
		}
		result = rows[0]
		return nil
	})
	var conflict traceConflict
	var failure *ingestError
	switch {
	case errors.As(err, &failure):
		writeAPIError(w, failure)
	case errors.As(err, &conflict):
		reject(w, 409, conflict.Error())
	case err != nil:
		reject(w, 503, unavailable.detail)
	case p.method == "trace_credential":
		// An ingestion credential never receives a stored prompt, review or other content.
		respond(w, 201, object{"id": result["id"], "trace_id": result["trace_id"], "status": result["status"], "digest": result["digest"]})
	default:
		respond(w, 201, result)
	}
}

func (a *api) recordOutcome(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	raw, ok := readLimited(w, r, maxOutcomeBody)
	if !ok {
		return
	}
	value, err := parseStrict(raw)
	o, valid := (*outcomeInput)(nil), false
	if err == nil {
		o, valid = parseOutcome(value, time.Now())
	}
	if !valid {
		reject(w, 422, "Check outcome fields, IDs and observation time")
		return
	}
	unavailableOutcome := func() {
		w.Header().Set("Retry-After", "60")
		reject(w, 503, "Outcome storage is unavailable; retry with the same outcome ID")
	}
	if len(pyDumps(o.body)) > maxOutcomeBody {
		reject(w, 422, "Each outcome must fit within 16 KiB")
		return
	}
	metadata := newOmap()
	for _, key := range o.body.keys {
		if key != "note" {
			metadata.set(key, o.body.vals[key])
		}
	}
	if _, n := redact(metadata); n > 0 {
		reject(w, 422, "Remove secrets from outcome references and metadata")
		return
	}
	note, redactions := redact(o.note)
	redactions += o.clientRedactions
	o.body.set("note", note)
	if a.db == nil {
		unavailableOutcome()
		return
	}
	actor := ingestActor(p)
	var receipt object
	ctx := r.Context()
	err = a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		if err := claimTraceOwner(ctx, q, ws.tenant); err != nil {
			return err
		}
		if _, err := expireTraces(ctx, q, maxTraceRecords, "retention"); err != nil {
			return err
		}
		parents, err := traceRows(ctx, q, "SELECT "+traceFields+" FROM traces WHERE project=$1 AND trace_id=$2", o.project, o.traceID)
		if err != nil {
			return err
		}
		if len(parents) == 0 {
			return pgx.ErrNoRows
		}
		parent := parents[0]
		if err := verifyTrace(parent, true); err != nil {
			return err
		}
		if removed(parent) {
			return traceConflict("This trace no longer accepts outcomes")
		}
		stored, _ := parent["body"].(object)
		var cred credential
		if p.method == "trace_credential" {
			if cred, err = freshCredential(ctx, q, ws, p); err != nil {
				return err
			}
			if err := authorizeWorkload(cred, stored); err != nil {
				return err
			}
		}
		consent, _ := stored["consent"].(object)
		fields, _ := consent["fields"].([]any)
		if !containsField(fields, "outcomes") {
			return credentialError(403, "Later outcomes were not permitted for this trace")
		}
		items, err := outcomeItems(ctx, q, parent)
		if err != nil {
			return err
		}
		saved, err := traceRows(ctx, q, "SELECT id,trace_record_id,trace_digest,digest,created_at,actor,body,redactions,supersedes FROM trace_outcomes WHERE id=$1", o.id)
		if err != nil {
			return err
		}
		if len(saved) > 0 {
			item, err := verifyOutcome(saved[0])
			if err != nil {
				return err
			}
			if item["trace_record_id"] != parent["id"] || digest(item["body"]) != contentDigest(o.body) {
				return traceConflict("This outcome ID already names different evidence")
			}
			receipt = outcomeReceipt(item)
			return nil
		}
		if len(items) >= maxOutcomes {
			return traceConflict("This trace reached its 16-outcome history limit")
		}
		var supersedes any
		if o.hasSupersedes {
			supersedes = o.supersedes
			var previous object
			for _, item := range items {
				if item["id"] == o.supersedes {
					previous = item
				}
			}
			if previous == nil || previous["body"].(object)["signal"] != o.signal {
				return traceConflict("Replace an outcome for this trace and the same signal")
			}
			for _, item := range items {
				if item["supersedes"] == o.supersedes {
					return traceConflict("That outcome was already replaced; refresh the history")
				}
			}
		}
		created := timestamp(time.Now())
		envelope := map[string]any{
			"id": o.id, "trace_record_id": parent["id"], "trace_digest": parent["digest"],
			"created_at": created, "actor": actor, "body": canonical(o.body),
			"redactions": redactions, "supersedes": supersedes,
		}
		sum := digest(envelope)
		if p.method == "trace_credential" {
			if err := a.consumeTrace(ctx, q, cred); err != nil {
				return err
			}
		}
		if _, err := q.Exec(ctx, `INSERT INTO trace_outcomes(id,trace_record_id,trace_digest,digest,created_at,actor,body,redactions,supersedes) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)`,
			o.id, parent["id"], parent["digest"], sum, created, actor, pyDumps(o.body), redactions, supersedes); err != nil {
			return err
		}
		detail := newOmap()
		detail.set("outcome_id", o.id)
		detail.set("outcome_digest", sum)
		if _, err := q.Exec(ctx, "INSERT INTO trace_events(trace_id,at,action,actor,detail) VALUES($1,$2,'outcome_recorded',$3,$4)", parent["id"], timestamp(time.Now()), actor, pyDumps(detail)); err != nil {
			return err
		}
		receipt = outcomeReceipt(object{"id": o.id, "trace_record_id": parent["id"], "trace_digest": parent["digest"], "digest": sum, "created_at": created})
		return nil
	})
	var conflict traceConflict
	var failure *ingestError
	switch {
	case errors.Is(err, pgx.ErrNoRows):
		reject(w, 404, "Resource not found")
	case errors.As(err, &failure):
		writeAPIError(w, failure)
	case errors.As(err, &conflict):
		reject(w, 409, conflict.Error())
	case err != nil:
		unavailableOutcome()
	default:
		respond(w, 201, receipt)
	}
}

func containsField(fields []any, name string) bool {
	for _, f := range fields {
		if f == name {
			return true
		}
	}
	return false
}

func outcomeReceipt(item object) object {
	receipt := object{}
	for _, key := range []string{"id", "trace_record_id", "trace_digest", "digest", "created_at"} {
		receipt[key] = item[key]
	}
	return receipt
}

// verifyOutcome decodes a stored outcome and checks its digest, like TraceOutcomes._record.
func verifyOutcome(item object) (object, error) {
	body := decodeObject(str(item["body"]))
	item["body"] = body
	envelope := maps.Clone(item)
	delete(envelope, "digest")
	if body == nil || digest(envelope) != item["digest"] {
		return nil, traceConflict("Outcome integrity check failed")
	}
	return item, nil
}

// outcomeItems reads and verifies a trace's outcome history, oldest first.
func outcomeItems(ctx context.Context, q database.Queries, parent object) ([]object, error) {
	items, err := traceRows(ctx, q, `SELECT id,trace_record_id,trace_digest,digest,created_at,actor,body,redactions,supersedes FROM trace_outcomes WHERE trace_record_id=$1 ORDER BY rowid`, parent["id"])
	if err != nil {
		return nil, err
	}
	for _, item := range items {
		if _, err := verifyOutcome(item); err != nil {
			return nil, err
		}
		if item["trace_digest"] != parent["digest"] {
			return nil, traceConflict("Outcome refers to a different trace digest")
		}
	}
	return items, nil
}
