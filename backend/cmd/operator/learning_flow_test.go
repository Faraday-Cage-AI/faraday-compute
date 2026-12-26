package main

import (
	"archive/zip"
	"bytes"
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"fmt"
	"io"
	mathrand "math/rand"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/golang-jwt/jwt/v5"
)

func summaryOf(passed, total int, latency float64, edit func(object)) object {
	score := 0.0
	if total > 0 {
		score = float64(passed) / float64(total)
	}
	s := object{"score": score, "passed": passed, "total": total, "errors": 0, "critical_failures": 0,
		"slices":     object{"general": object{"score": score}, "billing": object{"score": score}},
		"latency_ms": object{"p50": latency / 2, "p95": latency}, "tokens": object{"prompt": 40000, "completion": 9000},
		"usage_complete": true}
	if edit != nil {
		edit(s)
	}
	return s
}

func reportOf(policyDigest, capabilityDigest string, edit func(object)) object {
	target := func(name string, passed int, latency float64) object {
		return object{"model": "m-" + name, "model_revision": "r1", "new_failures": []any{},
			"baseline": summaryOf(passed-2, 40, latency, nil), "with_lessons": summaryOf(passed, 40, latency, nil)}
	}
	r := object{"kind": "paired", "transport": "http", "evidence_kind": "customer", "evaluation_split": "test",
		"decision_policy_digest": policyDigest, "capability_digest": capabilityDigest, "gate_passed": true,
		"coverage": object{"gate_reasons": []any{}},
		"targets":  object{"a": target("a", 38, 310.5), "b": target("b", 37, 180)}}
	if edit != nil {
		edit(r)
	}
	return r
}

func policyOf(edit func(object)) object {
	model := func(name, category string, in, out float64) object {
		return object{"target": name, "model": "m-" + name, "model_revision": "r1", "category": category,
			"input_usd_per_million": in, "output_usd_per_million": out}
	}
	p := object{"name": "q4", "price_date": "2026-12-01", "price_source": "vendor pages", "monthly_tasks": 20000,
		"min_score": 0.8, "min_samples": 30, "models": []any{model("a", "frontier_api", 3, 15), model("b", "open_base", 0.2, 0.6)},
		"assumptions_reviewed": true}
	if edit != nil {
		edit(p)
	}
	return p
}

// seedCapability builds a draft capability through Go and returns its record.
func (f *learningFixture) seedCapability(name string) object {
	f.t.Helper()
	first, _ := f.approved(correctionBody(`{"region":"eu"}`, "tone", "Hello  World"))
	second, _ := f.approved(correctionBody(`{"region":"us"}`, "tone", "Hello world"))
	return obj(f.json("POST", "/v1/learning/capabilities", fmt.Sprintf(`{"name":"%s","workflow":"intake","correction_ids":["%s","%s"]}`, name, second, first), 201))
}

