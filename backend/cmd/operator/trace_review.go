package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"time"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

var (
	traceAction    = regexp.MustCompile(`^/v1/traces/([^/]+)/(review|revoke|impact)$`)
	traceExportURL = regexp.MustCompile(`^/v1/traces/exports/([^/]+)$`)
)

// traces serves the trace review surface. Routes follow the order of the
// Python router, so fixed names win over a trace identifier.
func (a *api) traces(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path, method := r.URL.Path, r.Method
	switch {
	case method == "GET" && path == "/v1/traces/retention":
		a.retentionStatus(w, r, ws)
	case method == "POST" && path == "/v1/traces/retention/check":
		a.retentionCheck(w, r, ws, p)
	case method == "POST" && path == "/v1/traces/exports":
		a.exportTraces(w, r, ws, p)
	case method == "GET" && traceExportURL.MatchString(path):
		a.downloadExport(w, r, ws, p, traceExportURL.FindStringSubmatch(path)[1])
	case traceAction.MatchString(path):
		m := traceAction.FindStringSubmatch(path)
		switch {
		case method == "GET" && m[2] == "impact":
			a.traceImpact(w, r, ws, m[1])
		case method == "POST" && m[2] == "review":
			a.reviewTrace(w, r, ws, p, m[1])
		case method == "POST" && m[2] == "revoke":
			a.revokeTrace(w, r, ws, p, m[1])
		default:
			return false
		}
	case method == "GET" && traceRoute.MatchString(path):
		a.readTraces(w, r, ws)
	default:
		return false
	}
	return true
}

func actorOf(p principal) string {
	if p.email != "" {
		return p.email
	}
	return "operator-token"
}

// traceResult maps what trace handlers return to the Python operator's
// responses: conflicts, validation errors, a missing trace, or unavailable
// storage.
func traceResult(w http.ResponseWriter, status int, out any, err error) {
	var conflict traceConflict
	if errors.As(err, &conflict) {
		reject(w, 409, conflict.Error())
		return
	}
	result(w, status, out, err)
}

// checkTraceState fails closed when the schema belongs to another tenant.
func checkTraceState(ctx context.Context, q database.Queries, tenant string) error {
	var mismatch bool
	if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM trace_owner WHERE tenant<>$1)", tenant).Scan(&mismatch); err != nil {
		return err
	}
	if mismatch {
		return traceConflict("Trace state belongs to another tenant; use a separate directory")
	}
	return nil
}

// loadTrace expires old content, then reads and verifies one trace.
func loadTrace(ctx context.Context, q database.Queries, tenant, id string) (object, error) {
	if err := checkTraceState(ctx, q, tenant); err != nil {
		return nil, err
	}
	if _, err := expireTraces(ctx, q, maxTraceRecords, "retention"); err != nil {
		return nil, err
	}
	return readTrace(ctx, q, id)
}

func readTrace(ctx context.Context, q database.Queries, id string) (object, error) {
	rows, err := traceRows(ctx, q, "SELECT "+traceFields+" FROM traces WHERE id=$1", id)
	if err != nil {
		return nil, err
	}
	if len(rows) == 0 {
		return nil, pgx.ErrNoRows
	}
	row := rows[0]
	if err := verifyTrace(row, true); err != nil {
		return nil, err
	}
	if err := attachComparisons(ctx, q, rows); err != nil {
		return nil, err
	}
	return row, nil
}

func pathTraceID(w http.ResponseWriter, raw string) (string, bool) {
	id := traceUUID(raw)
	if id == "" {
		traceValidation(w, "identifier", "invalid", "Check this value and its related fields.")
		return "", false
	}
	return id, true
}

type traceReview struct {
	digest, decision, metric, reviewRef string
	outcomes, expected, group           *string
}

