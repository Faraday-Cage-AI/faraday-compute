package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// FAR-91: capability builds and exports, load tests, decision policies and
// scorecards. Python (testdata/learning_parity.py) runs against the same
// disposable database, so each assertion compares Go with the contract it
// replaces. No provider is called.

type learningFixture struct {
	t    *testing.T
	a    *api
	url  string
	call func(method, path, body string, status int) any
}

func newLearningFixture(t *testing.T) *learningFixture {
	t.Helper()
	a, call, url := budgetFixture(t)
	probe := exec.Command("python3", "-c", "import pydantic, psycopg")
	if err := probe.Run(); err != nil {
		t.Skip("requires the Python environment on PATH")
	}
	return &learningFixture{t, a, url, call}
}

// python runs the parity helper against a workspace schema and decodes JSON with exact numbers.
func (f *learningFixture) python(schema string, args ...string) any {
	f.t.Helper()
	cmd := exec.Command("python3", append([]string{"testdata/learning_parity.py", f.url, schema}, args...)...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		f.t.Fatalf("python %v: %v\n%s", args[:1], err, stderr.String())
	}
	return exactJSON(f.t, out)
}

func exactJSON(t *testing.T, raw []byte) any {
	t.Helper()
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		t.Fatalf("%v: %s", err, raw)
	}
	return v
}

// send is one request with the operator token; the body keeps exact numbers.
func (f *learningFixture) send(method, path, body string, status int) (any, http.Header, []byte) {
	f.t.Helper()
	r := httptest.NewRequest(method, path, strings.NewReader(body))
	r.Header.Set("Authorization", "Bearer "+f.a.token)
	if body != "" {
		r.Header.Set("Content-Type", "application/json")
	}
	w := httptest.NewRecorder()
	f.a.ServeHTTP(w, r)
	if w.Code != status {
		f.t.Fatalf("%s %s got %d want %d: %s", method, path, w.Code, status, w.Body.String())
	}
	raw := w.Body.Bytes()
	if strings.HasPrefix(w.Header().Get("Content-Type"), "application/json") {
		return exactJSON(f.t, raw), w.Header(), raw
	}
	return nil, w.Header(), raw
}

func (f *learningFixture) json(method, path, body string, status int) any {
	v, _, _ := f.send(method, path, body, status)
	return v
}

func sameJSON(t *testing.T, label string, got, want any) {
	t.Helper()
	g, err := canonicalJSON(got)
	if err != nil {
		t.Fatal(err)
	}
	w, err := canonicalJSON(want)
	if err != nil {
		t.Fatal(err)
	}
	if g != w {
		t.Fatalf("%s differs\n go: %s\n py: %s", label, g, w)
	}
}

func correctionBody(scope, key, input string) string {
	return fmt.Sprintf(`{"scope":%s,"workflow":"intake","lesson_key":"%s","input":%q,"original_output":"old %s","corrected_output":"new %s — çñ","lesson":"Use the reviewed wording for %s.","reason":"Customer escalation","source_ref":"ticket-7","submitted_by":"agent@example.com"}`, scope, key, input, input, input, key)
}

// approved creates and approves a correction through Go.
func (f *learningFixture) approved(body string) (string, string) {
	f.t.Helper()
	made := obj(f.json("POST", "/v1/learning/corrections", body, 201))
	id, digest := str(made["id"]), str(made["digest"])
	f.json("POST", "/v1/learning/corrections/"+id+"/review", fmt.Sprintf(`{"digest":"%s","reviewer":"reviewer@example.com"}`, digest), 200)
	return id, digest
}

func TestExportAssetsMatchSource(t *testing.T) {
	for file, embedded := range map[string]string{"../../../src/faraday_compute/portable_runtime.py": exportRuntime, "../../../LICENSE": exportLicense} {
		want, err := os.ReadFile(file)
		if err != nil {
			t.Fatal(err)
		}
		if string(want) != embedded {
			t.Errorf("export asset for %s drifted; copy it into export_assets/", filepath.Base(file))
		}
	}
}

