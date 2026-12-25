package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

type learningStore struct {
	ctx    context.Context
	q      database.Queries
	tenant string
}

// Keep the owner check in the same workspace transaction as the records.
func (s learningStore) checkOwner(write bool) error {
	var mismatch bool
	if err := s.q.QueryRow(s.ctx, "SELECT EXISTS(SELECT FROM learning_owner WHERE tenant <> $1)", s.tenant).Scan(&mismatch); err != nil {
		return err
	}
	if mismatch {
		return conflict("Learning state belongs to another tenant; use a separate data directory")
	}
	if write {
		_, err := s.q.Exec(s.ctx, "INSERT INTO learning_owner(tenant) VALUES ($1) ON CONFLICT DO NOTHING", s.tenant)
		return err
	}
	return nil
}

func (a *api) learningRoutes(w http.ResponseWriter, r *http.Request, ws workspace) {
	parts := strings.Split(strings.TrimPrefix(r.URL.Path, "/v1/"), "/")
	if len(parts) < 2 || len(parts) > 4 || parts[len(parts)-1] == "" || len(parts) > 2 && parts[2] == "" {
		reject(w, 404, "Not Found")
		return
	}
	kind := parts[1]
	id, action := "", ""
	if len(parts) > 2 {
		id = parts[2]
	}
	if len(parts) == 4 {
		action = parts[3]
	}
	read, write := false, false
	switch parts[0] + "/" + kind {
	case "decisions/policies", "decisions/scorecards", "learning/reports":
		read = action == ""
	case "learning/events":
		read = id != "" && action == ""
	case "learning/corrections":
		read = action == ""
		write = id == "" || action == "review"
	case "learning/capabilities":
		read = action == "" || action == "bundle"
		write = action == "preview" || action == "activate" || action == "deactivate"
	case "learning/context":
		write = id == ""
	}
	if !read && !write {
		reject(w, 404, "Not Found")
		return
	}
	post := r.Method == "POST"
	if !(post && write || r.Method == "GET" && read) {
		allow := "GET"
		if !read {
			allow = "POST"
		} else if write {
			allow = "GET, POST"
		}
		methodNotAllowed(w, allow)
		return
	}
	var body object
	if post && (decodeBody(w, r, &body) != nil || body == nil) {
		result(w, 0, nil, malformed)
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	mutate := post && (kind == "corrections" || action == "activate" || action == "deactivate")
	tx := a.db.Read
	if mutate {
		tx = a.db.Write
	}
	status := 200
	var out any
	err := tx(r.Context(), ws.schema, func(q database.Queries) error {
		s := learningStore{r.Context(), q, ws.tenant}
		if err := s.checkOwner(mutate); err != nil {
			return err
		}
		var err error
		switch {
		case action == "activate" || action == "deactivate":
			out, err = s.changeActivation(id, action, body)
		case mutate:
			if id == "" {
				status = 201
			}
			out, err = s.correction(id, body)
		case post:
			out, err = s.lessons(id, body)
		case kind == "events":
			out, err = s.events(id)
		case id == "":
			out, err = s.records(kind, "")
		default:
			var record object
			record, err = s.one(kind, id)
			out = record
			if err == nil && action == "bundle" {
				out = object{"content": record["content"], "digest": record["digest"]}
			}
		}
		return err
	})
	result(w, status, out, err)
}

func learningDigest(v object) string {
	raw, err := canonicalJSON(v)
	if err != nil {
		return ""
	}
	return hash(raw)
}

func (s learningStore) records(kind, id string) ([]object, error) {
	// Table names are constants. Preserve JSON numbers through digest verification.
	var query string
	args := []any{}
	switch kind {
	case "corrections":
		query = "SELECT id,body,status FROM corrections WHERE true"
	case "capabilities":
		query = "SELECT id,body,status FROM capabilities WHERE true"
	case "reports":
		query = "SELECT id,body,'' FROM learning_reports WHERE true"
	case "policies", "scorecards":
		query = "SELECT id,body,'' FROM decision_records WHERE kind=$1"
		args = append(args, kind)
	default:
		return nil, malformed
	}
	if id != "" {
		if len(args) == 0 {
			query += " AND id=$1"
		} else {
			query += " AND id=$2"
		}
		args = append(args, id)
	}
	rows, err := s.q.Query(s.ctx, query+" ORDER BY rowid DESC LIMIT 200", args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []object{}
	for rows.Next() {
		var key, raw, status string
		if err := rows.Scan(&key, &raw, &status); err != nil {
			return nil, err
		}
		value, _ := strictJSON(raw)
		record, ok := value.(object)
		if !ok {
			return nil, errors.New("invalid learning record")
		}
		if status != "" {
			record["status"] = status
		}
		content, _ := record["content"].(object)
		if kind == "policies" || kind == "scorecards" {
			digest := learningDigest(content)
			expected := learningDigest(object{"kind": kind, "tenant": s.tenant, "content_digest": digest})
			if content == nil || digest != record["digest"] || expected != key || record["id"] != key || record["kind"] != kind {
				return nil, conflict("Decision record integrity check failed")
			}
		}
		if kind == "capabilities" && id != "" {
			if content["schema_version"] != json.Number("1") {
				return nil, apiError{422, "Unsupported bundle schema"}
			}
			if learningDigest(content) != record["digest"] {
				return nil, apiError{422, "Bundle digest mismatch"}
			}
		}
		out = append(out, record)
	}
	return out, rows.Err()
}

func (s learningStore) one(kind, id string) (object, error) {
	if id == "" {
		return nil, pgx.ErrNoRows
	}
	rows, err := s.records(kind, id)
	if err != nil {
		return nil, err
	}
	if len(rows) == 0 {
		return nil, pgx.ErrNoRows
	}
	return rows[0], nil
}

func (s learningStore) events(id string) ([]object, error) {
	rows, err := s.q.Query(s.ctx, "SELECT seq,at,action,detail FROM learning_events WHERE resource_id=$1 ORDER BY seq", id)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []object{}
	for rows.Next() {
		var seq int64
		var at, action, detail string
		if err := rows.Scan(&seq, &at, &action, &detail); err != nil {
			return nil, err
		}
		out = append(out, object{"seq": seq, "resource_id": id, "at": at, "action": action, "detail": json.RawMessage(detail)})
	}
	return out, rows.Err()
}

var learningName = regexp.MustCompile("^[a-z][a-z0-9-]{0,62}$")
var learningKey = regexp.MustCompile("^[a-z][a-z0-9_]{0,63}$")
var learningHash = regexp.MustCompile("^[a-f0-9]{64}$")

func scopedInput(body object) bool {
	scope, _ := body["scope"].(object)
	if len(scope) < 1 || len(scope) > 20 {
		return false
	}
	normalized := object{}
	for k, v := range scope {
		key, value := strings.TrimSpace(k), strings.TrimSpace(str(v))
		if !learningKey.MatchString(key) || !validText(value, 160) || value == "*" || normalized[key] != nil {
			return false
		}
		normalized[key] = value
	}
	body["scope"] = normalized
	for k, v := range body {
		if k != "scope" {
			body[k] = strings.TrimSpace(str(v))
		}
	}
	return learningName.MatchString(str(body["workflow"]))
}

func (s learningStore) lessons(id string, body object) (object, error) {
	if len(body) != 3 || !scopedInput(body) || !learningName.MatchString(str(body["name"])) {
		return nil, malformed
	}
	active := id == ""
	if active {
		if err := s.q.QueryRow(s.ctx, "SELECT capability_id FROM active_capabilities WHERE name=$1", body["name"]).Scan(&id); err != nil {
			return nil, err
		}
	}
	cap, err := s.one("capabilities", id)
	if err != nil {
		return nil, err
	}
	content := cap["content"].(object)
	if content["name"] != body["name"] {
		return nil, apiError{422, "Capability name does not match"}
	}
	if content["workflow"] != body["workflow"] {
		return nil, apiError{422, "Bundle belongs to a different workflow"}
	}
	scope := body["scope"].(object)
	matches := []any{}
	lessons, ok := content["lessons"].([]any)
	if !ok {
		return nil, malformed
	}
	for _, item := range lessons {
		lesson, _ := item.(object)
		required, _ := lesson["scope"].(object)
		if len(required) == 0 {
			return nil, malformed
		}
		match := true
		for key, v := range required {
			if !validText(v, 160) || scope[key] != v {
				match = false
				break
			}
		}
		if match {
			matches = append(matches, item)
		}
	}
	out := object{"digest": cap["digest"], "lessons": matches}
	if active {
		out["capability_id"] = id
		out["version"] = content["version"]
	} else {
		out["status"] = cap["status"]
	}
	return out, nil
}

func (s learningStore) correction(id string, body object) (object, error) {
	var record, detail object
	var status, action string
	now := timestamp(time.Now())
	if id == "" {
		if len(body) != 10 || !scopedInput(body) || !learningName.MatchString(str(body["lesson_key"])) || !validText(body["submitted_by"], 160) || !validText(body["source_ref"], 1000) || body["original_output"] == body["corrected_output"] {
			return nil, malformed
		}
		for _, key := range []string{"input", "original_output", "corrected_output", "lesson", "reason"} {
			if !validText(body[key], 32000) {
				return nil, malformed
			}
		}
		id = strings.ReplaceAll(newUUID(), "-", "")
		record = object{"id": id, "created_at": now, "digest": learningDigest(body), "content": body, "review": nil}
		status, action = "pending", "correction_recorded"
		detail = object{"digest": record["digest"]}
		raw, err := canonicalJSON(record)
		if err != nil {
			return nil, err
		}
		if _, err := s.q.Exec(s.ctx, "INSERT INTO corrections(id,status,body) VALUES($1,$2,$3)", id, status, raw); err != nil {
			return nil, err
		}
	} else {
		if _, ok := body["decision"]; !ok {
			body["decision"] = "approve"
		}
		if _, ok := body["note"]; !ok {
			body["note"] = ""
		}
		for k, v := range body {
			t, ok := v.(string)
			if !ok {
				return nil, malformed
			}
			body[k] = strings.TrimSpace(t)
		}
		if len(body) != 4 || !learningHash.MatchString(str(body["digest"])) || !validText(body["reviewer"], 160) || utf8.RuneCountInString(str(body["note"])) > 2000 {
			return nil, malformed
		}
		switch body["decision"] {
		case "approve":
			status = "approved"
		case "reject":
			status = "rejected"
		default:
			return nil, malformed
		}
		var err error
		record, err = s.one("corrections", id)
		if err != nil {
			return nil, err
		}
		content, _ := record["content"].(object)
		if record["digest"] != body["digest"] || learningDigest(content) != body["digest"] {
			return nil, conflict("Correction digest differs from the reviewed content")
		}
		delete(record, "status")
		review := object{"at": now}
		for k, v := range body {
			review[k] = v
		}
		record["review"] = review
		raw, err := canonicalJSON(record)
		if err != nil {
			return nil, err
		}
		tag, err := s.q.Exec(s.ctx, "UPDATE corrections SET status=$2,body=$3 WHERE id=$1 AND status='pending'", id, status, raw)
		if err != nil {
			return nil, err
		}
		if tag.RowsAffected() != 1 {
			return nil, conflict("Correction was already reviewed; submit a new correction to revise it")
		}
		action, detail = status, body
	}
	if err := s.event(id, action, detail); err != nil {
		return nil, err
	}
	record["status"] = status
	return record, nil
}

func (s learningStore) event(id, action string, detail object) error {
	raw, err := canonicalJSON(detail)
	if err != nil {
		return err
	}
	if _, err = s.q.Exec(s.ctx, "INSERT INTO learning_events(resource_id,at,action,detail) VALUES($1,$2,$3,$4)", id, timestamp(time.Now()), action, raw); err != nil {
		return err
	}
	return nil
}

// The workspace write lock serializes the version check, active pointer and
// events with Python writers. A retired revision must never become active again.
func (s learningStore) changeActivation(id, action string, body object) (object, error) {
	for k, v := range body {
		t, ok := v.(string)
		if !ok {
			return nil, malformed
		}
		body[k] = strings.TrimSpace(t)
	}
	if len(body) != 3 || !learningHash.MatchString(str(body["digest"])) || !validText(body["reviewer"], 160) {
		return nil, malformed
	}
	cap, err := s.one("capabilities", id)
	if err != nil {
		return nil, err
	}
	if action == "deactivate" {
		if !validText(body["reason"], 32000) {
			return nil, malformed
		}
		if cap["digest"] != body["digest"] {
			return nil, conflict("Deactivation digest differs from the reviewed capability")
		}
		tag, err := s.q.Exec(s.ctx, "DELETE FROM active_capabilities WHERE capability_id=$1", id)
		if err != nil {
			return nil, err
		}
		if tag.RowsAffected() != 1 {
			return nil, conflict("Only the current active capability can be deactivated")
		}
		if _, err = s.q.Exec(s.ctx, "UPDATE capabilities SET status='retired' WHERE id=$1", id); err != nil {
			return nil, err
		}
		cap["status"] = "retired"
		return cap, s.event(id, "deactivated", body)
	}
	if _, ok := body["report_id"]; !ok {
		return nil, malformed
	}
	report, err := s.one("reports", str(body["report_id"]))
	if err != nil {
		return nil, err
	}
	if cap["digest"] != body["digest"] {
		return nil, conflict("Approval digest differs from the reviewed capability")
	}
	if report["capability_id"] != id || report["capability_digest"] != body["digest"] {
		return nil, conflict("Evaluation evidence belongs to another capability")
	}
	if report["gate_passed"] != true {
		return nil, conflict("Comparison did not pass its quality and regression gates")
	}
	if report["transport"] != "http" || report["evidence_kind"] != "customer" {
		return nil, conflict("Activation requires HTTP evaluation on a customer-labeled suite")
	}
	content := cap["content"].(object)
	name := str(content["name"])
	var stale bool
	err = s.q.QueryRow(s.ctx, `SELECT EXISTS(SELECT FROM capabilities
 WHERE name=$1 AND status IN ('active','retired') AND version >= (SELECT version FROM capabilities WHERE id=$2))`, name, id).Scan(&stale)
	if err != nil {
		return nil, err
	}
	if stale {
		return nil, conflict("Cannot activate an older version; build a new reviewed revision")
	}
	tag, err := s.q.Exec(s.ctx, "UPDATE capabilities SET status='active' WHERE id=$1 AND name=$2 AND status='draft'", id, name)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() != 1 {
		return nil, conflict("Only a draft capability can be activated")
	}
	var previous string
	err = s.q.QueryRow(s.ctx, `UPDATE capabilities SET status='retired'
 WHERE id=(SELECT capability_id FROM active_capabilities WHERE name=$1) RETURNING id`, name).Scan(&previous)
	if err == nil {
		if err = s.event(previous, "retired", object{"replaced_by": id}); err != nil {
			return nil, err
		}
	} else if !errors.Is(err, pgx.ErrNoRows) {
		return nil, err
	}
	_, err = s.q.Exec(s.ctx, `INSERT INTO active_capabilities(name,capability_id) VALUES($1,$2)
 ON CONFLICT(name) DO UPDATE SET capability_id=excluded.capability_id`, name, id)
	if err != nil {
		return nil, err
	}
	cap["status"] = "active"
	return cap, s.event(id, "activated", body)
}
