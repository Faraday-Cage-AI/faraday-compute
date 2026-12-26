package main

import (
	"encoding/json"
	"errors"
	"maps"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/evaluation"
	"github.com/jackc/pgx/v5"
)

func releaseNumber(v any) float64 {
	n, ok := v.(json.Number)
	if !ok {
		return -1
	}
	f, err := n.Float64()
	if err != nil {
		return -1
	}
	return f
}

func validCriteria(p object) bool {
	for k := range p {
		switch k {
		case "min_samples", "min_score", "max_error_rate", "max_p95_ms":
		case "max_service_p95_ms":
			if p[k] == nil {
				delete(p, k)
			} else if number(p[k]) < 1 || number(p[k]) > 3600000 {
				return false
			}
		default:
			return false
		}
	}
	samples, latency := number(p["min_samples"]), number(p["max_p95_ms"])
	score, rate := releaseNumber(p["min_score"]), releaseNumber(p["max_error_rate"])
	return samples >= 1 && samples <= 1000000 && latency >= 1 && latency <= 3600000 && score > 0 && score <= 1 && rate >= 0 && rate < 1
}

// Registered HTTP endpoints pin the checkpoint artifact in model_revision.
// Never infer approval from a model name or accept evaluation data from the caller.
func (s *aliasStore) checkpoint(p *endpointProfile, required bool) (object, error) {
	if !digestPattern.MatchString(p.cfg.ModelRevision) && !required {
		return nil, nil
	}
	var run, project, source, weights string
	err := s.q.QueryRow(s.ctx, `SELECT c.run_id,r.project,coalesce(r.plan#>>'{binding,dataset_sha256}',''),c.adapter_sha256
 FROM run_checkpoints c JOIN run_orders r ON r.id=c.run_id
 WHERE c.artifact_sha256=$1 AND r.phase='artifact_ready' ORDER BY c.registered_at DESC LIMIT 1`, p.cfg.ModelRevision).Scan(&run, &project, &source, &weights)
	denied := conflictText("Choose a currently promoted checkpoint from the same project")
	if errors.Is(err, pgx.ErrNoRows) {
		if !required {
			return nil, nil
		}
		return nil, denied
	}
	if err != nil {
		return nil, err
	}
	if project != p.budgetConfig().Project {
		return nil, denied
	}
	status, err := evaluation.StatusOf(s.ctx, s.q, run)
	if errors.Is(err, evaluation.ErrRules) {
		return nil, denied
	}
	if err != nil {
		return nil, err
	}
	if !status.Releasable() || status.ArtifactSHA256 != p.cfg.ModelRevision {
		return nil, denied
	}
	report := status.Latest.Report
	if required && (!digestPattern.MatchString(source) || p.cfg.ToolCalling != "disabled" || present(p.cfg.Trace)) {
		return nil, conflictText("Release requires pinned data and endpoints without tools or tracing")
	}
	return object{"endpoint": p.cfg.Name, "endpoint_digest": p.digest, "budget_digest": p.budgetDigest(), "run_id": run, "artifact_sha256": status.ArtifactSHA256, "weights_sha256": weights,
		"dataset_sha256": report.DatasetSHA256, "source_sha256": source, "benchmark_sha256": hash(string(report.Raw)), "evaluation_id": status.Latest.ID,
		"policy_sha256": digest(p.cfg.DataPolicyRef), "metric": report.Metric, "score": json.Number(formatFloat(report.Score)), "total": report.Total, "gate_passed": true,
		"max_input_chars": p.cfg.Limits.MaxInputChars, "max_output_tokens": p.cfg.Limits.MaxOutputToks, "reserve_usd": p.budgetConfig().ReservePerRequestUSD}, nil
}

func (s *aliasStore) evidence(binding object, project string) (object, error) {
	p, _, err := s.availableTarget(binding, project)
	if err != nil {
		return nil, err
	}
	return s.checkpoint(p, true)
}