func TestLearningCreationValidationMatchesPython(t *testing.T) {
	f := newLearningFixture(t)
	model := func(target string, edit func(object)) object {
		m := object{"target": target, "model": "m-" + target, "model_revision": "r1", "category": "open_base",
			"input_usd_per_million": 1.5, "output_usd_per_million": 3}
		if edit != nil {
			edit(m)
		}
		return m
	}
	policy := func(edit func(object)) object {
		p := object{"name": "q4-review", "price_date": "2026-12-01", "price_source": "vendor pages", "monthly_tasks": 1000,
			"models": []any{model("a", nil), model("b", nil)}, "assumptions_reviewed": true}
		if edit != nil {
			edit(p)
		}
		return p
	}
	raw := func(s string) json.RawMessage { return json.RawMessage(s) }
	weird := []any{nil, "x", "", 0, 1, -1, 1.5, true, false, []any{}, object{}, "5", " 5 ", "1_0", "inf", "nan",
		raw("1e999"), raw("2e0"), raw("0.0"), raw("-0.0"), raw("1e-7"), raw("100000000000000000000"), 1e12, 1e12 + 1, 745, 11, 1025}
	bodies := map[string][]string{"policy": {}, "capability": {}, "scorecard": {}, "correction": {}, "review": {}, "activation": {}, "deactivation": {}, "context": {}}
	add := func(kind string, v any) {
		b, err := json.Marshal(v)
		if err != nil {
			t.Fatal(err)
		}
		bodies[kind] = append(bodies[kind], string(b))
	}
	add("policy", policy(nil))
	add("policy", policy(func(p object) {
		p["min_score"], p["min_samples"], p["min_confidence_lower_bound"] = 0.75, 12, 0.4
		p["max_p95_ms"], p["max_usd_per_success"] = 900, 0.5
		p["models"] = []any{model("b", func(m object) {
			m["category"], m["gpu_hourly_usd"], m["gpu_count"] = "tuned_model", 2.5, 2
			m["provisioned_hours_per_month"], m["productive_hours_per_month"] = 700, 500
			m["training_usd"], m["amortization_tasks"], m["retry_factor"] = 1000, 50000, 1.2
			m["review_minutes_baseline"], m["review_minutes_with_lessons"], m["reviewer_hourly_usd"] = 3, 1.5, 60
			m["other_monthly_usd"], m["scoring_usd_per_attempt"] = 20, 0.001
		}), model("a", nil), model("c", func(m object) { m["category"] = "frontier_api" })}
	}))
	for _, field := range []string{"name", "price_date", "price_source", "monthly_tasks", "min_score", "min_samples",
		"min_confidence_lower_bound", "max_p95_ms", "max_usd_per_success", "models", "assumptions_reviewed", "extra"} {
		add("policy", policy(func(p object) { delete(p, field) }))
		for _, v := range weird {
			add("policy", policy(func(p object) { p[field] = v }))
		}
	}
	for _, field := range append(slices.Clone(economicsFields), "extra") {
		add("policy", policy(func(p object) { p["models"] = []any{model("a", func(m object) { delete(m, field) }), model("b", nil)} }))
		for _, v := range weird {
			add("policy", policy(func(p object) { p["models"] = []any{model("a", func(m object) { m[field] = v }), model("b", nil)} }))
		}
	}
	for _, d := range []string{"2026-12-01T00:00:00", "2026-12-01T00:00:00Z", "2026-12-01 00:00:00", "2026-12-01T01:00:00", "2026-02-30", "2026-1-1",
		"20261201", " 2026-12-01 ", "0000-01-01", "9999-12-31", "2026-12-01T00:00:00+02:00", "26-12-01"} {
		add("policy", policy(func(p object) { p["price_date"] = d }))
	}
	for _, d := range []any{raw("0"), raw("86400"), raw("86401"), raw("1.5"), raw("1767225600000"), raw("-86400"), raw("1e20")} {
		add("policy", policy(func(p object) { p["price_date"] = d }))
	}
	for _, list := range [][]any{{}, {model("a", nil)}, {model("a", nil), model("a", nil)}, {1, 2}, {nil, "x"},
		{model("a", nil), model("b", nil), model("c", nil), model("d", nil), model("e", nil), model("f", nil)},
		{model("a", func(m object) { m["productive_hours_per_month"] = 5 }), model("b", nil)},
		{model("a", func(m object) { m["gpu_hourly_usd"] = 1 }), model("b", nil)},
		{model("a", func(m object) { m["provisioned_hours_per_month"] = 5 }), model("b", nil)},
		{model("a", func(m object) { m["target"] = "A" }), model("b", nil)}} {
		add("policy", policy(func(p object) { p["models"] = list }))
	}
	// Malformed JSON is reported by the shared body reader, which has its own FastAPI fixtures.
	for _, b := range []string{"null", "[]", "5", `"x"`, "{}"} {
		bodies["policy"] = append(bodies["policy"], b)
		bodies["capability"] = append(bodies["capability"], b)
		bodies["scorecard"] = append(bodies["scorecard"], b)
		for _, kind := range []string{"correction", "review", "activation", "deactivation", "context"} {
			bodies[kind] = append(bodies[kind], b)
		}
	}
	capability := func(edit func(object)) object {
		c := object{"name": "intake-rules", "workflow": "intake", "correction_ids": []any{"aa", "bb"}}
		if edit != nil {
			edit(c)
		}
		return c
	}
	add("capability", capability(nil))
	for _, field := range []string{"name", "workflow", "correction_ids", "extra"} {
		add("capability", capability(func(c object) { delete(c, field) }))
		for _, v := range []any{nil, "x", "", "Bad Name", 1, true, []any{}, object{}, []any{1}, []any{nil}, []any{"a", "a"}, []any{" a ", "a"}, []any{""}, " ok-name "} {
			add("capability", capability(func(c object) { c[field] = v }))
		}
	}
	many := make([]any, 201)
	for i := range many {
		many[i] = fmt.Sprint("id", i)
	}
	add("capability", capability(func(c object) { c["correction_ids"] = many }))
	add("capability", capability(func(c object) { c["correction_ids"] = many[:200] }))
	for _, v := range []any{nil, "x", "", 1, []any{}, object{}, true, " r "} {
		add("scorecard", object{"report_id": v, "policy_id": "p"})
		add("scorecard", object{"report_id": "r", "policy_id": v})
	}
	add("scorecard", object{"report_id": "r", "policy_id": "p"})
	add("scorecard", object{"report_id": "r"})
	add("scorecard", object{"policy_id": "p"})
	add("scorecard", object{"report_id": "r", "policy_id": "p", "extra": 1})
	digest := strings.Repeat("a", 64)
	bases := map[string]object{
		"correction": {"scope": object{"region": "eu"}, "workflow": "intake", "lesson_key": "tone", "input": "in", "original_output": "a",
			"corrected_output": "b", "lesson": "l", "reason": "r", "source_ref": "s", "submitted_by": "me"},
		"review":       {"digest": digest, "reviewer": "r", "decision": "reject", "note": "n"},
		"activation":   {"digest": digest, "report_id": "x", "reviewer": "r"},
		"deactivation": {"digest": digest, "reviewer": "r", "reason": "why"},
		"context":      {"scope": object{"region": "eu"}, "name": "rules", "workflow": "intake"},
	}
	scopes := []any{nil, "x", object{}, []any{}, object{"Region": "eu"}, object{"region": ""}, object{"region": " "}, object{"region": "*"}, object{"region": 1},
		object{"region": strings.Repeat("x", 161)}, object{"region": strings.Repeat("é", 160)}, object{"1a": "x"}, object{"a-b": "x"}, object{" a ": " b "},
		object{"a": "b", "c": nil}, object{strings.Repeat("k", 65): "x"}, object{"k": "x\u00a0"}}
	for i := 0; i < 21; i++ {
		scopes = append(scopes, func() object {
			o := object{}
			for j := 0; j <= i; j++ {
				o[fmt.Sprint("k", j)] = "v"
			}
			return o
		}())
	}
	for kind, base := range bases {
		clone := func(edit func(object)) object {
			c := object{}
			for k, v := range base {
				c[k] = v
			}
			if edit != nil {
				edit(c)
			}
			return c
		}
		add(kind, clone(nil))
		for field := range base {
			add(kind, clone(func(c object) { delete(c, field) }))
			values := weird
			if field == "scope" {
				values = scopes
			}
			for _, v := range append(slices.Clone(values), strings.Repeat("a", 2001), strings.Repeat("a", 32001), " "+digest+" ", strings.ToUpper(digest), "approve", " reject ", "maybe") {
				add(kind, clone(func(c object) { c[field] = v }))
			}
		}
		add(kind, clone(func(c object) { c["extra"] = 1 }))
	}
	add("correction", func() object {
		c := object{}
		for k, v := range bases["correction"] {
			c[k] = v
		}
		c["corrected_output"] = " a "
		return c
	}())
	delete(bases["review"], "decision")
	add("review", bases["review"])
	delete(bases["review"], "note")
	add("review", bases["review"])
	routes := map[string]string{"policy": "/v1/decisions/policies", "capability": "/v1/learning/capabilities", "scorecard": "/v1/decisions/scorecards",
		"correction": "/v1/learning/corrections", "review": "/v1/learning/corrections/x/review", "activation": "/v1/learning/capabilities/x/activate",
		"deactivation": "/v1/learning/capabilities/x/deactivate", "context": "/v1/learning/context"}
	total := 0
	for kind, list := range bodies {
		verdicts, _ := f.python("home", "validate", kind, mustMarshal(list)).([]any)
		if len(verdicts) != len(list) {
			t.Fatalf("%s: python judged %d of %d bodies", kind, len(verdicts), len(list))
		}
		for i, body := range list {
			total++
			want := obj(verdicts[i])
			r := httptest.NewRequest("POST", routes[kind], strings.NewReader(body))
			r.Header.Set("Authorization", "Bearer "+f.a.token)
			r.Header.Set("Content-Type", "application/json")
			w := httptest.NewRecorder()
			f.a.ServeHTTP(w, r)
			label := kind + " " + body
			if len(label) > 300 {
				label = label[:150] + " … " + label[len(label)-150:]
			}
			if want["ok"] != true {
				if w.Code != 422 {
					t.Errorf("%s: got %d, python refuses it: %s", label, w.Code, w.Body.String())
					continue
				}
				got := obj(exactJSON(t, w.Body.Bytes()))
				if g, _ := canonicalJSON(got["detail"]); g != mustCanonical(want["detail"]) {
					t.Errorf("%s\n go: %s\n py: %s", label, g, mustCanonical(want["detail"]))
				}
				continue
			}
			if kind != "policy" {
				// Valid shape; the records it names may not exist.
				if w.Code == 422 {
					t.Errorf("%s: refused as invalid: %s", label, w.Body.String())
				}
				continue
			}
			if w.Code != 201 {
				t.Errorf("%s: got %d, python accepts it: %s", label, w.Code, w.Body.String())
				continue
			}
			got := obj(exactJSON(t, w.Body.Bytes()))
			if got["id"] != want["id"] || mustCanonical(got["content"]) != mustCanonical(want["content"]) {
				t.Errorf("%s\n go: %v\n py: %v", label, got["content"], want["content"])
			}
		}
	}
	t.Logf("compared %d request bodies with Python", total)
}

