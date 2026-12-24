package main

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"
)

var traceRoute = regexp.MustCompile(`^/v1/traces(/[^/]+)?$`)

type traceConflict string

func (c traceConflict) Error() string { return string(c) }

const corruptTrace = traceConflict("Trace integrity check failed")

func traceUUID(raw string) string {
	var id pgtype.UUID
	raw = strings.TrimPrefix(raw, "urn:uuid:")
	if strings.HasPrefix(raw, "{") && strings.HasSuffix(raw, "}") {
		raw = raw[1 : len(raw)-1]
	}
	if len(raw) == 36 && (raw[8] != '-' || raw[13] != '-' || raw[18] != '-' || raw[23] != '-') {
		return ""
	}
	if id.Scan(raw) != nil {
		return ""
	}
	return id.String()
}

func traceValidation(w http.ResponseWriter, field, kind, msg string) {
	respond(w, 422, object{"detail": []object{{"loc": []string{field}, "type": kind, "msg": msg}}})
}

// URL.Query silently drops values containing raw semicolons or malformed
// escapes. Keep the last after parameter, as FastAPI does, even if invalid.
func traceCursor(query string) (string, bool) {
	var value string
	var found bool
	for field := range strings.SplitSeq(query, "&") {
		key, raw, _ := strings.Cut(field, "=")
		if name, err := url.QueryUnescape(key); err == nil && name == "after" {
			found = true
			value, _ = url.QueryUnescape(raw) // Invalid escapes yield an empty, invalid cursor.
		}
	}
	return value, found
}

func (a *api) readTraces(w http.ResponseWriter, r *http.Request, ws workspace) {
	ctx := r.Context()
	var id string
	var after int64
	if raw, detail := strings.CutPrefix(r.URL.Path, "/v1/traces/"); detail {
		id = traceUUID(raw)
		if id == "" {
			traceValidation(w, "identifier", "invalid", "Check this value and its related fields.")
			return
		}
	} else if cursor, ok := traceCursor(r.URL.RawQuery); ok {
		raw := strings.TrimSpace(cursor)
		if whole, frac, ok := strings.Cut(raw, "."); ok && frac != "" && strings.Trim(frac, "0") == "" {
			raw = whole
		}
		n, err := strconv.ParseInt(raw, 10, 64)
		switch {
		case err != nil && !errors.Is(err, strconv.ErrRange):
			traceValidation(w, "after", "int_parsing", "Enter a whole number.")
			return
		case n < 0:
			traceValidation(w, "after", "greater_than_equal", "Increase this value to the allowed range.")
			return
		case err != nil:
			traceValidation(w, "after", "less_than_equal", "Reduce this value to the allowed range.")
			return
		}
		after = n
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	var result object
	// Python expires consent under the workspace writer lock on both reads.
	err := a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		var mismatch bool
		if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM trace_owner WHERE tenant<>$1)", ws.tenant).Scan(&mismatch); err != nil {
			return err
		}
		if mismatch {
			return traceConflict("Trace state belongs to another tenant; use a separate directory")
		}
		if _, err := expireTraces(ctx, q, maxTraceRecords, "retention"); err != nil {
			return err
		}
		var err error
		if id == "" {
			result, err = listTraces(ctx, q, after)
		} else {
			result, err = traceDetail(ctx, q, id)
		}
		return err
	})
	var conflict traceConflict
	switch {
	case errors.Is(err, pgx.ErrNoRows):
		reject(w, 404, "Resource not found")
	case errors.As(err, &conflict):
		reject(w, 409, conflict.Error())
	case err != nil:
		reject(w, 503, unavailable.detail)
	default:
		respond(w, 200, result)
	}
}

func traceRows(ctx context.Context, q database.Queries, sql string, args ...any) ([]object, error) {
	rows, err := q.Query(ctx, sql, args...)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowToMap)
}

// changeTraceStatus is the one place a trace moves to a new status. It removes
// dependent reply reviews in the same statement, as the Python service does.
func changeTraceStatus(ctx context.Context, q database.Queries, id, status string, body, review any) error {
	_, err := q.Exec(ctx, `WITH changed AS (
 UPDATE traces SET status=$2,body=COALESCE($3,body),review=$4 WHERE id=$1 RETURNING id
), environments AS (
 DELETE FROM environment_reply_reviews USING changed WHERE first_trace=changed.id OR second_trace=changed.id
)
DELETE FROM prompt_reply_reviews USING changed WHERE first_trace=changed.id OR second_trace=changed.id`, id, status, body, review)
	return err
}

func traceEvent(ctx context.Context, q database.Queries, id, action, actor string, detail any) error {
	raw, err := json.Marshal(detail)
	if err != nil {
		return err
	}
	_, err = q.Exec(ctx, `INSERT INTO trace_events(trace_id,at,action,actor,detail) VALUES($1,$2,$3,$4,$5)`, id, timestamp(time.Now()), action, actor, string(raw))
	return err
}

