package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/evaluation"
)

// These tests run against an isolated database and the simulated cluster. A
// real run is trained to a checkpoint, scored and promoted, then listed in the
// model inventory and shared. No provider, network or customer data is used.

const (
	targetSpace = "ws-aaaaaaaaaaaaaaaa"
	otherSpace  = "ws-bbbbbbbbbbbbbbbb"
	grantor     = "admin@example.com"
	memberID    = "member-admin-0001"
)

var heldOut = evaluation.Rules{TestSHA256: hash("held-out"), Metric: evaluation.ExactMatch, MinScore: 0.9}

func (r *managedRig) write(fn func(q database.Queries) error) {
	r.t.Helper()
	if err := r.a.db.Write(r.t.Context(), "home", fn); err != nil {
		r.t.Fatal(err)
	}
}

// publish trains a run to a checkpoint with the simulated cluster.
func (r *managedRig) publish(id string) string {
	r.t.Helper()
	var digest string
	if r.count("SELECT count(*) FROM managed_profiles") == 0 {
		digest = r.saveProfile("cluster", nil)
	} else {
		r.write(func(q database.Queries) error {
			return q.QueryRow(r.t.Context(), "SELECT digest FROM managed_profiles WHERE name='cluster'").Scan(&digest)
		})
	}
	body := r.body(id, nil)
	_, headers := r.review(digest, body)
	run := r.must(202, "POST", "/v1/managed-runs", body, headers)
	r.wait(str(run["id"]), "artifact_ready")
	return str(run["id"])
}

// score records an evaluation of the checkpoint. It passes when answers match.
func (r *managedRig) score(run, key string, answer string) evaluation.Evaluation {
	r.t.Helper()
	rep, err := evaluation.Evaluate(r.t.Context(), evaluation.Params{Model: "m", Metric: heldOut.Metric, MinScore: heldOut.MinScore, MaxSamples: 10, MaxTokens: 32, RequestTimeoutSeconds: 10, BatchSize: 1},
		[]evaluation.Case{{ID: "one", Input: "hi", Expected: "hello"}}, heldOut.TestSHA256,
		func(context.Context, []evaluation.Request) ([][]byte, error) {
			return [][]byte{[]byte(completionReply(answer))}, nil
		})
	if err != nil {
		r.t.Fatal(err)
	}
	var e evaluation.Evaluation
	r.write(func(q database.Queries) (err error) {
		e, _, err = evaluation.Record(r.t.Context(), q, run, key, heldOut, rep, "tester")
		return err
	})
	return e
}

func (r *managedRig) promote(run string, e evaluation.Evaluation) {
	r.t.Helper()
	r.write(func(q database.Queries) error {
		_, _, err := evaluation.Promote(r.t.Context(), q, run, e.ID, heldOut, "tester")
		return err
	})
}

// admins seeds the signed-in owner and the same person in two other workspaces.
func (r *managedRig) admins() principal {
	r.t.Helper()
	realm := r.a.directory().realm
	r.write(func(q database.Queries) error {
		ctx := r.t.Context()
		for _, space := range []string{targetSpace, otherSpace} {
			if _, err := q.Exec(ctx, "INSERT INTO control.workspaces(id,name,normalized) VALUES($1,$1,$1) ON CONFLICT DO NOTHING", space); err != nil {
				return err
			}
		}
		insert := func(space, email, id, role string) error {
			_, err := q.Exec(ctx, "INSERT INTO control.workspace_members(realm,space,email,id,role,status,expires,configured) VALUES($1,$2,$3,$4,$5,'active',NULL,0)", realm, space, email, id, role)
			return err
		}
		if err := insert("home", grantor, memberID, "admin"); err != nil {
			return err
		}
		return insert(targetSpace, grantor, "member-target-0001", "admin")
	})
	return principal{method: "cloudflare_access", email: grantor, role: "admin", memberID: memberID}
}

func (r *managedRig) grant(p principal, run string, body object) (int, object) {
	r.t.Helper()
	raw, _ := json.Marshal(body)
	req := httptest.NewRequest("POST", "/v1/managed-runs/"+run+"/shares", strings.NewReader(string(raw)))
	req.Header.Set("Content-Type", "application/json")
	return r.share(req, p)
}