func mustMarshal(v any) string {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return string(b)
}

func mustCanonical(v any) string {
	s, err := canonicalJSON(v)
	if err != nil {
		panic(err)
	}
	return s
}

func TestPolicyIsContentAddressedAndStored(t *testing.T) {
	f := newLearningFixture(t)
	body := `{"name":"q4","price_date":"2026-12-01","price_source":"vendor","monthly_tasks":"1000","models":[{"target":"b","model":"m","model_revision":"r","category":"open_base","input_usd_per_million":1,"output_usd_per_million":2},{"target":"a","model":"m","model_revision":"r","category":"frontier_api","input_usd_per_million":"3","output_usd_per_million":4}],"assumptions_reviewed":true}`
	first := obj(f.json("POST", "/v1/decisions/policies", body, 201))
	again := obj(f.json("POST", "/v1/decisions/policies", strings.Replace(body, `"1000"`, "1000", 1), 201))
	if first["id"] != again["id"] || first["created_at"] != again["created_at"] {
		t.Fatalf("an identical policy minted a second record: %v %v", first, again)
	}
	content := obj(first["content"])
	if models := content["models"].([]any); obj(models[0])["target"] != "a" || obj(models[0])["retry_factor"] != json.Number("1.0") {
		t.Fatalf("models are sorted by target and floats keep Python's text: %v", content)
	}
	got := obj(f.json("GET", "/v1/decisions/policies/"+str(first["id"]), "", 200))
	sameJSON(t, "stored policy", got, first)
	if list := f.json("GET", "/v1/decisions/policies", "", 200).([]any); len(list) != 1 {
		t.Fatal(list)
	}
	f.json("POST", "/v1/decisions/policies/"+str(first["id"]), body, 405)
	f.json("GET", "/v1/decisions/policies/"+strings.Repeat("0", 64), "", 404)
	// A tampered record fails its integrity check.
	if err := f.a.db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `UPDATE decision_records SET body=replace(body,'q4','q5')`)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	f.json("GET", "/v1/decisions/policies/"+str(first["id"]), "", 409)
	f.json("GET", "/v1/decisions/policies", "", 409)
}
