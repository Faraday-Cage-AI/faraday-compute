package main

import (
	"encoding/json"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/jackc/pgx/v5"
)

func (s *aliasStore) rows(query string, args ...any) ([]object, error) {
	rows, err := s.q.Query(s.ctx, query, args...)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowToMap)
}

func (s *aliasStore) health(stage object) (object, error) {
	policy := obj(stage["policy"])
	if !validCriteria(policy) {
		return nil, errIntegrity
	}
	minimum := int64(number(policy["min_samples"]))
	rows, err := s.rows(`
        WITH requests AS (
            SELECT o.lane, r.status,
                 row_number() OVER(PARTITION BY o.lane,r.status ORDER BY o.rowid) AS rank,
                 (r.body::jsonb->>'elapsed_ms')::float8 AS elapsed,
                 CASE WHEN jsonb_typeof(r.body::jsonb->'service_ms')='number'
                      THEN (r.body::jsonb->>'service_ms')::float8 END AS service,
                 (o.verdict::jsonb->>'passed')::boolean AS passed
            FROM rollout_observations o JOIN inference_requests r ON r.id=o.request_id
            WHERE o.stage_id=$1
        )
        SELECT lane, count(*) AS total,
            count(*) FILTER (WHERE status='pending') AS pending,
            count(*) FILTER (WHERE status NOT IN ('completed','pending')) AS failures,
            count(*) FILTER (WHERE status='completed' AND passed IS NOT NULL) AS reviewed,
            count(*) FILTER (WHERE status='completed' AND passed) AS correct,
            count(*) FILTER (WHERE status='completed' AND rank<=$2 AND passed IS NULL)
                AS missing_reviews,
            count(elapsed) AS timed,
            percentile_disc(0.95) WITHIN GROUP (ORDER BY elapsed) AS p95_ms,
            count(server_ms) AS service_timed,
            percentile_disc(0.50) WITHIN GROUP (ORDER BY server_ms) AS service_p50_ms,
            percentile_disc(0.95) WITHIN GROUP (ORDER BY server_ms) AS service_p95_ms
        FROM (
            SELECT *, CASE WHEN service>=elapsed AND elapsed>=0 THEN service END AS server_ms
            FROM requests
        ) valid GROUP BY lane
        `, stage["stage_id"], minimum)
	if err != nil {
		return nil, err
	}
	metrics := object{}
	for _, m := range rows {
		if m["service_timed"] != m["total"] {
			m["service_p50_ms"], m["service_p95_ms"] = nil, nil
		}
		metrics[str(m["lane"])] = m
	}
	lane := "candidate"
	pending := []object{}
	if number(stage["percent"]) == 0 {
		lane = "shadow"
	} else {
		pending, err = s.rows(`SELECT o.request_id,r.body::jsonb->>'finished_at' AS finished_at FROM rollout_observations o JOIN inference_requests r ON r.id=o.request_id WHERE o.stage_id=$1 AND o.lane='candidate' AND r.status='completed' AND o.verdict IS NULL ORDER BY o.rowid LIMIT 20`, stage["stage_id"])
		if err != nil {
			return nil, err
		}
	}
	m := obj(metrics[lane])
	count := func(k string) int64 { v, _ := m[k].(int64); return v }
	total, reviewed := count("total"), count("reviewed")
	reasons := []string{}
	if total < minimum {
		reasons = append(reasons, "More candidate requests needed")
	}
	if count("pending") > 0 {
		reasons = append(reasons, "Wait for pending requests")
	}
	if reviewed < minimum || count("missing_reviews") > 0 {
		reasons = append(reasons, "More reviewed outcomes needed")
	}
	if reviewed > 0 && float64(count("correct"))/float64(reviewed) < releaseNumber(policy["min_score"]) {
		reasons = append(reasons, "Reviewed quality is below the minimum")
	}
	if total > 0 && float64(count("failures"))/float64(total) > releaseNumber(policy["max_error_rate"]) {
		reasons = append(reasons, "Error rate exceeds the limit")
	}
	p95, ok := m["p95_ms"].(float64)
	if total > 0 && (!ok || count("timed") != total || p95 > releaseNumber(policy["max_p95_ms"])) {
		reasons = append(reasons, "Latency exceeds the limit or timing is incomplete")
	}
	service, ok := m["service_p95_ms"].(float64)
	if total > 0 && policy["max_service_p95_ms"] != nil && (!ok || service > releaseNumber(policy["max_service_p95_ms"])) {
		reasons = append(reasons, "Server latency exceeds the limit or timing is incomplete")
	}
	return object{"metrics": metrics, "blockers": reasons, "needs_review": pending}, nil
}