func TestScorecardsMatchPython(t *testing.T) {
	f := newLearningFixture(t)
	capability := f.seedCapability("rules")
	rng := mathrand.New(mathrand.NewSource(91))
	type variant struct {
		label  string
		policy object
		edit   func(object)
	}
	var variants []variant
	add := func(label string, policy func(object), report func(object)) {
		variants = append(variants, variant{label, policyOf(policy), report})
	}
	add("baseline", nil, nil)
	add("synthetic fixture on a development split", nil, func(r object) {
		r["transport"], r["evidence_kind"], r["evaluation_split"] = "fixture", "synthetic", "development"
	})
	add("policy bound after the fact", nil, func(r object) { r["decision_policy_digest"] = strings.Repeat("0", 64) })
	add("no policy digest at all", nil, func(r object) { delete(r, "decision_policy_digest") })
	add("no split recorded", nil, func(r object) { delete(r, "evaluation_split") })
	add("request errors", nil, func(r object) { obj(obj(r["targets"])["a"])["with_lessons"].(object)["errors"] = 2 })
	add("critical failure", nil, func(r object) { obj(obj(r["targets"])["b"])["baseline"].(object)["critical_failures"] = 1 })
	add("weak slice", nil, func(r object) {
		obj(obj(obj(obj(r["targets"])["a"])["baseline"])["slices"])["billing"] = object{"score": 0.1}
	})
	add("new failures", nil, func(r object) { obj(obj(r["targets"])["a"])["new_failures"] = []any{"case-1"} })
	add("coverage gate", nil, func(r object) { r["coverage"] = object{"gate_reasons": []any{"thin_scope", "no_negatives"}} })
	add("revision mismatch", nil, func(r object) { obj(obj(r["targets"])["b"])["model_revision"] = "other" })
	add("usage unknown", nil, func(r object) { obj(obj(r["targets"])["a"])["baseline"].(object)["usage_complete"] = false })
	add("usage unknown, free tokens", func(p object) {
		for _, m := range p["models"].([]any) {
			obj(m)["input_usd_per_million"], obj(m)["output_usd_per_million"] = 0, 0
		}
	}, func(r object) {
		for _, target := range obj(r["targets"]) {
			obj(target)["baseline"].(object)["usage_complete"] = false
		}
	})
	add("zero passes", nil, func(r object) { obj(obj(r["targets"])["a"])["baseline"] = summaryOf(0, 40, 100, nil) })
	add("all pass", nil, func(r object) {
		obj(obj(r["targets"])["a"])["baseline"] = summaryOf(40, 40, 100, nil)
		obj(obj(r["targets"])["b"])["baseline"] = summaryOf(40, 40, 100, nil)
	})
	add("below minimum samples", func(p object) { p["min_samples"] = 41 }, nil)
	add("confidence floor", func(p object) { p["min_confidence_lower_bound"] = 0.95 }, nil)
	add("tiny cost ceiling", func(p object) { p["max_usd_per_success"] = 0.0000001 }, nil)
	add("tiny latency ceiling", func(p object) { p["max_p95_ms"] = 1 }, nil)
	add("loose ceilings", func(p object) { p["max_usd_per_success"], p["max_p95_ms"] = 10, 100000 }, nil)
	add("provisioned GPU", func(p object) {
		m := obj(p["models"].([]any)[1])
		m["category"], m["gpu_hourly_usd"], m["gpu_count"] = "tuned_model", 2.75, 3
		m["provisioned_hours_per_month"], m["productive_hours_per_month"] = 720, 301.5
		m["training_usd"], m["amortization_tasks"], m["retry_factor"] = 4321.5, 123456, 1.15
		m["review_minutes_baseline"], m["review_minutes_with_lessons"], m["reviewer_hourly_usd"] = 2.5, 0.75, 42
		m["scoring_usd_per_attempt"], m["other_monthly_usd"] = 0.003, 77.7
	}, nil)
	add("identical models tie", func(p object) {
		for _, m := range p["models"].([]any) {
			obj(m)["input_usd_per_million"], obj(m)["output_usd_per_million"] = 1, 1
		}
	}, func(r object) {
		for _, arm := range []string{"baseline", "with_lessons"} {
			obj(obj(r["targets"])["b"])[arm] = obj(obj(r["targets"])["a"])[arm]
		}
	})
	add("target set differs", func(p object) { obj(p["models"].([]any)[1])["target"] = "c" }, nil)
	add("model identity differs", func(p object) { obj(p["models"].([]any)[0])["model"] = "other" }, nil)
	add("empty evaluation", nil, func(r object) { obj(obj(r["targets"])["a"])["baseline"] = summaryOf(0, 0, 0, nil) })
	add("missing arm", nil, func(r object) { delete(obj(obj(r["targets"])["a"]), "baseline") })
	add("missing coverage", nil, func(r object) { delete(r, "coverage") })
	add("missing transport", nil, func(r object) { delete(r, "transport") })
	for i := 0; i < 160; i++ {
		total := 1 + rng.Intn(400)
		pass := func() int { return rng.Intn(total + 1) }
		in, out := rng.Float64()*20, rng.Float64()*80
		latency := 10 + rng.Float64()*3000
		prompt, completion := rng.Intn(5_000_000), rng.Intn(900_000)
		retry := 1 + rng.Float64()*2
		hours, count := rng.Float64()*744, rng.Intn(9)
		add(fmt.Sprintf("random %d", i), func(p object) {
			p["min_score"], p["min_samples"], p["monthly_tasks"] = rng.Float64()*0.6, 1+rng.Intn(20), 1+rng.Intn(500000)
			for j, m := range p["models"].([]any) {
				obj(m)["input_usd_per_million"], obj(m)["output_usd_per_million"] = in+float64(j), out/float64(j+1)
				obj(m)["retry_factor"], obj(m)["gpu_count"] = retry, count
				obj(m)["provisioned_hours_per_month"] = hours
				obj(m)["productive_hours_per_month"] = hours * rng.Float64()
				obj(m)["gpu_hourly_usd"] = float64(count) * 0.37
				obj(m)["training_usd"], obj(m)["amortization_tasks"] = rng.Float64()*10000, 1+rng.Intn(100000)
				obj(m)["review_minutes_baseline"], obj(m)["reviewer_hourly_usd"] = rng.Float64()*5, rng.Float64()*90
				obj(m)["other_monthly_usd"], obj(m)["scoring_usd_per_attempt"] = rng.Float64()*100, rng.Float64()/100
			}
			if count == 0 {
				for _, m := range p["models"].([]any) {
					obj(m)["provisioned_hours_per_month"], obj(m)["productive_hours_per_month"], obj(m)["gpu_hourly_usd"] = 0, 0, 0
				}
			}
		}, func(r object) {
			for _, target := range obj(r["targets"]) {
				for _, arm := range []string{"baseline", "with_lessons"} {
					s := summaryOf(pass(), total, latency+rng.Float64()*50, func(s object) {
						s["tokens"] = object{"prompt": prompt, "completion": completion}
					})
					obj(target)[arm] = s
				}
			}
		})
	}
	// Policies first: a report must carry the digest of the policy it is judged by.
	type job struct {
		variant
		policyRecord object
		report       object
	}
	jobs := make([]job, len(variants))
	for i, v := range variants {
		_, _, raw := f.send("POST", "/v1/decisions/policies", mustMarshal(v.policy), 201)
		record := obj(exactJSON(t, raw))
		jobs[i] = job{v, record, reportOf(str(record["digest"]), str(capability["digest"]), v.edit)}
	}
	save := make([]any, len(jobs))
	for i, j := range jobs {
		save[i] = object{"capability_id": capability["id"], "report": j.report}
	}
	saved := f.python("home", "reports", mustMarshal(save)).([]any)
	cases := make([]any, len(jobs))
	for i, j := range jobs {
		cases[i] = object{"report": saved[i], "policy": j.policy}
	}
	want := f.python("home", "score", mustMarshal(cases)).([]any)
	counts := map[string]int{}
	for i, j := range jobs {
		verdict := obj(want[i])
		body := fmt.Sprintf(`{"report_id":"%s","policy_id":"%s"}`, str(obj(saved[i])["id"]), str(j.policyRecord["id"]))
		status := int(number(verdict["status"]))
		_, _, raw := f.send("POST", "/v1/decisions/scorecards", body, status)
		counts[fmt.Sprint(status)]++
		got := obj(exactJSON(t, raw))
		switch status {
		case 201:
			if got["id"] != verdict["id"] {
				t.Errorf("%s: scorecard id %v, python %v\n go: %s\n py: %s", j.label, got["id"], verdict["id"], mustCanonical(got["content"]), mustCanonical(verdict["content"]))
				continue
			}
			sameJSON(t, j.label, got["content"], verdict["content"])
		case 422:
			if got["detail"] != verdict["detail"] {
				t.Errorf("%s: detail %v, python %v", j.label, got["detail"], verdict["detail"])
			}
		}
	}
	if counts["201"] < 150 || counts["404"] == 0 || counts["422"] < 3 {
		t.Fatalf("the variants should cover successes and both error kinds: %v", counts)
	}
	// A saved scorecard is listed, readable and not mutated by a repeat request.
	first := obj(want[0])
	again := obj(f.json("POST", "/v1/decisions/scorecards", fmt.Sprintf(`{"report_id":"%s","policy_id":"%s"}`, str(obj(saved[0])["id"]), str(jobs[0].policyRecord["id"])), 201))
	got := obj(f.json("GET", "/v1/decisions/scorecards/"+str(first["id"]), "", 200))
	sameJSON(t, "repeat scorecard", again, got)
	if list := f.json("GET", "/v1/decisions/scorecards", "", 200).([]any); len(list) != counts["201"]-countDuplicates(want) {
		t.Fatalf("listed %d scorecards", len(list))
	}
	f.json("POST", "/v1/decisions/scorecards", `{"report_id":"nope","policy_id":"nope"}`, 404)
	f.json("POST", "/v1/decisions/scorecards", fmt.Sprintf(`{"report_id":"%s","policy_id":"nope"}`, str(obj(saved[0])["id"])), 404)
	t.Logf("compared %d scorecards with Python: %v", len(jobs), counts)
}