func parseReview(body object) (traceReview, validationErrors) {
	var errs validationErrors
	var review traceReview
	review.digest, _ = text(&errs, body, "digest", true, 0, 1<<30, digestPattern)
	if !nullable(body, "outcomes_digest") {
		if s, ok := text(&errs, body, "outcomes_digest", false, 0, 1<<30, digestPattern); ok {
			review.outcomes = &s
		}
	}
	review.decision, _ = literal(&errs, body, "decision", true, "approve", "reject")
	if !nullable(body, "expected") {
		if s, ok := text(&errs, body, "expected", false, 1, 16000, nil); ok {
			review.expected = &s
		}
	}
	if !nullable(body, "group") {
		if s, ok := text(&errs, body, "group", false, 1, 200, nil); ok {
			review.group = &s
		}
	}
	review.metric = "exact_match"
	if _, present := body["metric"]; present {
		review.metric, _ = literal(&errs, body, "metric", false, "exact_match", "json_match")
	}
	review.reviewRef, _ = text(&errs, body, "review_ref", true, 1, 1000, nil)
	extras(&errs, body, "digest", "outcomes_digest", "decision", "expected", "group", "metric", "review_ref")
	if len(errs) > 0 {
		return review, errs
	}
	approve := review.decision == "approve"
	if approve && (review.expected == nil || review.group == nil) ||
		!approve && (review.expected != nil || review.group != nil) {
		errs.add("value_error")
	}
	return review, errs
}

func (r traceReview) record() object {
	value := func(s *string) any {
		if s == nil {
			return nil
		}
		return *s
	}
	return object{
		"digest": r.digest, "outcomes_digest": value(r.outcomes), "decision": r.decision,
		"expected": value(r.expected), "group": value(r.group), "metric": r.metric, "review_ref": r.reviewRef,
	}
}

