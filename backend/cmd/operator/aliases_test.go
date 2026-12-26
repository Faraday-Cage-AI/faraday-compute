package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/evaluation"
)

const aliasesPath = "/v1/inference/aliases"
const releasePath = aliasesPath + "/chat/rollout"

func aliasJSON(b object) string {
	raw, err := json.Marshal(b)
	if err != nil {
		panic(err)
	}
	return string(raw)
}
func aliasTarget(f *inferenceFixture, name string) object {
	ep := obj(f.call("GET", "/v1/inference/endpoints/"+name, "", 200))
	return object{"endpoint": name, "endpoint_digest": ep["digest"], "budget_digest": obj(ep["budget"])["digest"], "reason": "reviewed"}
}
func createAlias(f *inferenceFixture) object {
	b := aliasTarget(f, "ep")
	b["name"] = "chat"
	return obj(f.call("POST", aliasesPath, aliasJSON(b), 201))
}

func TestAliasChanges(t *testing.T) {
	f, up := readyFixture(t, okReply)
	f.register(t, up.URL, endpointOptions{name: "next", budget: "alpha"})
	current := createAlias(f)
	if current["revision"] != 1.0 || current["actor"] != "operator-token" || current["blocker"] != nil {
		t.Fatal(current)
	}
	if len(obj(f.call("GET", aliasesPath, "", 200))["items"].([]any)) != 1 {
		t.Fatal("missing alias")
	}
	path := aliasesPath + "/chat"
	change := aliasTarget(f, "next")
	change["expected_digest"] = current["digest"]
	change["budget_digest"] = hash("wrong")
	f.call("POST", path+"/promote", aliasJSON(change), 409)
	change["budget_digest"] = current["budget_digest"]
	raw := aliasJSON(change)
	results := make(chan int, 2)
	for range 2 {
		go func() {
			r := httptest.NewRequest("POST", path+"/promote", strings.NewReader(raw))
			r.Header.Set("Authorization", "Bearer "+f.token)
			r.Header.Set("Content-Type", "application/json")
			w := httptest.NewRecorder()
			f.a.ServeHTTP(w, r)
			results <- w.Code
		}()
	}
	first, second := <-results, <-results
	if min(first, second) != 200 || max(first, second) != 409 {
		t.Fatal(first, second)
	}
	promoted := obj(f.call("GET", path, "", 200))
	if promoted["endpoint"] != "next" || promoted["previous_digest"] != current["digest"] {
		t.Fatal(promoted)
	}
	pause := object{"expected_digest": promoted["digest"], "reason": "pause", "enabled": false}
	paused := obj(f.call("POST", path+"/state", aliasJSON(pause), 200))
	f.call("POST", path+"/state", aliasJSON(pause), 409)
	restored := obj(f.call("POST", path+"/rollback", aliasJSON(object{"expected_digest": paused["digest"], "reason": "restore", "to_revision": 1}), 200))
	if restored["enabled"] != false || restored["endpoint"] != "ep" || restored["restored_revision"] != 1.0 {
		t.Fatal(restored)
	}
	pause["expected_digest"], pause["enabled"] = restored["digest"], true
	f.call("POST", path+"/state", aliasJSON(pause), 200)
	events := obj(f.call("GET", path+"/events?after=1", "", 200))["items"].([]any)
	if len(events) != 4 {
		t.Fatal(events)
	}
	for i, action := range []string{"promoted", "paused", "rolled_back", "resumed"} {
		event := obj(events[i])
		if event["action"] != action || event["previous_digest"] != current["digest"] {
			t.Fatal(event)
		}
		current = event
	}
}