func (s *aliasStore) plan(current, b object, apply bool) (object, error) {
	action := str(b["action"])
	old, policy := obj(current["rollout"]), obj(b["policy"])
	id := strings.ReplaceAll(str(b["id"]), "-", "")
	switch action {
	case "shadow":
		if !validCriteria(policy) {
			return nil, apiError{422, "Invalid release policy"}
		}
	case "advance", "rollback":
		if b["endpoint"] != nil || b["policy"] != nil {
			return nil, apiError{422, "The candidate and policy are fixed for this rollout"}
		}
	default:
		return nil, apiError{422, "Invalid release proposal or policy"}
	}
	if action != "rollback" && current["enabled"] != true {
		return nil, conflictText("Resume the name before advancing")
	}
	var used bool
	if err := s.q.QueryRow(s.ctx, "SELECT EXISTS(SELECT FROM rollout_attempts WHERE id=$1)", id).Scan(&used); err != nil {
		return nil, err
	}
	if used {
		return nil, conflictText("That approval ID is already in use")
	}
	project := str(current["project"])
	var stage, health object
	if action == "shadow" {
		// Normalize rates before hashing, including exponent and trailing-zero spellings.
		for _, k := range []string{"min_score", "max_error_rate"} {
			policy[k] = json.Number(formatFloat(releaseNumber(policy[k])))
		}
		if old != nil || b["endpoint"] == current["endpoint"] {
			return nil, conflictText("Choose a different candidate on a stable name")
		}
		base, err := s.evidence(current, project)
		if err != nil {
			return nil, err
		}
		p, err := readEndpoint(s.ctx, s.q, str(b["endpoint"]), false, false)
		if err != nil {
			return nil, err
		}
		candidate, err := s.evidence(object{"endpoint": b["endpoint"], "endpoint_digest": p.digest, "budget_digest": p.budgetDigest()}, project)
		if err != nil {
			return nil, err
		}
		for _, k := range []string{"policy_sha256", "source_sha256", "dataset_sha256", "metric", "total", "max_input_chars", "max_output_tokens", "reserve_usd"} {
			if base[k] != candidate[k] {
				return nil, conflictText("Both models need matching data, policy, limits and evaluation conditions")
			}
		}
		if candidate["artifact_sha256"] == base["artifact_sha256"] || releaseNumber(candidate["score"]) < max(releaseNumber(base["score"]), releaseNumber(policy["min_score"])) {
			return nil, conflictText("Candidate must match the baseline and meet the release minimum")
		}
		stage = object{"id": id, "stage_id": id, "percent": jsonInt(0), "baseline": base, "candidate": candidate, "policy": policy, "baseline_revision": current["revision"]}
	} else {
		if old == nil {
			return nil, conflictText("No active rollout")
		}
		for _, lane := range []string{"baseline", "candidate"} {
			if action == "rollback" && lane == "candidate" {
				break
			}
			pinned := obj(old[lane])
			fresh, err := s.evidence(pinned, project)
			if err != nil {
				return nil, err
			}
			if digest(fresh) != digest(pinned) {
				return nil, conflictText("Release evidence changed")
			}
		}
		if action == "advance" {
			var err error
			health, err = s.health(old)
			if err != nil {
				return nil, err
			}
			if reasons := health["blockers"].([]string); len(reasons) > 0 {
				return nil, conflictText(strings.Join(reasons, " · "))
			}
			if n := number(old["percent"]); n != 100 {
				next, ok := map[int]int64{0: 10, 10: 50, 50: 100}[n]
				if !ok {
					return nil, errIntegrity
				}
				stage = maps.Clone(old)
				stage["percent"], stage["stage_id"] = jsonInt(next), id
			}
		}
	}
	target := stage
	if target == nil {
		target = old
	}
	percent := number(target["percent"])
	if action == "rollback" {
		percent = 0
	}
	desired := object{"action": action, "reason": b["reason"], "name": current["name"], "stage": id, "percent": percent, "final": stage == nil, "baseline": target["baseline"], "candidate": target["candidate"], "policy": target["policy"], "enabled": current["enabled"]}
	var member any
	if s.member != "" {
		member = s.member
	}
	approval := digest([]any{s.schema, current["digest"], s.actor, member, desired})
	if !apply {
		return object{"approval_sha256": approval, "desired": desired, "health": health}, nil
	}
	if b["approval_sha256"] != approval {
		return nil, conflictText("This release differs from the reviewed plan")
	}
	return s.apply(current, b, target, stage, health, desired, member)
}

// Commit the event, current pointer and approval receipt under the same
// workspace lock used to re-evaluate the proposal and admit traffic.
func (s *aliasStore) apply(current, b, target, stage, health, desired object, member any) (object, error) {
	action := str(b["action"])
	id := str(desired["stage"])
	next := nextAlias(current, b["reason"], "rollout_"+action)
	if stage == nil {
		delete(next, "rollout")
	} else {
		next["rollout"] = stage
	}
	if desired["percent"] == 100 {
		bindAlias(next, obj(target["candidate"]))
	} else {
		bindAlias(next, obj(target["baseline"]))
	}
	if action == "rollback" {
		next["restored_revision"] = target["baseline_revision"]
	}
	if err := s.save(next); err != nil {
		return nil, err
	}
	outcome := object{"revision": next["revision"], "digest": next["digest"], "at": next["at"], "health": health}
	submitted := timestamp(time.Now())
	d, err := json.Marshal(desired)
	if err != nil {
		return nil, err
	}
	o, err := json.Marshal(outcome)
	if err != nil {
		return nil, err
	}
	_, err = s.q.Exec(s.ctx, `INSERT INTO rollout_attempts(id,name,actor,submitted_at,request_digest,base_digest,desired,status,outcome) VALUES($1,$2,$3,$4,$5,$6,$7,'applied',$8)`, id, current["name"], s.actor, submitted, digest([]any{current["name"], s.actor, member, b}), current["digest"], string(d), string(o))
	return object{"id": id, "status": "applied", "actor": s.actor, "submitted_at": submitted, "desired": desired, "outcome": outcome}, err
}
