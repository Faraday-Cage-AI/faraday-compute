package main

import (
	"context"
	"maps"
	"regexp"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

var sourceDigest = regexp.MustCompile(`^[0-9a-f]{64}$`)

func validSource(source object) bool {
	run, _ := source["run_id"].(string)
	if len(source) != 3 || run == "" || traceUUID(run) != run {
		return false
	}
	if prompt, ok := source["prompt_set"].(string); ok {
		return sourceDigest.MatchString(prompt) && source["split"] == "dev"
	}
	env, _ := source["environment_id"].(string)
	return sourceDigest.MatchString(env) && (source["split"] == "dev" || source["split"] == "test")
}

// Resolve both identities in one batch. An absent index entry can still
// refer to a legacy evaluation journal, never trust producer metadata alone.
func attachComparisons(ctx context.Context, q database.Queries, items []object) error {
	ids := []string{}
	keys := make([][]string, len(items))
	for i, item := range items {
		body := item["body"].(object)
		for _, field := range []string{"request_id", "trace_id"} {
			if body[field] == nil {
				continue
			}
			raw, _ := body[field].(string)
			id := traceUUID(raw)
			keys[i] = append(keys[i], id)
			if id != "" {
				ids = append(ids, id)
			}
		}
	}
	if len(items) == 0 {
		return nil
	}
	rows, err := traceRows(ctx, q, `WITH ids AS (SELECT DISTINCT unnest($1::text[]) AS id)
SELECT id,s.body,s.digest,
 CASE WHEN s.request_id IS NULL THEN EXISTS(
 SELECT FROM prompt_comparisons p WHERE (p.body::jsonb->'requests') @> jsonb_build_array(ids.id)) END AS prompt,
 CASE WHEN s.request_id IS NULL THEN (
 SELECT jsonb_build_object('run_id',b.body::jsonb->'id','environment_id',b.body::jsonb#>'{plan,environment_id}',
 'split',b.body::jsonb#>'{plan,spec,split}')::text FROM environment_benchmarks b
 WHERE strpos(b.body,ids.id)>0 AND (b.body::jsonb->'request_ids') ? ids.id ORDER BY b.rowid LIMIT 1) END AS legacy
 FROM ids LEFT JOIN comparison_trace_sources s ON s.request_id=ids.id`, ids)
	if err != nil {
		return err
	}
	sources := map[string]object{"": nil}
	for _, row := range rows {
		id := row["id"].(string)
		if row["prompt"] == true {
			sources[id] = nil
			continue
		}
		if row["body"] == nil && row["legacy"] == nil {
			continue
		}
		source := decodeObject(str(row["legacy"]))
		if row["body"] != nil {
			source = decodeObject(str(row["body"]))
			if source != nil {
				source["request_id"] = id
				bound := digest(source) == row["digest"]
				delete(source, "request_id")
				if !bound {
					source = nil
				}
			}
		}
		if !validSource(source) {
			source = nil
		}
		sources[id] = source
	}
	for i, item := range items {
		var found object
		for _, key := range keys[i] {
			source, ok := sources[key]
			if !ok {
				continue
			}
			if source == nil || (found != nil && !maps.Equal(found, source)) {
				item["comparison"] = object{"state": "unavailable", "training_allowed": false, "reason": "Comparison provenance cannot be verified. Ask the operator to inspect it."}
				found = nil
				break
			}
			found = source
		}
		if found != nil {
			result := maps.Clone(found)
			result["state"], result["training_allowed"] = "evaluation", false
			result["reason"] = "Comparison captures are evaluation evidence, not new training examples. Use separately reviewed production or training examples."
			item["comparison"] = result
		}
	}
	return nil
}