// removeTraceContent drops consented content and every outcome body, keeping
// the metadata and audit trail.
func removeTraceContent(ctx context.Context, q database.Queries, id, rawBody, status string) error {
	body := decodeObject(rawBody)
	if body == nil {
		body = object{}
	}
	body["content"], body["consent"] = nil, nil
	raw, err := json.Marshal(body)
	if err != nil {
		return err
	}
	if err := changeTraceStatus(ctx, q, id, status, string(raw), nil); err != nil {
		return err
	}
	_, err = q.Exec(ctx, `UPDATE trace_outcomes SET body=NULL WHERE trace_record_id=$1`, id)
	return err
}

// expireTraces removes content past its retention date, oldest first, and
// returns how many traces it changed.
func expireTraces(ctx context.Context, q database.Queries, limit int, actor string) (int, error) {
	now := timestamp(time.Now())
	removedCount := 0
	for remaining := limit; remaining > 0; remaining -= 100 {
		batch, err := traceRows(ctx, q, `SELECT id,body FROM traces WHERE expires_at <= $1 AND status NOT IN ('expired','revoked') ORDER BY expires_at,id LIMIT $2`, now, min(remaining, 100))
		if err != nil {
			return removedCount, err
		}
		for _, row := range batch {
			id := str(row["id"])
			if err := removeTraceContent(ctx, q, id, str(row["body"]), "expired"); err != nil {
				return removedCount, err
			}
			if err := traceEvent(ctx, q, id, "expired", actor, object{}); err != nil {
				return removedCount, err
			}
			removedCount++
		}
		if len(batch) < 100 {
			break
		}
	}
	return removedCount, nil
}

func removed(row object) bool { return row["status"] == "expired" || row["status"] == "revoked" }

func verifyTrace(row object, detail bool) error {
	body := decodeObject(str(row["body"]))
	review := decodeObject(str(row["review"]))
	if body == nil || (row["review"] != nil && row["review"] != "" && review == nil) {
		return corruptTrace
	}
	if removed(row) {
		body["content"], body["consent"] = nil, nil
		review = nil
	} else {
		if digest(body) != row["digest"] {
			return corruptTrace
		}
		if len(review) > 0 {
			content := maps.Clone(review)
			delete(content, "review_digest")
			if digest(content) != review["review_digest"] {
				return traceConflict("Trace review integrity check failed")
			}
		}
	}
	if !detail {
		delete(body, "content")
		if len(review) > 0 {
			review = object{"decision": review["decision"], "actor": review["actor"], "at": review["at"]}
		} else {
			review = nil
		}
	}
	row["body"], row["review"] = body, review
	return nil
}

const traceFields = "id,project,trace_id,digest,status,created_at,expires_at,body,review,redactions"

func listTraces(ctx context.Context, q database.Queries, after int64) (object, error) {
	rows, err := traceRows(ctx, q, "SELECT rowid AS cursor,"+traceFields+" FROM traces WHERE ($1::bigint=0 OR rowid<$1) ORDER BY rowid DESC LIMIT 101", after)
	if err != nil {
		return nil, err
	}
	var next any
	if len(rows) > 100 {
		next = rows[99]["cursor"]
		rows = rows[:100]
	}
	items, failures := []object{}, []object{}
	for _, row := range rows {
		if verifyTrace(row, false) != nil {
			failures = append(failures, object{"id": row["id"], "error": "Integrity check failed"})
			continue
		}
		items = append(items, row)
	}
	if err := attachComparisons(ctx, q, items); err != nil {
		return nil, err
	}
	return object{"items": items, "errors": failures, "next_cursor": next}, nil
}

type outcomes struct {
	items, references []object
	digest            string
}

// outcomeSnapshot reads a trace's outcome history and verifies each entry.
// Removed traces expose none.
func outcomeSnapshot(ctx context.Context, q database.Queries, row object) (outcomes, error) {
	snapshot := outcomes{items: []object{}, references: []object{}}
	if !removed(row) {
		items, err := outcomeItems(ctx, q, row)
		if err != nil {
			return snapshot, err
		}
		snapshot.items = items
		for _, item := range items {
			snapshot.references = append(snapshot.references, object{"id": item["id"], "digest": item["digest"]})
		}
	}
	snapshot.digest = digest(snapshot.references)
	return snapshot, nil
}

func traceDetail(ctx context.Context, q database.Queries, id string) (object, error) {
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
	snapshot, err := outcomeSnapshot(ctx, q, row)
	if err != nil {
		return nil, err
	}
	row["outcomes"] = object{"items": snapshot.items, "references": snapshot.references, "digest": snapshot.digest}
	events, err := traceRows(ctx, q, `SELECT at,action,actor,detail FROM trace_events WHERE trace_id=$1 ORDER BY seq`, id)
	if err != nil {
		return nil, err
	}
	for _, e := range events {
		e["detail"] = decodeObject(str(e["detail"]))
	}
	row["events"] = events
	var exports []string
	err = q.QueryRow(ctx, `SELECT ARRAY(SELECT id FROM trace_exports WHERE trace_ids::jsonb ? $1)`, id).Scan(&exports)
	row["export_ids"] = exports
	return row, err
}