func countDuplicates(results []any) int {
	seen, dup := map[string]bool{}, 0
	for _, r := range results {
		v := obj(r)
		if v["status"] != json.Number("201") {
			continue
		}
		if seen[str(v["id"])] {
			dup++
		}
		seen[str(v["id"])] = true
	}
	return dup
}

func TestCapabilityBuildMatchesPython(t *testing.T) {
	f := newLearningFixture(t)
	made := f.python("home", "corrections", mustMarshal([]any{
		object{"scope": object{"tier": "gold", "region": "eu"}, "workflow": "intake", "lesson_key": "refund", "input": "Refund policy?",
			"original_output": "30 days", "corrected_output": "45 days — ñ", "lesson": "Refunds take 45 days.", "reason": "Policy update",
			"source_ref": "doc-1", "submitted_by": "py@example.com"}})).([]any)
	python := str(obj(made[0])["id"])
	one, _ := f.approved(correctionBody(`{"region":"eu"}`, "tone", "Hello  World"))
	two, _ := f.approved(correctionBody(`{"region":"us"}`, "tone", "Different input"))
	body := func(name, workflow string, ids ...string) string {
		return fmt.Sprintf(`{"name":"%s","workflow":"%s","correction_ids":%s}`, name, workflow, mustMarshal(ids))
	}
	built := obj(f.json("POST", "/v1/learning/capabilities", body("rules", "intake", two, python, one), 201))
	if built["status"] != "draft" || len(built["id"].(string)) != 32 {
		t.Fatal(built)
	}
	content := obj(built["content"])
	if content["version"] != json.Number("1") || content["tenant"] != "demo" || content["schema_version"] != json.Number("1") {
		t.Fatal(content)
	}
	lessons := content["lessons"].([]any)
	if ids := []string{str(obj(lessons[0])["correction_id"]), str(obj(lessons[1])["correction_id"]), str(obj(lessons[2])["correction_id"])}; !slices.IsSorted(ids) || len(content["examples"].([]any)) != 3 {
		t.Fatalf("lessons follow sorted correction ids: %v", ids)
	}
	// Python verifies the stored record, so the digest and layout are its own.
	sameJSON(t, "capability as Python reads it", built, f.python("home", "capability", str(built["id"])))
	sameJSON(t, "capability read back", f.json("GET", "/v1/learning/capabilities/"+str(built["id"]), "", 200), built)
	if list := f.json("GET", "/v1/learning/capabilities", "", 200).([]any); len(list) != 1 {
		t.Fatal(list)
	}
	events := f.json("GET", "/v1/learning/events/"+str(built["id"]), "", 200).([]any)
	if len(events) != 1 || obj(events[0])["action"] != "capability_built" || obj(obj(events[0])["detail"])["digest"] != built["digest"] {
		t.Fatal(events)
	}
	// A later build is the next immutable version.
	next := obj(f.json("POST", "/v1/learning/capabilities", body("rules", "intake", one), 201))
	if obj(next["content"])["version"] != json.Number("2") {
		t.Fatal(next["content"])
	}
	sameJSON(t, "second version as Python reads it", next, f.python("home", "capability", str(next["id"])))
	// Refusals leave nothing behind.
	pending := obj(f.json("POST", "/v1/learning/corrections", correctionBody(`{"region":"ap"}`, "tone", "Another"), 201))
	rejected := obj(f.json("POST", "/v1/learning/corrections", correctionBody(`{"region":"in"}`, "tone", "Yet another"), 201))
	f.json("POST", "/v1/learning/corrections/"+str(rejected["id"])+"/review", fmt.Sprintf(`{"digest":"%s","reviewer":"r","decision":"reject"}`, str(rejected["digest"])), 200)
	other := obj(f.json("POST", "/v1/learning/corrections", strings.Replace(correctionBody(`{"region":"ca"}`, "tone", "Other flow"), `"intake"`, `"billing"`, 1), 201))
	f.json("POST", "/v1/learning/corrections/"+str(other["id"])+"/review", fmt.Sprintf(`{"digest":"%s","reviewer":"r"}`, str(other["digest"])), 200)
	sameInput, _ := f.approved(correctionBody(`{"region":"eu"}`, "style", "hello world"))
	overlap, _ := f.approved(correctionBody(`{"team":"x"}`, "tone", "Overlap input"))
	for label, c := range map[string]struct {
		body   string
		status int
	}{
		"unapproved":                   {body("a", "intake", str(pending["id"])), 409},
		"rejected":                     {body("a", "intake", str(rejected["id"])), 409},
		"unknown":                      {body("a", "intake", "0123"), 404},
		"another workflow":             {body("a", "intake", str(other["id"])), 409},
		"same scoped input":            {body("a", "intake", one, sameInput), 409},
		"overlapping lesson key":       {body("a", "intake", one, overlap), 409},
		"name moved to a new workflow": {body("rules", "billing", str(other["id"])), 409},
		"duplicate ids":                {body("a", "intake", one, one), 422},
	} {
		got, _, raw := f.send("POST", "/v1/learning/capabilities", c.body, c.status)
		if c.status == 404 && got == nil {
			t.Errorf("%s: %s", label, raw)
		}
	}
	if list := f.json("GET", "/v1/learning/capabilities", "", 200).([]any); len(list) != 2 {
		t.Fatalf("a refused build stored a record: %d", len(list))
	}
	// Viewers and credentials never reach it, and the method is checked.
	f.json("PUT", "/v1/learning/capabilities", "{}", 405)
	f.json("POST", "/v1/learning/capabilities/"+str(built["id"]), "{}", 405)
}