func (r *managedRig) share(req *http.Request, p principal) (int, object) {
	r.t.Helper()
	w := httptest.NewRecorder()
	if !r.a.checkpointShares(w, req, r.ws, p) {
		r.t.Fatal("not taken")
	}
	var out any
	if w.Body.Len() > 0 {
		if err := json.Unmarshal(w.Body.Bytes(), &out); err != nil {
			r.t.Fatalf("%v: %s", err, w.Body)
		}
	}
	o, _ := out.(map[string]any)
	return w.Code, o
}

func newGrant(artifact string, change func(object)) object {
	b := object{
		"id": newUUID(), "artifact_sha256": artifact, "workspace": targetSpace, "permissions": []any{"inspect"},
		"expires_at": time.Now().Add(24 * time.Hour).Unix(),
	}
	if change != nil {
		change(b)
	}
	return b
}

func (r *managedRig) revoke(p principal, grant string) (int, object) {
	r.t.Helper()
	return r.share(httptest.NewRequest("DELETE", "/v1/checkpoint-grants/"+grant, nil), p)
}

func TestPublishedCheckpointIsReleasedOnlyOnItsNewestPassingEvaluation(t *testing.T) {
	r := newManagedRig(t, true)
	run := r.publish(runID)
	ctx := t.Context()
	state := func() (savedCheckpoint, error) {
		var c savedCheckpoint
		var err error
		r.write(func(q database.Queries) error { c, err = loadSavedCheckpoint(ctx, q, "demo", run); return nil })
		return c, err
	}

	c, err := state()
	if err != nil || c.releasable() || c.artifactSHA == "" || c.name != "claims-sft" || c.kind != "causal-lm" || !c.cleanupComplete {
		t.Fatalf("a checkpoint nobody scored must not be released: %+v %v", c, err)
	}
	// Passing is not promotion.
	pass := r.score(run, "first", "hello")
	if c, _ = state(); c.releasable() {
		t.Fatal("an evaluation that was not promoted released the checkpoint")
	}
	r.promote(run, pass)
	if c, _ = state(); !c.releasable() {
		t.Fatal("a promoted passing checkpoint must be released")
	}
	// A newer failure withdraws the release.
	r.score(run, "second", "goodbye")
	if c, _ = state(); c.releasable() {
		t.Fatal("a newer failing evaluation did not withdraw the release")
	}
	// Another workspace never sees the checkpoint at all.
	r.write(func(q database.Queries) error {
		_, err := loadSavedCheckpoint(ctx, q, "someone-else", run)
		if err == nil || !strings.Contains(err.Error(), notFound.Error()) {
			t.Errorf("cross-tenant read: %v", err)
		}
		return nil
	})
}

func TestTrainedModelsListsAndDescribesPublishedCheckpoints(t *testing.T) {
	r := newManagedRig(t, true)
	run := r.publish(runID)
	if list := r.must(200, "GET", "/v1/trained-models", "", nil); len(list["items"].([]any)) != 1 {
		t.Fatalf("%v", list)
	}
	item := r.must(200, "GET", "/v1/trained-models/"+run, "", nil)
	if item["id"] != run || item["name"] != "claims-sft" || item["released"] != false || item["evaluation"] != nil || obj(item["access"])["allowed"] != true {
		t.Fatalf("%v", item)
	}
	e := r.score(run, "k", "hello")
	r.promote(run, e)
	item = r.must(200, "GET", "/v1/trained-models/"+run, "", nil)
	if item["released"] != true || obj(item["evaluation"])["gate_passed"] != true || item["artifact_sha256"] == "" || item["metadata"] == nil {
		t.Fatalf("%v", item)
	}
	// Filters cut the list before it is paged.
	for query, want := range map[string]int{
		"evaluation=passed": 1, "evaluation=failed": 0, "evaluation=unscored": 0, "base_model=base": 1, "base_model=other": 0,
		"method=sft": 1, "method=dpo": 0, "kind=causal-lm": 1, "kind=reward-model": 0, "limit=1": 1, "query=claims": 1, "query=zzz": 0,
	} {
		if got := len(r.must(200, "GET", "/v1/trained-models?"+query, "", nil)["items"].([]any)); got != want {
			t.Errorf("%s: %d items, want %d", query, got, want)
		}
	}
	// Bad requests are refused and a missing or unknown model is not found.
	r.must(409, "GET", "/v1/trained-models?owner=mine", "", nil)
	r.must(422, "GET", "/v1/trained-models?limit=0", "", nil)
	r.must(422, "GET", "/v1/trained-models?kind=nope", "", nil)
	r.must(422, "GET", "/v1/trained-models?surprise=1", "", nil)
	r.must(422, "GET", "/v1/trained-models/not-an-id", "", nil)
	r.must(404, "GET", "/v1/trained-models/0a1b2c3d-0000-4000-8000-0000000000ff", "", nil)
	r.must(405, "POST", "/v1/trained-models", "", nil)
}