func (a *api) reviewTrace(w http.ResponseWriter, r *http.Request, ws workspace, p principal, raw string) {
	id, ok := pathTraceID(w, raw)
	if !ok {
		return
	}
	body, errs, ok := decodeJSONObject(w, r)
	if !ok {
		return
	}
	var review traceReview
	if errs == nil {
		review, errs = parseReview(body)
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	actor := actorOf(p)
	var out object
	err := a.db.Write(r.Context(), ws.schema, func(q database.Queries) error {
		var err error
		out, err = reviewInTransaction(r.Context(), q, ws, id, review, actor)
		return err
	})
	traceResult(w, 200, out, err)
}

func reviewInTransaction(ctx context.Context, q database.Queries, ws workspace, id string, review traceReview, actor string) (object, error) {
	row, err := loadTrace(ctx, q, ws.tenant, id)
	if err != nil {
		return nil, err
	}
	if row["digest"] != review.digest || row["status"] != "pending" {
		return nil, traceConflict("Refresh this trace; only the current pending original can be reviewed")
	}
	record := review.record()
	if redactions(record) > 0 {
		return nil, apiError{422, "Remove secrets from the reviewed answer and references"}
	}
	snapshot, err := outcomeSnapshot(ctx, q, row)
	if err != nil {
		return nil, err
	}
	if (len(snapshot.items) > 0 || review.outcomes != nil) && (review.outcomes == nil || *review.outcomes != snapshot.digest) {
		return nil, traceConflict("New outcomes are available; refresh and check them before review")
	}
	reviewed := record
	reviewed["actor"], reviewed["at"] = actor, timestamp(time.Now())
	if len(snapshot.items) > 0 {
		reviewed["outcome_references"] = snapshot.references
	}
	reviewed["review_digest"] = digest(reviewed)
	status := "rejected"
	if review.decision == "approve" {
		status = "approved"
		if row["comparison"] != nil {
			return nil, traceConflict(comparisonBoundary)
		}
		body := obj(row["body"])
		if body["outcome"] != "completed" || fmt.Sprint(row["redactions"]) != "0" {
			return nil, traceConflict("Use a complete, sanitized capture before approving a training example")
		}
		content := obj(body["content"])
		if str(content["input"]) == "" {
			return nil, traceConflict("This trace has no consented input to review")
		}
		if _, err := workflowTask(row, reviewed); err != nil {
			return nil, err
		}
	}
	raw, err := json.Marshal(reviewed)
	if err != nil {
		return nil, err
	}
	if err := changeTraceStatus(ctx, q, id, status, nil, string(raw)); err != nil {
		return nil, err
	}
	if err := traceEvent(ctx, q, id, review.decision, actor, object{"digest": row["digest"]}); err != nil {
		return nil, err
	}
	return traceDetail(ctx, q, id)
}

const comparisonBoundary = "Comparison captures are evaluation evidence, not new training examples. Use separately reviewed production or training examples."

// workflowTask builds and validates the training task a reviewed trace
// becomes, as environment_data.validate_task does.
func workflowTask(record, review object) (object, error) {
	body := obj(record["body"])
	content := obj(body["content"])
	calls, _ := content["calls"].([]any)
	if calls == nil {
		calls = []any{}
	}
	task := object{
		"id": record["id"], "group": review["group"], "input": content["input"],
		"expected": review["expected"], "metric": review["metric"], "calls": calls,
		"review_ref": review["review_ref"], "approved": true,
	}
	encoded, err := canonicalJSON(task)
	if err != nil {
		return nil, err
	}
	if len(encoded) > 65536 {
		return nil, apiError{422, "Each task must fit within 64 KiB"}
	}
	if task["metric"] == "json_match" {
		parsed, ok := strictJSON(str(task["expected"]))
		if !ok {
			return nil, apiError{422, "Expected answer must be strict JSON for json_match"}
		}
		canonical, err := canonicalJSON(parsed)
		if err != nil {
			return nil, err
		}
		task["expected"] = canonical
	}
	for _, item := range calls {
		call := obj(item)
		result, err := canonicalJSON(call["result"])
		if err != nil {
			return nil, err
		}
		if len(result) > 16000 {
			return nil, apiError{422, "Each recorded tool response must fit within 16 KiB"}
		}
		for key := range obj(call["arguments"]) {
			if key == "" || utf8.RuneCountInString(key) > 100 {
				return nil, apiError{422, "Tool argument names must be nonempty and bounded"}
			}
		}
	}
	return task, nil
}

func (a *api) revokeTrace(w http.ResponseWriter, r *http.Request, ws workspace, p principal, raw string) {
	id, ok := pathTraceID(w, raw)
	if !ok {
		return
	}
	body, errs, ok := decodeJSONObject(w, r)
	if !ok {
		return
	}
	var digestValue, reason string
	if errs == nil {
		digestValue, _ = text(&errs, body, "digest", true, 0, 1<<30, digestPattern)
		reason, _ = literal(&errs, body, "reason", true, "consent_withdrawn", "not_useful", "incorrect_capture")
		extras(&errs, body, "digest", "reason")
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	actor := actorOf(p)
	var out object
	err := a.db.Write(r.Context(), ws.schema, func(q database.Queries) error {
		ctx := r.Context()
		if err := checkTraceState(ctx, q, ws.tenant); err != nil {
			return err
		}
		if _, err := expireTraces(ctx, q, maxTraceRecords, "retention"); err != nil {
			return err
		}
		rows, err := traceRows(ctx, q, "SELECT id,digest,status,body FROM traces WHERE id=$1", id)
		if err != nil {
			return err
		}
		if len(rows) == 0 {
			return pgx.ErrNoRows
		}
		row := rows[0]
		if row["digest"] != digestValue {
			return traceConflict("Refresh this trace before withdrawing it")
		}
		if !removed(row) {
			if err := removeTraceContent(ctx, q, id, str(row["body"]), "revoked"); err != nil {
				return err
			}
			if err := traceEvent(ctx, q, id, "revoked", actor, object{"reason": reason}); err != nil {
				return err
			}
		}
		out, err = traceDetail(ctx, q, id)
		return err
	})
	traceResult(w, 200, out, err)
}
