package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"slices"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

const traceWithdrawn = "Source traces were withdrawn, expired or are no longer approved. " +
	"Choose new reviewed data before using this copy."

// inspectTraceSource is SourceEligibility._inspect with a connection already
// open: whether every trace behind an environment built from an inbox is still
// approved, and whether the stored snapshot still matches what those traces
// would export today. Only the saved-model reads use it. The data download
// route keeps failing closed for trace-linked data, because Python also records
// an artifact_download_authorized event on each trace there.
func inspectTraceSource(ctx context.Context, q database.Queries, tenant string, manifest object) object {
	result, err := traceEligibility(ctx, q, tenant, manifest)
	var conflict traceConflict
	switch {
	case err == nil:
		return result
	case errors.As(err, &conflict):
		// Python lets a Conflict from the rebuilt export propagate unchanged.
		return sourceResult("blocked", conflict.Error())
	case errors.Is(err, malformed):
		return sourceResult("blocked", "Source lineage or approval changed. Rebuild from reviewed traces.")
	default:
		return sourceResult("unavailable", "Source approval cannot be checked. Retry when storage is available.")
	}
}

func traceEligibility(ctx context.Context, q database.Queries, tenant string, manifest object) (object, error) {
	source := obj(manifest["trace_source"])
	if manifest["kind"] != "environments" || source["retention"] != "separate-copy" {
		return nil, malformed
	}
	reviews, ok := source["reviews"].([]any)
	if !ok || len(reviews) < 1 || len(reviews) > 100 {
		return nil, malformed
	}
	ids := make([]string, len(reviews))
	for i, item := range reviews {
		ids[i] = traceUUID(str(obj(item)["trace_id"]))
		if ids[i] == "" {
			return nil, malformed
		}
	}
	for i := 1; i < len(ids); i++ {
		if ids[i-1] >= ids[i] {
			return nil, malformed
		}
	}
	var owner string
	switch err := q.QueryRow(ctx, "SELECT tenant FROM trace_owner").Scan(&owner); {
	case errors.Is(err, pgx.ErrNoRows):
		return nil, malformed
	case err != nil:
		return nil, err
	case owner != tenant:
		return nil, malformed
	}
	exportID := traceUUID(str(source["export_id"]))
	if exportID == "" {
		return nil, malformed
	}
	var name, sum, raw string
	switch err := q.QueryRow(ctx, "SELECT name,digest,trace_ids FROM trace_exports WHERE id=$1", exportID).Scan(&name, &sum, &raw); {
	case errors.Is(err, pgx.ErrNoRows):
		return nil, malformed
	case err != nil:
		return nil, err
	}
	var recorded []string
	if json.Unmarshal([]byte(raw), &recorded) != nil || !slices.Equal(recorded, ids) || sum != source["snapshot_digest"] {
		return nil, malformed
	}

	now := timestamp(time.Now())
	states := make([]any, 0, len(ids))
	var expiry []string
	blocked, evidence := false, false
	for _, id := range ids {
		rows, err := traceRows(ctx, q, "SELECT status,expires_at,body FROM traces WHERE id=$1", id)
		if err != nil {
			return nil, err
		}
		state := "missing"
		if len(rows) > 0 {
			row := rows[0]
			expires := str(row["expires_at"])
			expiry = append(expiry, expires)
			switch {
			case row["status"] == "revoked":
				state = "withdrawn"
			case expires <= now || row["status"] == "expired":
				state = "expired"
			case row["status"] != "approved":
				state = "not_approved"
			default:
				state = "approved"
				body := decodeObject(str(row["body"]))
				if body == nil {
					return nil, malformed
				}
				item := object{"body": body}
				if err := attachComparisons(ctx, q, []object{item}); err != nil {
					return nil, err
				}
				if item["comparison"] != nil {
					state = "evaluation_evidence"
				}
			}
		}
		if state != "approved" {
			blocked = true
		}
		evidence = evidence || state == "evaluation_evidence"
		states = append(states, object{"id": id, "state": state})
	}
	var earliest any
	if len(expiry) > 0 {
		earliest = slices.Min(expiry)
	}
	if blocked {
		reason := traceWithdrawn
		if evidence {
			reason = comparisonBoundary
		}
		result := sourceResult("blocked", reason)
		result["traces"], result["expires_at"] = states, earliest
		return result, nil
	}

	content, err := exportContent(ctx, q, name, ids)
	if err != nil {
		return nil, err
	}
	expected := []any{}
	for _, item := range content["lineage"].([]any) {
		record := obj(item)
		review := obj(record["review"])
		expected = append(expected, object{
			"trace_id": record["id"], "capture_digest": record["digest"],
			"review_digest": review["review_digest"], "reviewed_at": review["at"], "reviewed_by": review["actor"],
		})
	}
	var tasks bytes.Buffer
	for _, task := range content["tasks"].([]any) {
		line, err := encode(task)
		if err != nil {
			return nil, malformed
		}
		tasks.Write(line)
		tasks.WriteByte('\n')
	}
	spec := obj(content["spec"])
	policy := obj(manifest["policy"])
	if digest(content) != source["snapshot_digest"] ||
		digest(reviews) != digest(expected) ||
		digest(manifest["spec"]) != digest(spec) ||
		digest(policy) != digest(spec["policy"]) ||
		policy["tenant"] != tenant ||
		manifest["evidence_kind"] != spec["evidence_kind"] ||
		manifest["source_sha256"] != sha(tasks.Bytes()) {
		return nil, malformed
	}
	result := sourceResult("eligible", "Linked source approvals are current.")
	result["traces"], result["expires_at"] = states, earliest
	return result, nil
}
