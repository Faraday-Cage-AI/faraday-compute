package main

import (
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"strings"
	"testing"
)

const (
	runTwo   = "0a1b2c3d-0000-4000-8000-000000000002"
	runThree = "0a1b2c3d-0000-4000-8000-000000000003"
)

func TestCheckpointsAreComparedOnRecordedScores(t *testing.T) {
	r := newManagedRig(t, true)
	one, two, three := r.publish(runID), r.publish(runTwo), r.publish(runThree)
	base := "/v1/trained-models/" + one

	// Nothing scored: both sides are known but cannot be compared.
	got := r.must(200, "GET", base+"/compare/"+two, "", nil)
	reasons := got["reasons"].([]any)
	if got["difference"] != nil || obj(got["baseline"])["scores"] != nil || len(reasons) == 0 || reasons[0] != "missing_scores" {
		t.Fatalf("%v", got)
	}

	r.score(one, "a", "hello") // passes
	r.score(two, "a", "goodbye")
	r.score(three, "a", "hello")
	got = r.must(200, "GET", base+"/compare/"+two, "", nil)
	diff := obj(got["difference"])
	if len(got["reasons"].([]any)) != 0 || diff["accuracy_points"] != -100.0 || got["latest"] != false || got["checked_at"] == nil {
		t.Fatalf("%v", got)
	}
	baseline := obj(got["baseline"])
	candidate := obj(got["candidate"])
	if baseline["run_id"] != one || baseline["evaluation_run_id"] != one || baseline["gate_passed"] != true || obj(candidate["scores"])["passed"] != 0.0 ||
		candidate["gate_passed"] != false || baseline["receipt_verified"] != true || baseline["test_sha256"] != heldOut.TestSHA256 ||
		baseline["grader_sha256"] != candidate["grader_sha256"] || baseline["model_sha256"] == candidate["model_sha256"] {
		t.Fatalf("%v", got)
	}
	// Optional parts appear only when asked for.
	for _, key := range []string{"settings", "raw_order_minimum", "customer_compute"} {
		if _, there := baseline[key]; there {
			t.Errorf("%s was shown unasked", key)
		}
	}
	if _, there := diff["recorded_usd_per_correct"]; there {
		t.Errorf("a charge figure was shown unasked: %v", diff)
	}
	full := r.must(200, "GET", base+"/compare/"+two+"?include_settings=true&include_compute=1&include_charges=yes", "", nil)
	fb := obj(full["baseline"])
	if _, there := fb["settings"]; !there || fb["customer_compute"] != nil || len(obj(fb["scores"])) != 9 {
		t.Fatalf("%v", full)
	}
	if _, there := obj(full["difference"])["recorded_usd_per_correct"]; !there {
		t.Fatalf("%v", full)
	}

	// A newer evaluation is a recheck: it shows only on request.
	newer := r.score(two, "b", "hello")
	if got = r.must(200, "GET", base+"/compare/"+two, "", nil); obj(got["difference"])["accuracy_points"] != -100.0 {
		t.Fatalf("the original score changed: %v", got)
	}
	got = r.must(200, "GET", base+"/compare/"+two+"?latest=true", "", nil)
	candidate = obj(got["candidate"])
	if obj(got["difference"])["accuracy_points"] != 0.0 || candidate["has_recheck"] != true || candidate["evaluation_run_id"] != newer.ID || got["latest"] != true {
		t.Fatalf("%v", got)
	}

	// A table of candidates against one baseline, in request order.
	table := r.must(200, "GET", base+"/comparisons?candidate="+two+"&candidate="+three, "", nil)
	rows := table["rows"].([]any)
	if len(rows) != 2 || obj(obj(rows[0])["candidate"])["run_id"] != two || obj(obj(rows[1])["candidate"])["run_id"] != three || table["baseline"] == nil {
		t.Fatalf("%v", table)
	}

	// The base check names the identities and has no graded base to compare.
	check := r.must(200, "GET", base+"/compare/base", "", nil)
	if check["run_id"] != one || check["comparison"] != nil || check["test_sha256"] != heldOut.TestSHA256 || check["checkpoint_sha256"] == check["base_sha256"] {
		t.Fatalf("%v", check)
	}
	r.must(409, "GET", base+"/compare/"+two+"/matched", "", nil)
}

func TestCheckpointComparisonRefusesWhatItCannotRead(t *testing.T) {
	r := newManagedRig(t, true)
	one, two := r.publish(runID), r.publish(runTwo)
	base := "/v1/trained-models/" + one
	missing := "0a1b2c3d-0000-4000-8000-0000000000ff"
	r.must(404, "GET", base+"/compare/"+missing, "", nil)
	r.must(404, "GET", "/v1/trained-models/"+missing+"/compare/"+one, "", nil)
	r.must(404, "GET", base+"/comparisons?candidate="+two+"&candidate="+missing, "", nil)
	r.must(422, "GET", base+"/compare/"+one, "", nil)
	r.must(422, "GET", base+"/compare/nope", "", nil)
	r.must(422, "GET", "/v1/trained-models/nope/compare/"+one, "", nil)
	r.must(422, "GET", base+"/compare/"+two+"?latest=maybe", "", nil)
	r.must(422, "GET", base+"/comparisons?candidate="+two, "", nil)
	r.must(422, "GET", base+"/comparisons", "", nil)
	r.must(422, "GET", base+"/comparisons?candidate="+two+"&candidate="+two, "", nil)
	r.must(422, "GET", base+"/comparisons?candidate="+two+"&candidate="+one, "", nil)
	r.must(422, "GET", base+"/comparisons?candidate="+two+"&candidate=bad", "", nil)
	var many []string
	for range maxCandidates + 1 {
		many = append(many, "candidate="+two)
	}
	r.must(422, "GET", base+"/comparisons?"+strings.Join(many, "&"), "", nil)
	r.must(405, "POST", base+"/compare/"+two, "", nil)

	// A profile that is no longer saved blocks the comparison, as it does a download.
	r.write(func(q database.Queries) error {
		_, err := q.Exec(r.t.Context(), "DELETE FROM managed_profiles WHERE name='cluster'")
		return err
	})
	r.must(409, "GET", base+"/compare/"+two, "", nil)
	r.must(409, "GET", "/v1/trained-models/"+two+"/compare/"+one, "", nil)
}