func TestCheckpointGrantsAreScopedAndRevocable(t *testing.T) {
	r := newManagedRig(t, true)
	p := r.admins()
	run := r.publish(runID)
	var artifact string
	r.write(func(q database.Queries) error {
		return q.QueryRow(r.t.Context(), "SELECT artifact_sha256 FROM run_checkpoints WHERE run_id=$1", run).Scan(&artifact)
	})
	grants := func() int { return r.count("SELECT count(*) FROM control.checkpoint_shares") }

	// Not scored: nothing is shared.
	if code, got := r.grant(p, run, newGrant(artifact, nil)); code != 409 || !strings.Contains(str(got["detail"]), notInspectable) || grants() != 0 {
		t.Fatalf("an unscored checkpoint was shared: %d %v", code, got)
	}
	r.promote(run, r.score(run, "k", "hello"))

	// Who may grant.
	if code, _ := r.grant(principal{method: "operator_token", role: "admin"}, run, newGrant(artifact, nil)); code != 403 {
		t.Fatalf("an operator token granted access: %d", code)
	}
	if code, _ := r.grant(principal{method: "cloudflare_access", email: grantor, role: "admin", memberID: "stranger"}, run, newGrant(artifact, nil)); code != 403 {
		t.Fatalf("a stranger granted access: %d", code)
	}
	// Recipient and request checks. A workspace the grantor does not administer is refused.
	if code, _ := r.grant(p, run, newGrant(artifact, func(b object) { b["workspace"] = otherSpace })); code != 403 {
		t.Fatalf("granted to a workspace the signer does not administer: %d", code)
	}
	for name, change := range map[string]func(object){
		"unknown permission": func(b object) { b["permissions"] = []any{"delete"} },
		"repeated":           func(b object) { b["permissions"] = []any{"inspect", "inspect"} },
		"allowance alone":    func(b object) { b["allowance_usd"] = "1.00" },
		"serve free":         func(b object) { b["permissions"] = []any{"serve"} },
		"home as target":     func(b object) { b["workspace"] = "home" },
		"extra field":        func(b object) { b["role"] = "admin" },
		"fractional expiry":  func(b object) { b["expires_at"] = 1.5 },
		"bad digest":         func(b object) { b["artifact_sha256"] = "abc" },
	} {
		if code, got := r.grant(p, run, newGrant(artifact, change)); code != 422 {
			t.Errorf("%s: %d %v", name, code, got)
		}
	}
	for name, change := range map[string]func(object){
		"changed artifact": func(b object) { b["artifact_sha256"] = strings.Repeat("0", 64) },
		"already expired":  func(b object) { b["expires_at"] = time.Now().Add(-time.Hour).Unix() },
		"over 30 days":     func(b object) { b["expires_at"] = time.Now().Add(31 * 24 * time.Hour).Unix() },
	} {
		if code, got := r.grant(p, run, newGrant(artifact, change)); code != 409 {
			t.Errorf("%s: %d %v", name, code, got)
		}
	}
	if code, _ := r.grant(p, "0a1b2c3d000040008000000000000999", newGrant(artifact, nil)); code != 409 {
		t.Fatalf("a missing run: %d", code)
	}
	// A grant that spends money needs a serving target this installation cannot offer yet.
	if code, _ := r.grant(p, run, newGrant(artifact, func(b object) { b["permissions"] = []any{"serve"}; b["allowance_usd"] = "1.00" })); code != 403 {
		t.Fatalf("an unfunded serving grant was made: %d", code)
	}
	if n := grants(); n != 0 {
		t.Fatalf("refused requests wrote %d grants", n)
	}

	// A valid grant, once. The same link ID cannot be reused.
	body := newGrant(artifact, nil)
	code, terms := r.grant(p, run, body)
	if code != 201 || terms["id"] != strings.ReplaceAll(str(body["id"]), "-", "") || terms["workspace"] != targetSpace || terms["allowance_usd"] != "0.000000" {
		t.Fatalf("%d %v", code, terms)
	}
	if code, _ := r.grant(p, run, body); code != 409 || grants() != 1 {
		t.Fatalf("a link ID was reused: %d", code)
	}
	id := strings.ReplaceAll(str(body["id"]), "-", "")
	if n := r.count("SELECT count(*) FROM control.checkpoint_share_events WHERE grant_id=$1 AND action='grant'", id); n != 1 {
		t.Fatalf("%d grant events", n)
	}
	// The owner sees it among the checkpoint's grants.
	list, _ := r.share(httptest.NewRequest("GET", "/v1/managed-runs/"+run+"/shares", nil), p)
	if list != 200 {
		t.Fatalf("listing shares: %d", list)
	}

	// A newer failing evaluation stops new grants for the same checkpoint.
	r.score(run, "worse", "no")
	if code, _ := r.grant(p, run, newGrant(artifact, nil)); code != 409 || grants() != 1 {
		t.Fatalf("a withdrawn checkpoint was shared: %d", code)
	}

	// Revoke: unknown and cross-tenant grants are refused, a real one is
	// withdrawn once, and repeating it changes nothing.
	if code, _ := r.revoke(p, "0a1b2c3d000040008000000000000999"); code != 403 {
		t.Fatalf("an unknown grant was revoked: %d", code)
	}
	if code, _ := r.revoke(principal{method: "cloudflare_access", email: grantor, role: "admin", memberID: "stranger"}, id); code != 403 {
		t.Fatalf("a stranger revoked a grant: %d", code)
	}
	if code, got := r.revoke(p, id); code != 200 || got["revoked"] != true {
		t.Fatalf("%d %v", code, got)
	}
	if code, _ := r.revoke(p, id); code != 200 {
		t.Fatalf("a repeat revoke: %d", code)
	}
	if n := r.count("SELECT count(*) FROM control.checkpoint_share_events WHERE grant_id=$1 AND action='revoke'", id); n != 1 {
		t.Fatalf("%d revoke events", n)
	}
	if n := r.count("SELECT count(*) FROM control.checkpoint_shares WHERE id=$1 AND revoked_at IS NOT NULL", id); n != 1 {
		t.Fatalf("the grant was not marked revoked")
	}
	// Another workspace's grant is invisible to this one.
	r.write(func(q database.Queries) error {
		_, err := q.Exec(r.t.Context(), "UPDATE control.checkpoint_shares SET tenant='someone-else' WHERE id=$1", id)
		return err
	})
	if code, _ := r.revoke(p, id); code != 403 {
		t.Fatalf("another tenant's grant was reachable: %d", code)
	}
}

func TestGrantExpiryFollowsTheClock(t *testing.T) {
	r := newManagedRig(t, true)
	p := r.admins()
	run := r.publish(runID)
	var artifact string
	r.write(func(q database.Queries) error {
		return q.QueryRow(r.t.Context(), "SELECT artifact_sha256 FROM run_checkpoints WHERE run_id=$1", run).Scan(&artifact)
	})
	r.promote(run, r.score(run, "k", "hello"))
	now := time.Unix(2_000_000_000, 0)
	old := shareClock
	shareClock = func() time.Time { return now }
	t.Cleanup(func() { shareClock = old })
	at := func(offset time.Duration) object {
		return newGrant(artifact, func(b object) { b["expires_at"] = now.Add(offset).Unix() })
	}
	for offset, want := range map[time.Duration]int{-time.Second: 409, 0: 409, time.Second: 201, 30 * 24 * time.Hour: 201, 30*24*time.Hour + time.Second: 409} {
		if code, got := r.grant(p, run, at(offset)); code != want {
			t.Errorf("expiry %v: %d %v, want %d", offset, code, got, want)
		}
	}
}