func reviewedEndpoint(t *testing.T, f *inferenceFixture, name string, n int) *fakeUpstream {
	t.Helper()
	up := newFake(t, func(w http.ResponseWriter, r *http.Request, body string) {
		if strings.Contains(body, "simulate failure") {
			w.WriteHeader(503)
			return
		}
		okReply(w, r, body)
	})
	artifact, run := fmt.Sprintf("%064x", n), fmt.Sprintf("%032x", n)
	f.register(t, up.URL, endpointOptions{name: name, budget: "alpha", edit: func(config string) string { return strings.Replace(config, "r1", artifact, 1) }})
	ctx := t.Context()
	rules := evaluation.Rules{Metric: evaluation.ExactMatch, MinScore: 0.9, TestSHA256: hash("held-out")}
	rep, err := evaluation.Evaluate(ctx, evaluation.Params{Model: name, Metric: rules.Metric, MinScore: rules.MinScore, MaxSamples: 10, MaxTokens: 32, RequestTimeoutSeconds: 10, BatchSize: 1}, []evaluation.Case{{ID: "one", Input: "hi", Expected: "hello"}}, rules.TestSHA256, func(context.Context, []evaluation.Request) ([][]byte, error) {
		return [][]byte{[]byte(completionReply("hello"))}, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	err = f.a.db.Write(ctx, "home", func(q database.Queries) error {
		if _, err := q.Exec(ctx, `INSERT INTO run_orders(id,request_key,plan_digest,plan,project,phase,deadline,finished_at) VALUES($1,$1,$2,$3,'proj','artifact_ready',now(),now())`, run, hash(run), aliasJSON(object{"binding": object{"dataset_sha256": hash("source")}})); err != nil {
			return err
		}
		if _, err := q.Exec(ctx, `INSERT INTO run_checkpoints(run_id,artifact_sha256,adapter_sha256,kind,files) VALUES($1,$2,$3,'lora','{}')`, run, artifact, hash(artifact)); err != nil {
			return err
		}
		e, _, err := evaluation.Record(ctx, q, run, "test", rules, rep, "tester")
		if err != nil {
			return err
		}
		_, _, err = evaluation.Promote(ctx, q, run, e.ID, rules, "tester")
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	return up
}

func TestAliasRelease(t *testing.T) {
	f := newInferenceFixture(t)
	f.fund(t, "alpha", "50", "0.5", 8)
	base := reviewedEndpoint(t, f, "ep", 1)
	candidate := reviewedEndpoint(t, f, "next", 2)
	current := createAlias(f)
	uuid := func(n int) string { return fmt.Sprintf("00000000-0000-0000-0000-%012x", n) }
	post := func(op string, b object, code int) object {
		t.Helper()
		return obj(f.call("POST", releasePath+"/"+op, aliasJSON(b), code))
	}
	traffic := func(n int, want string) {
		t.Helper()
		resp, raw := f.post(t, strings.Replace(chatBody, `"ep"`, `"chat"`, 1), map[string]string{"Idempotency-Key": uuid(n)})
		if resp.StatusCode != 200 || obj(decode(t, raw)["faraday"])["endpoint"] != want {
			t.Fatal(n, want, raw)
		}
	}
	for i, percent := range []int{0, 10, 50, 100, 0} {
		b := object{"id": uuid(i + 1), "action": "advance", "reason": "reviewed", "expected_digest": current["digest"]}
		if i == 0 {
			b["action"], b["endpoint"] = "shadow", "next"
			b["policy"] = object{"min_samples": 1, "min_score": 0.9, "max_error_rate": 0.5, "max_p95_ms": 10000, "max_service_p95_ms": 20000}
		}
		if i == 4 {
			b["action"] = "rollback"
		}
		plan := post("preview", b, 200)
		if obj(plan["desired"])["percent"] != float64(percent) {
			t.Fatal(plan)
		}
		b["approval_sha256"] = hash("unapproved")
		post("apply", b, 409)
		b["approval_sha256"] = plan["approval_sha256"]
		applied := post("apply", b, 200)
		post("apply", b, 409)
		previous := current
		current = obj(f.call("GET", aliasesPath+"/chat", "", 200))
		if current["digest"] != obj(applied["outcome"])["digest"] || current["previous_digest"] != previous["digest"] {
			t.Fatal(current)
		}
		events := obj(f.call("GET", aliasesPath+"/chat/events", "", 200))["items"].([]any)
		if len(events) != i+2 || obj(events[i+1])["digest"] != current["digest"] {
			t.Fatal(events)
		}
		status := obj(f.call("GET", releasePath, "", 200))
		if len(status["attempts"].([]any)) != i+1 {
			t.Fatal(status)
		}
		if i == 4 {
			traffic(12, "ep")
			if status["observed"] != nil || current["restored_revision"] != 1.0 {
				t.Fatal(status)
			}
			break
		}
		post("preview", object{"id": uuid(42), "expected_digest": current["digest"], "reason": "early", "action": "advance"}, 409)
		// Independent SHA-256 cohort vectors for rollout 1: 2→72, 23→6, 5→14, 3→69, 4→94.
		if i == 0 {
			traffic(2, "ep")
			check := object{"id": uuid(50), "expected_digest": current["digest"], "prompt": "hi", "expected": "hello", "max_tokens": 32}
			if post("shadow", check, 200)["passed"] != true {
				t.Fatal("shadow failed")
			}
			post("shadow", check, 409)
			check["id"], check["prompt"] = uuid(51), "simulate failure"
			post("shadow", check, 502)
		} else {
			n := []int{0, 23, 5, 4}[i]
			traffic(n, "next")
			if i == 1 {
				traffic(1, "ep")
			}
			if i == 2 {
				traffic(3, "ep")
			}
			grade := object{"request_id": uuid(n), "expected_digest": current["digest"], "passed": true}
			post("reviews", grade, 200)
			post("reviews", grade, 409)
		}
		status = obj(f.call("GET", releasePath, "", 200))
		if len(obj(status["health"])["blockers"].([]any)) != 0 {
			t.Fatal(status)
		}
	}
	if base.calls.Load() != 4 || candidate.calls.Load() != 5 {
		t.Fatal(base.calls.Load(), candidate.calls.Load())
	}
	receipt := obj(f.call("GET", releasePath+"?shadow_request_id="+uuid(50), "", 200))
	if obj(receipt["shadow_check"])["passed"] != true {
		t.Fatal(receipt)
	}
}

func TestAliasPermissions(t *testing.T) {
	f, up := readyFixture(t, okReply)
	if err := f.a.bootstrap(t.Context()); err != nil {
		t.Fatal(err)
	}
	child := str(obj(f.call("POST", "/v1/workspaces", `{"name":"Other"}`, 201))["id"])
	current := createAlias(f)
	f.call("GET", "/w/"+child+aliasesPath+"/chat", "", 404)
	target := aliasTarget(f, "ep")
	target["name"] = "chat"
	f.call("POST", "/w/"+child+aliasesPath, aliasJSON(target), 409)
	_, token := f.application(t, "3", "")
	state := aliasJSON(object{"enabled": false, "expected_digest": current["digest"], "reason": "test"})
	if resp, _ := f.postAs(t, token, aliasesPath+"/chat/state", state); resp.StatusCode != 403 {
		t.Fatal(resp.StatusCode)
	}
	f.call("POST", "/v1/inference/budgets", `{"name":"other","project":"other","max_usd":"5","reserve_per_request_usd":"0.5","max_concurrency":2,"approval_ref":"ticket"}`, 201)
	f.register(t, up.URL, endpointOptions{name: "foreign", budget: "other"})
	promote := aliasTarget(f, "foreign")
	promote["expected_digest"] = current["digest"]
	f.call("POST", aliasesPath+"/chat/promote", aliasJSON(promote), 409)
	f.call("POST", aliasesPath, "[]", 422)
	f.call("POST", aliasesPath+"/chat/state", `{}`, 422)
	f.a.company = &company{realm: "test", emails: []string{"op@example.com"}}
	for _, role := range []string{"viewer", "operator"} {
		r := httptest.NewRequest("POST", aliasesPath+"/chat/state", strings.NewReader(state))
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		f.a.aliasAPI(w, r, workspace{"home", "home", "demo"}, principal{role: role, email: "op@example.com", memberID: "removed", method: "cloudflare_access"})
		if w.Code != 403 {
			t.Fatal(w.Code, w.Body.String())
		}
	}
	if got := obj(f.call("GET", aliasesPath+"/chat", "", 200)); got["digest"] != current["digest"] {
		t.Fatal(got)
	}
}

func TestAliasSupersededApproval(t *testing.T) {
	f := newInferenceFixture(t)
	f.fund(t, "alpha", "50", "0.5", 8)
	reviewedEndpoint(t, f, "ep", 1)
	reviewedEndpoint(t, f, "next", 2)
	current := createAlias(f)
	proposal := object{"id": newUUID(), "expected_digest": current["digest"], "action": "shadow", "endpoint": "next", "reason": "tested", "policy": object{"min_samples": 1, "min_score": 0.9, "max_error_rate": 0, "max_p95_ms": 500}}
	preview := obj(f.call("POST", releasePath+"/preview", aliasJSON(proposal), 200))
	proposal["approval_sha256"] = preview["approval_sha256"]
	ctx := t.Context()
	err := f.a.db.Write(ctx, "home", func(q database.Queries) error {
		run := fmt.Sprintf("%032x", 2)
		status, err := evaluation.StatusOf(ctx, q, run)
		if err != nil {
			return err
		}
		rep := status.Latest.Report
		_, _, err = evaluation.Record(ctx, q, run, "newer", evaluation.Rules{TestSHA256: rep.DatasetSHA256, Metric: rep.Metric, MinScore: rep.MinScore}, rep, "tester")
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	f.call("POST", releasePath+"/apply", aliasJSON(proposal), 409)
	change := aliasTarget(f, "next")
	change["expected_digest"] = current["digest"]
	f.call("POST", aliasesPath+"/chat/promote", aliasJSON(change), 409)
	if got := obj(f.call("GET", releasePath, "", 200)); got["digest"] != current["digest"] || len(got["attempts"].([]any)) != 0 {
		t.Fatal(got)
	}
}

func TestAliasHealthRecheckedAtApply(t *testing.T) {
	f := newInferenceFixture(t)
	f.fund(t, "alpha", "50", "0.5", 8)
	reviewedEndpoint(t, f, "ep", 1)
	reviewedEndpoint(t, f, "next", 2)
	current := createAlias(f)
	proposal := object{"id": newUUID(), "expected_digest": current["digest"], "action": "shadow", "endpoint": "next", "reason": "tested", "policy": object{"min_samples": 1, "min_score": 0.9, "max_error_rate": 0, "max_p95_ms": 10000}}
	preview := func(b object) {
		plan := obj(f.call("POST", releasePath+"/preview", aliasJSON(b), 200))
		b["approval_sha256"] = plan["approval_sha256"]
	}
	preview(proposal)
	applied := obj(f.call("POST", releasePath+"/apply", aliasJSON(proposal), 200))
	version := obj(applied["outcome"])["digest"]
	check := func(expected string) {
		f.call("POST", releasePath+"/shadow", aliasJSON(object{"id": newUUID(), "expected_digest": version, "prompt": "hi", "expected": expected, "max_tokens": 32}), 200)
	}
	check("hello")
	advance := object{"id": newUUID(), "expected_digest": version, "action": "advance", "reason": "looks good"}
	preview(advance)
	check("wrong answer")
	f.call("POST", releasePath+"/apply", aliasJSON(advance), 409)
	f.call("POST", releasePath+"/preview", aliasJSON(object{"id": proposal["id"], "expected_digest": version, "action": "rollback", "reason": "replay"}), 409)
	// Losing the candidate must never prevent restoration of the healthy baseline.
	if err := f.a.db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), "UPDATE inference_endpoints SET enabled=0 WHERE name='next'")
		return err
	}); err != nil {
		t.Fatal(err)
	}
	rollback := object{"id": newUUID(), "expected_digest": version, "action": "rollback", "reason": "quality"}
	preview(rollback)
	f.call("POST", releasePath+"/apply", aliasJSON(rollback), 200)
	if got := obj(f.call("GET", releasePath, "", 200)); got["observed"] != nil || got["endpoint"] != "ep" || got["revision"] != 3.0 {
		t.Fatal(got)
	}
}