func TestCapabilityExportMatchesPython(t *testing.T) {
	f := newLearningFixture(t)
	built := f.seedCapability("rules")
	id := str(built["id"])
	_, header, raw := f.send("GET", "/v1/learning/capabilities/"+id+"/export", "", 200)
	if header.Get("Content-Type") != "application/zip" || header.Get("Content-Disposition") != `attachment; filename="`+id+`.zip"` || header.Get("Cache-Control") != "no-store" {
		t.Fatal(header)
	}
	archive, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]string{}
	var names []string
	for _, member := range archive.File {
		names = append(names, member.Name)
		if strings.ContainsAny(member.Name, `/\`) || strings.Contains(member.Name, "..") || member.FileInfo().IsDir() || member.Mode().Perm() != 0o600 || !member.Mode().IsRegular() {
			t.Errorf("unsafe archive member %q mode %v", member.Name, member.Mode())
		}
		reader, err := member.Open()
		if err != nil {
			t.Fatal(err)
		}
		data, _ := io.ReadAll(reader)
		reader.Close()
		got[member.Name] = string(data)
	}
	want := []string{"LICENSE", "README.md", "SHA256SUMS", "bundle.json", "dpo.jsonl", "regressions.jsonl", "runtime.py", "sft.jsonl"}
	if !slices.Equal(names, want) {
		t.Fatalf("archive members %v", names)
	}
	python := obj(f.python("home", "export", id))
	if len(python) != len(got) {
		t.Fatalf("python exports %d files", len(python))
	}
	for name, text := range python {
		if got[name] != text {
			t.Errorf("%s differs from Python's export\n go: %q\n py: %q", name, got[name], text)
		}
	}
	var bundle object
	if err := json.Unmarshal([]byte(got["bundle.json"]), &bundle); err != nil || bundle["digest"] != built["digest"] {
		t.Fatal(err, bundle["digest"])
	}
	// Each export is audited, and Python's own export added its record too.
	events := f.json("GET", "/v1/learning/events/"+id, "", 200).([]any)
	var exported int
	for _, e := range events {
		if obj(e)["action"] == "exported" && obj(obj(e)["detail"])["digest"] == built["digest"] {
			exported++
		}
	}
	if exported != 2 {
		t.Fatalf("%d export events in %v", exported, events)
	}
	f.json("GET", "/v1/learning/capabilities/nope/export", "", 404)
	f.json("POST", "/v1/learning/capabilities/"+id+"/export", "{}", 405)
	// A record that no longer matches its digest is neither served nor audited.
	if err := f.a.db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `UPDATE capabilities SET body=replace(body,'Hello','Hullo')`)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	f.json("GET", "/v1/learning/capabilities/"+id+"/export", "", 422)
	f.json("GET", "/v1/learning/capabilities/"+id+"/bundle", "", 422)
	if after := f.json("GET", "/v1/learning/events/"+id, "", 200).([]any); len(after) != len(events) {
		t.Fatal("a refused export was audited")
	}
}

func TestLoadTestsMatchPython(t *testing.T) {
	f := newLearningFixture(t)
	if list := f.json("GET", "/v1/learning/load-tests", "", 200).([]any); len(list) != 0 {
		t.Fatal(list)
	}
	capability := f.seedCapability("rules")
	ids := f.python("home", "load-seed", str(capability["id"])).([]any)
	list := f.json("GET", "/v1/learning/load-tests", "", 200).([]any)
	sameJSON(t, "load test list", list, f.python("home", "load-list"))
	if len(list) != len(ids) || obj(list[0])["id"] != ids[len(ids)-1] {
		t.Fatalf("newest run comes first: %v", list)
	}
	statuses := map[string]bool{}
	for _, id := range ids {
		got := obj(f.json("GET", "/v1/learning/load-tests/"+str(id), "", 200))
		sameJSON(t, "load test "+str(id), got, f.python("home", "load-get", str(id)))
		statuses[str(got["status"])] = true
	}
	if !statuses["completed"] || !statuses["incomplete"] || !statuses["deadline_reached"] {
		t.Fatalf("history should hold finished, interrupted and stopped runs: %v", statuses)
	}
	// The interrupted run shows its unrecorded batch without inventing timings.
	interrupted := obj(f.json("GET", "/v1/learning/load-tests/"+str(ids[1]), "", 200))
	batches := interrupted["batches"].([]any)
	if len(batches) != 1 || obj(batches[0])["complete"] != false || obj(batches[0])["elapsed_seconds"] != nil || obj(interrupted["summary"])["pending"] != json.Number("1") {
		t.Fatalf("%v", interrupted)
	}
	f.json("GET", "/v1/learning/load-tests/missing", "", 404)
	f.json("POST", "/v1/learning/load-tests", "{}", 405)
	f.json("DELETE", "/v1/learning/load-tests/"+str(ids[0]), "", 405)
	f.json("GET", "/v1/learning/load-tests/"+str(ids[0])+"/extra", "", 404)
	// The run belongs to its capability's audit trail.
	var started int
	for _, e := range f.json("GET", "/v1/learning/events/"+str(capability["id"]), "", 200).([]any) {
		if obj(e)["action"] == "load_started" {
			started++
		}
	}
	if started != len(ids) {
		t.Fatal(started)
	}
}

// companyFixture signs in through the same Access JWTs Studio uses.
func (f *learningFixture) company() func(who, method, path, body string, status int) (any, []byte) {
	t := f.t
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	c := &company{team: "test", audience: strings.Repeat("a", 64), origin: "https://studio.example.org", issuer: "https://test.cloudflareaccess.com",
		emails: []string{"admin@example.org"}, keys: map[string]*rsa.PublicKey{"test": &key.PublicKey}, refreshed: time.Now()}
	c.realm = hash(strings.Join([]string{c.team, c.audience, c.origin}, "\x00"))
	f.a.company = c
	if err := f.a.bootstrap(t.Context()); err != nil {
		t.Fatal(err)
	}
	return func(email, method, path, body string, status int) (any, []byte) {
		t.Helper()
		r := httptest.NewRequest(method, path, strings.NewReader(body))
		now := time.Now().Unix()
		token := jwt.NewWithClaims(jwt.SigningMethodRS256, jwt.MapClaims{"email": email, "type": "app", "sub": email, "iat": now - 1, "nbf": now - 1, "exp": now + 600, "iss": c.issuer, "aud": c.audience})
		token.Header["kid"] = "test"
		signed, err := token.SignedString(key)
		if err != nil {
			t.Fatal(err)
		}
		r.Header.Set("Cf-Access-Jwt-Assertion", signed)
		r.Header.Set("Origin", c.origin)
		r.Header.Set("X-Faraday-CSRF", "1")
		if body != "" {
			r.Header.Set("Content-Type", "application/json")
		}
		w := httptest.NewRecorder()
		f.a.ServeHTTP(w, r)
		if w.Code != status {
			t.Fatalf("%s %s as %s got %d want %d: %s", method, path, email, w.Code, status, w.Body.String())
		}
		if status == 403 && w.Header().Get("X-Faraday-Permission") != "role" {
			t.Fatalf("%s %s: refusal is not a role refusal", method, path)
		}
		if strings.HasPrefix(w.Header().Get("Content-Type"), "application/json") {
			return exactJSON(t, w.Body.Bytes()), w.Body.Bytes()
		}
		return nil, w.Body.Bytes()
	}
}

func TestLearningWorkspaceIsolationAndRoles(t *testing.T) {
	f := newLearningFixture(t)
	as := f.company()
	const admin, guest = "admin@example.org", "guest@example.org"
	created, _ := as(admin, "POST", "/v1/workspaces", `{"name":"Research"}`, 201)
	space := str(obj(created)["id"])
	invite, _ := as(admin, "POST", "/v1/workspaces/"+space+"/invitations", `{"email":"guest@example.org","role":"viewer"}`, 201)
	member := str(obj(invite)["id"])
	as(guest, "POST", "/v1/workspaces/"+space+"/invitations/"+member+"/accept", "", 200)
	home := f.seedCapability("rules")
	ids := f.python("home", "load-seed", str(home["id"])).([]any)
	policy := obj(f.json("POST", "/v1/decisions/policies", mustMarshal(policyOf(nil)), 201))
	child := "/w/" + space
	schema := strings.Replace(space, "-", "_", 1)
	// Nothing the home workspace holds is visible from the other one.
	for _, path := range []string{"/v1/learning/capabilities", "/v1/learning/load-tests", "/v1/decisions/policies", "/v1/decisions/scorecards", "/v1/learning/corrections"} {
		if list, _ := as(admin, "GET", child+path, "", 200); len(list.([]any)) != 0 {
			t.Fatalf("%s leaks across workspaces: %v", path, list)
		}
	}
	for _, path := range []string{"/v1/learning/capabilities/" + str(home["id"]), "/v1/learning/capabilities/" + str(home["id"]) + "/export",
		"/v1/learning/capabilities/" + str(home["id"]) + "/bundle", "/v1/learning/load-tests/" + str(ids[0]), "/v1/decisions/policies/" + str(policy["id"])} {
		as(admin, "GET", child+path, "", 404)
	}
	as(admin, "POST", child+"/v1/decisions/scorecards", fmt.Sprintf(`{"report_id":"x","policy_id":"%s"}`, str(policy["id"])), 404)
	// Records written in the other workspace stay there, under its own tenant schema.
	made, _ := as(admin, "POST", child+"/v1/decisions/policies", mustMarshal(policyOf(nil)), 201)
	if obj(made)["id"] == policy["id"] || obj(made)["digest"] != policy["digest"] {
		t.Fatal("the same assumptions have a different identity in each workspace's tenant")
	}
	if list := f.json("GET", "/v1/decisions/policies", "", 200).([]any); len(list) != 1 {
		t.Fatal("home changed")
	}
	var inChild int
	if err := f.a.db.Read(t.Context(), schema, func(q database.Queries) error {
		return q.QueryRow(t.Context(), "SELECT count(*) FROM decision_records").Scan(&inChild)
	}); err != nil || inChild != 1 {
		t.Fatal(err, inChild)
	}
	// A viewer reads and exports, as in Python, but cannot create anything.
	as(guest, "GET", child+"/v1/decisions/policies", "", 200)
	as(guest, "GET", child+"/v1/learning/load-tests", "", 200)
	as(guest, "POST", child+"/v1/decisions/policies", mustMarshal(policyOf(nil)), 403)
	as(guest, "POST", child+"/v1/decisions/scorecards", `{"report_id":"x","policy_id":"y"}`, 403)
	as(guest, "POST", child+"/v1/learning/capabilities", `{"name":"a","workflow":"b","correction_ids":["c"]}`, 403)
	as(admin, "PATCH", "/v1/workspaces/"+space+"/members/"+member, `{"role":"operator"}`, 200)
	as(guest, "POST", child+"/v1/decisions/policies", mustMarshal(policyOf(func(p object) { p["name"] = "second" })), 201)
	as(guest, "POST", child+"/v1/learning/capabilities", `{"name":"a","workflow":"b","correction_ids":["c"]}`, 404)
	// A trace credential or inference grant is not a workspace member.
	secret := str(obj(f.json("POST", "/v1/trace-credentials", `{"request_id":"00112233-4455-6677-8899-aabbccddeeff","name":"capture","capture":{"project":"demo","workflow":"demo","source_ref":"fixture","evidence_kind":"synthetic"}}`, 201))["token"])
	for _, c := range [][2]string{{"GET", "/v1/learning/load-tests"}, {"POST", "/v1/decisions/policies"}, {"GET", "/v1/learning/capabilities/x/export"}} {
		r := httptest.NewRequest(c[0], c[1], strings.NewReader(`{}`))
		r.Header.Set("Authorization", "Bearer "+secret)
		w := httptest.NewRecorder()
		f.a.ServeHTTP(w, r)
		if w.Code != 401 && w.Code != 403 {
			t.Errorf("%s %s with a trace credential: %d", c[0], c[1], w.Code)
		}
	}
}

// Every learning and decision operation in the route inventory has a Go test that
// calls it, or is recorded as retired with its callers removed.
func TestLearningRouteInventoryCoverage(t *testing.T) {
	covered := map[string]string{
		"GET /v1/decisions/policies":                                "TestPolicyIsContentAddressedAndStored",
		"POST /v1/decisions/policies":                               "TestLearningCreationValidationMatchesPython",
		"GET /v1/decisions/policies/{identifier}":                   "TestPolicyIsContentAddressedAndStored",
		"GET /v1/decisions/scorecards":                              "TestScorecardsMatchPython",
		"POST /v1/decisions/scorecards":                             "TestScorecardsMatchPython",
		"GET /v1/decisions/scorecards/{identifier}":                 "TestScorecardsMatchPython",
		"GET /v1/learning/capabilities":                             "TestCapabilityBuildMatchesPython",
		"POST /v1/learning/capabilities":                            "TestCapabilityBuildMatchesPython",
		"GET /v1/learning/capabilities/{capability_id}":             "TestCapabilityBuildMatchesPython",
		"POST /v1/learning/capabilities/{capability_id}/activate":   "TestLearningActivationLifecycle",
		"GET /v1/learning/capabilities/{capability_id}/bundle":      "TestCapabilityExportMatchesPython",
		"POST /v1/learning/capabilities/{capability_id}/deactivate": "TestLearningActivationLifecycle",
		"GET /v1/learning/capabilities/{capability_id}/export":      "TestCapabilityExportMatchesPython",
		"POST /v1/learning/capabilities/{capability_id}/preview":    "TestLearningActivationLifecycle",
		"POST /v1/learning/context":                                 "TestLearningActivationLifecycle",
		"GET /v1/learning/corrections":                              "TestLearningActivationLifecycle",
		"POST /v1/learning/corrections":                             "TestLearningActivationLifecycle",
		"GET /v1/learning/corrections/{correction_id}":              "TestLearningActivationLifecycle",
		"POST /v1/learning/corrections/{correction_id}/review":      "TestLearningActivationLifecycle",
		"GET /v1/learning/events/{resource_id}":                     "TestCapabilityBuildMatchesPython",
		"GET /v1/learning/load-tests":                               "TestLoadTestsMatchPython",
		"GET /v1/learning/load-tests/{run_id}":                      "TestLoadTestsMatchPython",
		"GET /v1/learning/reports":                                  "TestLearningActivationLifecycle",
		"GET /v1/learning/reports/{report_id}":                      "TestLearningActivationLifecycle",
	}
	raw, err := os.ReadFile("../../../docs/operator-inventory/routes.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Method   string `json:"method"`
		Path     string `json:"path"`
		Decision string `json:"decision"`
	}
	if err := json.Unmarshal(raw, &rows); err != nil {
		t.Fatal(err)
	}
	seen := map[string]bool{}
	for _, row := range rows {
		if !strings.HasPrefix(row.Path, "/v1/learning/") && !strings.HasPrefix(row.Path, "/v1/decisions/") {
			continue
		}
		key := row.Method + " " + row.Path
		seen[key] = true
		// A proposed retirement is not an approved one: the route stays served, and
		// tested, until the callers are removed and the retirement is signed off.
		if covered[key] == "" {
			t.Errorf("%s has no Go test", key)
		}
	}
	for key := range covered {
		if !seen[key] {
			t.Errorf("%s is covered but not in the inventory", key)
		}
	}
}

func TestLearningActivationLifecycle(t *testing.T) {
	f := newLearningFixture(t)
	v1 := f.seedCapability("rules")
	id, digest := str(v1["id"]), str(v1["digest"])
	corrections := f.json("GET", "/v1/learning/corrections", "", 200).([]any)
	if len(corrections) != 2 || obj(corrections[0])["status"] != "approved" {
		t.Fatal(corrections)
	}
	sameJSON(t, "correction", f.json("GET", "/v1/learning/corrections/"+str(obj(corrections[0])["id"]), "", 200), corrections[0])
	f.json("GET", "/v1/learning/corrections/nope", "", 404)
	review := fmt.Sprintf(`{"digest":"%s","reviewer":"r"}`, str(obj(corrections[0])["digest"]))
	f.json("POST", "/v1/learning/corrections/"+str(obj(corrections[0])["id"])+"/review", review, 409)
	if list := f.json("GET", "/v1/learning/reports", "", 200).([]any); len(list) != 0 {
		t.Fatal(list)
	}
	evidence := func(capability object, edit func(object)) any {
		r := object{"capability_digest": capability["digest"], "gate_passed": true, "transport": "http", "evidence_kind": "customer"}
		if edit != nil {
			edit(r)
		}
		return object{"capability_id": capability["id"], "report": r}
	}
	saved := f.python("home", "reports", mustMarshal([]any{
		evidence(v1, nil),
		evidence(v1, func(r object) { r["evidence_kind"] = "synthetic" }),
		evidence(v1, func(r object) { r["gate_passed"] = false }),
		evidence(v1, func(r object) { r["transport"] = "fixture" }),
	})).([]any)
	reports := f.json("GET", "/v1/learning/reports", "", 200).([]any)
	if len(reports) != 4 || obj(reports[0])["id"] != obj(saved[3])["id"] {
		t.Fatal(reports)
	}
	sameJSON(t, "report", f.json("GET", "/v1/learning/reports/"+str(obj(saved[0])["id"]), "", 200), saved[0])
	f.json("GET", "/v1/learning/reports/nope", "", 404)
	activate := func(capability, digest string, report any, status int) any {
		return f.json("POST", "/v1/learning/capabilities/"+capability+"/activate", fmt.Sprintf(`{"digest":"%s","report_id":"%s","reviewer":"boss@example.com"}`, digest, str(obj(report)["id"])), status)
	}
	activate(id, strings.Repeat("0", 64), saved[0], 409)
	activate(id, digest, saved[1], 409)
	activate(id, digest, saved[2], 409)
	activate(id, digest, saved[3], 409)
	activate(id, digest, object{"id": "missing"}, 404)
	f.json("POST", "/v1/learning/capabilities/"+id+"/activate", `{}`, 422)
	f.json("POST", "/v1/learning/context", `{"name":"rules","workflow":"intake","scope":{"region":"eu"}}`, 404)
	active := obj(activate(id, digest, saved[0], 200))
	if active["status"] != "active" {
		t.Fatal(active)
	}
	sameJSON(t, "activated capability as Python reads it", active, f.python("home", "capability", id))
	activate(id, digest, saved[0], 409)
	scope := object{"region": "eu"}
	context := f.json("POST", "/v1/learning/context", mustMarshal(object{"name": "rules", "workflow": "intake", "scope": scope}), 200)
	sameJSON(t, "context", context, f.python("home", "context", "rules", "intake", mustMarshal(scope)))
	if lessons := obj(context)["lessons"].([]any); len(lessons) != 1 {
		t.Fatal(context)
	}
	preview := obj(f.json("POST", "/v1/learning/capabilities/"+id+"/preview", `{"name":"rules","workflow":"intake","scope":{"region":"us"}}`, 200))
	if preview["status"] != "active" || preview["digest"] != digest || len(preview["lessons"].([]any)) != 1 {
		t.Fatal(preview)
	}
	f.json("POST", "/v1/learning/capabilities/"+id+"/preview", `{"name":"other","workflow":"intake","scope":{"region":"us"}}`, 422)
	f.json("POST", "/v1/learning/capabilities/"+id+"/preview", `{"name":"rules","workflow":"billing","scope":{"region":"us"}}`, 422)
	// A newer revision replaces it, and the old one cannot come back.
	one, _ := f.approved(correctionBody(`{"region":"ap"}`, "extra", "Third input"))
	v2 := obj(f.json("POST", "/v1/learning/capabilities", fmt.Sprintf(`{"name":"rules","workflow":"intake","correction_ids":["%s"]}`, one), 201))
	second := f.python("home", "reports", mustMarshal([]any{evidence(v2, nil)})).([]any)
	activate(str(v2["id"]), str(v2["digest"]), second[0], 200)
	if got := obj(f.json("GET", "/v1/learning/capabilities/"+id, "", 200)); got["status"] != "retired" {
		t.Fatal(got["status"])
	}
	activate(id, digest, saved[0], 409)
	retired := f.json("GET", "/v1/learning/events/"+id, "", 200).([]any)
	if last := obj(retired[len(retired)-1]); last["action"] != "retired" || obj(last["detail"])["replaced_by"] != v2["id"] {
		t.Fatal(retired)
	}
	current := f.json("POST", "/v1/learning/context", `{"name":"rules","workflow":"intake","scope":{"region":"ap"}}`, 200)
	sameJSON(t, "context after replacement", current, f.python("home", "context", "rules", "intake", `{"region":"ap"}`))
	// Only the current revision can be switched off, with its own digest.
	deactivate := func(capability, digest string, status int) any {
		return f.json("POST", "/v1/learning/capabilities/"+capability+"/deactivate", fmt.Sprintf(`{"digest":"%s","reviewer":"boss","reason":"rollback"}`, digest), status)
	}
	deactivate(id, digest, 409)
	deactivate(str(v2["id"]), digest, 409)
	if got := obj(deactivate(str(v2["id"]), str(v2["digest"]), 200)); got["status"] != "retired" {
		t.Fatal(got)
	}
	deactivate(str(v2["id"]), str(v2["digest"]), 409)
	f.json("POST", "/v1/learning/context", `{"name":"rules","workflow":"intake","scope":{"region":"ap"}}`, 404)
	f.json("POST", "/v1/learning/capabilities/"+id+"/deactivate", `{"digest":"x"}`, 422)
}
