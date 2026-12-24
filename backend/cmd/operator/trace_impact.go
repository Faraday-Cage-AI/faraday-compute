package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

const (
	impactLimit = 200
	// Environment packages and managed runs live in artifact storage and the
	// run journal, which the Go operator does not read yet. When either could
	// hold work built from a trace, say so instead of reporting none.
	impactGap = "Environments and managed runs are not inspected by this operator yet."
)

// traceImpact lists the copies and decisions that depend on one trace. Like
// the Python inventory it is bounded and never an erasure receipt.
func (a *api) traceImpact(w http.ResponseWriter, r *http.Request, ws workspace, raw string) {
	id, ok := pathTraceID(w, raw)
	if !ok {
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	var out object
	err := a.db.Read(r.Context(), ws.schema, func(q database.Queries) error {
		var err error
		out, err = impactOf(r.Context(), q, a.environmentsDirectory(ws), ws.tenant, id)
		return err
	})
	var conflict traceConflict
	switch {
	case err == nil:
		respond(w, 200, out)
	case errors.Is(err, pgx.ErrNoRows):
		reject(w, 404, "Resource not found")
	case errors.As(err, &conflict):
		reject(w, 409, conflict.Error())
	default:
		reject(w, 503, "Could not inspect affected work; check operator storage")
	}
}

// environmentsDirectory is where Python keeps this workspace's environment
// packages, or "" when the data directory is unknown or the workspace is not
// the home installation.
func (a *api) environmentsDirectory(ws workspace) string {
	base := os.Getenv("FARADAY_DATA_DIR")
	if base == "" || ws.space != "home" {
		return ""
	}
	return filepath.Join(base, ws.tenant, "sources", "environments")
}

func impactOf(ctx context.Context, q database.Queries, environments, tenant, id string) (object, error) {
	now := timestamp(time.Now())
	result := object{
		"trace_id": id, "checked_at": now,
		"environments": []any{}, "learning_drafts": []any{}, "job_plans": []any{},
		"export_ids": []any{}, "exports": []any{}, "managed_runs": []any{}, "decisions": []any{},
		"boundary": "Check active jobs until they stop. Review saved checkpoints, backups and " +
			"external copies separately. File authorizations cannot confirm delivery or deletion.",
	}
	problems := map[string]bool{}
	truncated := false

	var owner string
	if err := q.QueryRow(ctx, "SELECT tenant FROM trace_owner").Scan(&owner); err != nil || owner != tenant {
		return nil, pgx.ErrNoRows
	}
	rows, err := traceRows(ctx, q, "SELECT status,expires_at FROM traces WHERE id=$1", id)
	if err != nil {
		return nil, err
	}
	if len(rows) == 0 {
		return nil, pgx.ErrNoRows
	}
	status, expires := str(rows[0]["status"]), str(rows[0]["expires_at"])
	result["trace_status"], result["expires_at"] = status, expires
	result["source_usable"] = status == "approved" && expires > now

	linkedExports, err := exportHistory(ctx, q, id, result, problems, &truncated)
	if err != nil {
		return nil, err
	}

	// Which environments were built from this trace comes from the audit
	// trail. Their packages are files, so they cannot be confirmed here.
	built, err := traceRows(ctx, q, "SELECT detail FROM trace_events WHERE trace_id=$1 AND action='environment_built' ORDER BY seq DESC LIMIT $2", id, impactLimit+1)
	if err != nil {
		return nil, err
	}
	truncated = truncated || len(built) > impactLimit
	known := map[string]bool{}
	for _, event := range built[:min(len(built), impactLimit)] {
		key, _ := decodeObject(str(event["detail"]))["environment_id"].(string)
		if !sourceDigest.MatchString(key) {
			problems["A build receipt could not be inspected."] = true
			continue
		}
		known[key] = true
	}
	if len(known) > 0 || environments == "" {
		problems[impactGap] = true
	} else if entries, err := os.ReadDir(environments); err == nil && len(entries) > 0 {
		problems[impactGap] = true
	} else if err != nil && !os.IsNotExist(err) {
		problems[impactGap] = true
	}

	matches := func(source object) bool {
		trace := obj(source["trace_source"])
		reviews, _ := trace["reviews"].([]any)
		for _, review := range reviews {
			if obj(review)["trace_id"] == id {
				return true
			}
		}
		key, _ := source["id"].(string)
		return known[key]
	}

	var tables []string
	rowsTables, err := q.Query(ctx, "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema()")
	if err != nil {
		return nil, err
	}
	tables, err = pgx.CollectRows(rowsTables, pgx.RowTo[string])
	if err != nil {
		return nil, err
	}
	drafts := []any{}
	if slices.Contains(tables, "training_drafts") {
		rows, err := traceRows(ctx, q, "SELECT id,body FROM training_drafts WHERE tenant=$1 ORDER BY rowid DESC LIMIT $2", tenant, impactLimit+1)
		if err != nil {
			return nil, err
		}
		truncated = truncated || len(rows) > impactLimit
		for _, row := range rows[:min(len(rows), impactLimit)] {
			body := decodeObject(str(row["body"]))
			if body == nil {
				problems["A learning draft could not be inspected."] = true
				continue
			}
			if !matches(obj(body["source"])) {
				continue
			}
			name, hasName := obj(body["spec"])["name"]
			revision, hasRevision := body["revision"]
			if !hasName || !hasRevision {
				problems["A learning draft could not be inspected."] = true
				continue
			}
			drafts = append(drafts, object{"id": row["id"], "name": name, "revision": revision})
		}
	}
	result["learning_drafts"] = drafts

	plans, err := traceRows(ctx, q, "SELECT id,status,body FROM plans ORDER BY rowid DESC LIMIT $1", impactLimit+1)
	if err != nil {
		return nil, err
	}
	truncated = truncated || len(plans) > impactLimit
	jobs := []any{}
	for _, plan := range plans[:min(len(plans), impactLimit)] {
		body := decodeObject(str(plan["body"]))
		spec := obj(body["spec"])
		if spec == nil || spec["tenant"] == nil {
			problems["A job plan could not be inspected."] = true
			continue
		}
		if spec["tenant"] != tenant {
			continue
		}
		path, _ := spec["dataset_path"].(string)
		listed := matches(obj(obj(body["provenance"])["source"]))
		for key := range known {
			listed = listed || strings.HasPrefix(path, "/datasets/"+key+"/")
		}
		if !listed {
			continue
		}
		if spec["name"] == nil {
			problems["A job plan could not be inspected."] = true
			continue
		}
		state := str(plan["status"])
		jobs = append(jobs, object{"id": plan["id"], "name": spec["name"], "status": state, "requires_run_review": state != "draft" && state != "approved"})
	}
	result["job_plans"] = jobs

	// Authorizations for the files that carry this trace's content.
	var approvals []any
	files := []struct {
		kind string
		ids  []string
	}{{"trace_exports", sortedKeys(linkedExports)}, {"environments", sortedKeys(known)}}
	for _, file := range files {
		for _, artifact := range file.ids {
			rows, err := traceRows(ctx, q, "SELECT filename,actor,authorized_at FROM download_authorizations WHERE tenant=$1 AND kind=$2 AND artifact_id=$3 ORDER BY rowid", tenant, file.kind, artifact)
			if err != nil {
				return nil, err
			}
			for _, row := range rows {
				approvals = append(approvals, object{"kind": file.kind, "id": artifact, "filename": row["filename"], "actor": row["actor"], "authorized_at": row["authorized_at"]})
			}
		}
	}
	if len(approvals) > impactLimit {
		truncated = true
		approvals = approvals[:impactLimit]
	}
	if approvals == nil {
		approvals = []any{}
	}
	result["download_authorizations"] = approvals

	messages := make([]string, 0, len(problems))
	for message := range problems {
		messages = append(messages, message)
	}
	sort.Strings(messages)
	result["errors"], result["truncated"] = messages, truncated
	return result, nil
}

func sortedKeys(set map[string]bool) []string {
	keys := make([]string, 0, len(set))
	for key := range set {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}

func exportHistory(ctx context.Context, q database.Queries, id string, result object, problems map[string]bool, truncated *bool) (map[string]bool, error) {
	events, err := traceRows(ctx, q, `SELECT at,action,actor,detail FROM trace_events WHERE trace_id=$1 AND action IN ('captured','approve','reject','revoked','expired','exported') ORDER BY seq`, id)
	if err != nil {
		return nil, err
	}
	creators := map[string]string{}
	decisions := []any{}
	for _, event := range events {
		if event["action"] != "exported" {
			decisions = append(decisions, object{"at": event["at"], "action": event["action"], "actor": event["actor"]})
			continue
		}
		key, ok := decodeObject(str(event["detail"]))["export_id"].(string)
		if !ok {
			problems["An export event could not be inspected."] = true
			continue
		}
		creators[key] = str(event["actor"])
	}
	result["decisions"] = decisions

	// Filter before applying the view limit so newer, unrelated receipts
	// cannot displace this trace.
	exports, err := traceRows(ctx, q, "SELECT id,created_at,trace_ids FROM trace_exports ORDER BY rowid DESC LIMIT $1", maxTraceExports+1)
	if err != nil {
		return nil, err
	}
	linked := map[string]bool{}
	listed, exportIDs := []any{}, []any{}
	for index, export := range exports {
		if index == maxTraceExports {
			*truncated = true
			break
		}
		var ids []string
		if err := json.Unmarshal([]byte(str(export["trace_ids"])), &ids); err != nil {
			problems["An export receipt could not be inspected."] = true
			continue
		}
		if !slices.Contains(ids, id) {
			continue
		}
		key := str(export["id"])
		linked[key] = true
		if len(listed) >= impactLimit {
			*truncated = true
			continue
		}
		exportIDs = append(exportIDs, key)
		var creator any
		if name, ok := creators[key]; ok {
			creator = name
		}
		listed = append(listed, object{"id": key, "created_at": export["created_at"], "created_by": creator})
	}
	result["export_ids"], result["exports"] = exportIDs, listed
	return linked, nil
}