func (s *aliasStore) status(record object, request string) (object, error) {
	out := object{"checkpoint_rollouts": true, "recent_shadow_checks": []object{}, "shadow_check": nil, "observed": record["rollout"], "health": nil, "monthly_blocker": nil}
	for _, k := range []string{"name", "digest", "revision", "enabled", "endpoint"} {
		out[k] = record[k]
	}
	attempts, err := s.rows(`SELECT id,status,actor,submitted_at,desired::jsonb,outcome::jsonb FROM rollout_attempts WHERE name=$1 ORDER BY rowid DESC LIMIT 10`, record["name"])
	if err != nil {
		return nil, err
	}
	out["attempts"] = attempts
	const receipts = `SELECT o.request_id,o.stage_id,r.status,r.body::jsonb->>'started_at' AS started_at,CASE WHEN r.status='completed' THEN (o.verdict::jsonb->>'passed')::boolean END AS passed
 FROM rollout_observations o JOIN rollout_attempts a ON a.id=o.stage_id JOIN inference_requests r ON r.id=o.request_id
 WHERE a.name=$1 AND a.status='applied' AND o.lane='shadow' AND `
	if request != "" {
		id, ok := pathUUID(request)
		if !ok {
			return nil, apiError{422, "Invalid request ID"}
		}
		found, err := s.rows(receipts+"o.request_id=$2", record["name"], id)
		if err != nil {
			return nil, err
		}
		if len(found) > 0 {
			out["shadow_check"] = found[0]
		}
	}
	if stage := obj(record["rollout"]); stage != nil {
		s.funding.limits(s.ctx, s.q)
		hold, fault := budget.ParseUSD(obj(stage["baseline"])["reserve_usd"])
		if s.funding.failed || fault != "" {
			out["monthly_blocker"] = "unavailable"
		} else if workspace := s.funding.workspace; workspace != nil {
			if project, ok := s.funding.projects[str(record["project"])]; ok && project < *workspace && project < hold.Micro {
				out["monthly_blocker"] = "project"
			} else if *workspace < hold.Micro {
				out["monthly_blocker"] = "workspace"
			}
		}
		out["health"], err = s.health(stage)
		if err != nil {
			return nil, err
		}
		if number(stage["percent"]) == 0 {
			out["recent_shadow_checks"], err = s.rows(receipts+"o.stage_id=$2 ORDER BY o.rowid DESC LIMIT 5", record["name"], stage["stage_id"])
		}
	}
	return out, err
}

func (s *aliasStore) grade(record, b object) (object, error) {
	stage := obj(record["rollout"])
	if number(stage["percent"]) == 0 {
		return nil, conflictText("Only live candidate requests need review")
	}
	return s.verdict(stage["stage_id"], "candidate", str(b["request_id"]), b["passed"].(bool))
}

func (s *aliasStore) verdict(stage any, lane, id string, passed bool) (object, error) {
	v := object{"request_id": id, "actor": s.actor, "passed": passed, "at": timestamp(time.Now())}
	raw, err := json.Marshal(v)
	if err != nil {
		return nil, err
	}
	tag, err := s.q.Exec(s.ctx, `UPDATE rollout_observations o SET verdict=$1 FROM inference_requests r WHERE o.request_id=$2 AND o.stage_id=$3 AND o.lane=$4 AND o.verdict IS NULL AND r.id=o.request_id AND r.status='completed'`, string(raw), id, stage, lane)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() != 1 {
		return nil, conflictText("Choose an unreviewed completed request from this stage")
	}
	return v, nil
}
