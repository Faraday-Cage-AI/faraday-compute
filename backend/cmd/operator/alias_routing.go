package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"strings"
	"time"
)

func releaseLane(stage object, id string, shadow bool) (string, error) {
	percent := number(stage["percent"])
	if _, ok := stage["percent"].(json.Number); !ok || str(stage["stage_id"]) == "" {
		return "", errIntegrity
	}
	if shadow {
		if percent != 0 {
			return "", conflictText("Start a shadow stage first")
		}
		return "shadow", nil
	}
	switch percent {
	case 0, 10, 50, 100:
	default:
		return "", errIntegrity
	}
	// Hash the stable rollout UUID, not the changing stage ID, so cohorts nest.
	pair, err := hex.DecodeString(strings.ReplaceAll(str(stage["id"])+id, "-", ""))
	if err != nil || len(pair) != 32 {
		return "", errIntegrity
	}
	sum := sha256.Sum256(pair)
	if binary.BigEndian.Uint64(sum[:8])%100 < uint64(percent) {
		return "candidate", nil
	}
	return "baseline", nil
}

func (b *aliasBinding) selectTarget(id, expected string) (string, error) {
	if !b.rollout {
		if expected != "" {
			return "", conflictText("Start a shadow stage first")
		}
		return b.endpoint, nil
	}
	stage := obj(obj(canonical(b.body))["rollout"])
	lane, err := releaseLane(stage, id, expected != "")
	if err != nil {
		return "", err
	}
	b.lane, b.stage, b.expected = lane, str(stage["stage_id"]), expected
	if lane == "shadow" {
		lane = "candidate"
	}
	b.selected = obj(stage[lane])
	if !nameShape.MatchString(str(b.selected["endpoint"])) {
		return "", errIntegrity
	}
	return str(b.selected["endpoint"]), nil
}

func (a *api) shadowCheck(w http.ResponseWriter, r *http.Request, ws workspace, p principal, name string, b object) {
	started := time.Now()
	if p.method != "operator_token" && p.role != "admin" && p.role != "operator" {
		reject(w, 403, "Operator access required")
		return
	}
	raw, err := json.Marshal(object{"model": name, "messages": []object{{"role": "user", "content": b["prompt"]}}, "max_tokens": b["max_tokens"]})
	if err != nil {
		reject(w, 422, "Invalid shadow request")
		return
	}
	tree, err := looseJSON(raw)
	if err != nil {
		reject(w, 422, "Invalid shadow request")
		return
	}
	req, errs := parseChatRequest(tree)
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	call := &chatCall{req: req, id: str(b["id"]), expectedAlias: str(b["expected_digest"]), shadowExpected: str(b["expected"]), p: p}
	out, _, err := a.completeOnce(r.Context(), ws, call, nil, started)
	inferenceResult(w, 200, out, err)
}

func (s *aliasStore) verifyLane(b *aliasBinding, p *endpointProfile) error {
	if p.budget == nil || p.budget.Config.Project != b.project || p.cfg.Name != b.selected["endpoint"] || p.digest != b.selected["endpoint_digest"] || p.budgetDigest() != b.selected["budget_digest"] {
		return conflictText("The reviewed destination changed")
	}
	evidence, err := s.checkpoint(p, true)
	if err != nil {
		return err
	}
	if digest(evidence) != digest(b.selected) {
		return conflictText("Release evidence changed")
	}
	return nil
}

func (r *admitted) verifyAlias(s *aliasStore, p *endpointProfile) error {
	if r.alias.lane == "shadow" {
		if err := r.a.aliasAuthority(s.ctx, s.q, r.ws, r.p); err != nil {
			return err
		}
	}
	if r.alias.rollout {
		return s.verifyLane(r.alias, p)
	}
	if p.budget == nil || p.digest != r.alias.endpointDigest || p.budgetDigest() != r.alias.budgetDigest || p.budget.Config.Project != r.alias.project {
		return errIntegrity
	}
	_, err := s.checkpoint(p, false)
	return err
}
