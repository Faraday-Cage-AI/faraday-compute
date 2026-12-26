package main

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"reflect"
	"strings"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// budgetAPI is an operator over a migrated database, called with its token.
func budgetAPI(t *testing.T) (*api, func(method, path, body string, status int) any) {
	t.Helper()
	a, call, _ := budgetFixture(t)
	return a, call
}

// budgetFixture also returns the disposable database's URL for Python to share.
func budgetFixture(t *testing.T) (*api, func(method, path, body string, status int) any, string) {
	t.Helper()
	raw := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if raw == "" {
		t.Skip("requires disposable Postgres")
	}
	ctx := t.Context()
	admin, err := pgx.Connect(ctx, raw)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { admin.Close(context.Background()) })
	name := "far74_" + randomID(8)
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+name); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if _, err := admin.Exec(context.Background(), "DROP DATABASE "+name+" WITH (FORCE)"); err != nil {
			t.Error(err)
		}
	})
	u, err := url.Parse(raw)
	if err != nil {
		t.Fatal(err)
	}
	u.Path = "/" + name
	query := u.Query()
	query.Del("dbname")
	u.RawQuery = query.Encode()
	cmd := exec.CommandContext(ctx, "python3", "../../internal/database/fixture.py", "upgrade")
	cmd.Env = append(os.Environ(), "FIXTURE_DATABASE_URL="+u.String())
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("migrate: %v %s", err, out)
	}
	db, err := database.Open(ctx, u.String(), 8)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	token := randomID(32)
	a := &api{db: db, rootSchema: "home", tenant: "demo", token: token}
	call := func(method, path, body string, status int) any {
		t.Helper()
		r := httptest.NewRequest(method, path, strings.NewReader(body))
		r.Header.Set("Authorization", "Bearer "+token)
		if body != "" {
			r.Header.Set("Content-Type", "application/json")
		}
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		if w.Code != status {
			t.Fatalf("%s %s got %d want %d: %s", method, path, w.Code, status, w.Body.String())
		}
		var v any
		if err := json.Unmarshal(w.Body.Bytes(), &v); err != nil {
			t.Fatalf("%s %s: %v: %s", method, path, err, w.Body.String())
		}
		return v
	}
	return a, call, u.String()
}

func TestBudgetValidationMatchesPython(t *testing.T) {
	raw, err := os.ReadFile("testdata/budget_validation.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases map[string][]struct {
		Body   string `json:"body"`
		Detail any    `json:"detail"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	a, _ := budgetAPI(t)
	routes := map[string][2]string{
		"create": {"POST", "/v1/inference/budgets"},
		"charge": {"POST", "/v1/inference/requests/00000000-0000-4000-8000-000000000001/charge"},
		"state":  {"POST", "/v1/inference/budgets/none/state"},
		"policy": {"POST", "/v1/workspace-budget"},
	}
	total := 0
	for key, list := range cases {
		route := routes[key]
		for _, c := range list {
			total++
			r := httptest.NewRequest(route[0], route[1], strings.NewReader(c.Body))
			r.Header.Set("Content-Type", "application/json")
			w := httptest.NewRecorder()
			r.Header.Set("Authorization", "Bearer "+a.token)
			a.ServeHTTP(w, r)
			if c.Detail == nil {
				if w.Code == 422 {
					t.Errorf("%s %s: refused as invalid: %s", key, c.Body, w.Body.String())
				}
				continue
			}
			var got struct{ Detail any }
			if err := json.Unmarshal(w.Body.Bytes(), &got); err != nil || w.Code != 422 || !reflect.DeepEqual(got.Detail, c.Detail) {
				want, _ := json.Marshal(c.Detail)
				t.Errorf("%s %s:\n got  %d %s\n want 422 %s", key, c.Body, w.Code, w.Body.String(), want)
			}
		}
	}
	if total < 70 {
		t.Fatalf("only %d cases", total)
	}
}

func TestBudgetRoutes(t *testing.T) {
	a, call := budgetAPI(t)
	ctx := t.Context()
	create := `{"name":"alpha","project":"proj","max_usd":"5.00","reserve_per_request_usd":1.5,"max_concurrency":2,"approval_ref":"ticket"}`
	made := call("POST", "/v1/inference/budgets", create, 201).(map[string]any)
	if made["available_usd"] != "5.000000" || made["can_dispatch"] != true || obj(made["config"])["max_usd"] != "5.00" || obj(made["config"])["reserve_per_request_usd"] != "1.5" {
		t.Fatalf("created %v", made)
	}
	call("POST", "/v1/inference/budgets", create, 409)
	if list := call("GET", "/v1/inference/budgets", "", 200).([]any); len(list) != 1 {
		t.Fatalf("list %v", list)
	}
	call("GET", "/v1/inference/budgets/alpha", "", 200)
	call("GET", "/v1/inference/budgets/missing", "", 404)
	call("DELETE", "/v1/inference/budgets/alpha", "", 405)
	call("GET", "/v1/inference/budgets/alpha/events?after=abc", "", 422)
	call("GET", "/v1/inference/budgets/alpha/events?after=-1", "", 422)

	// A request holds money: reserve through the ledger, as the inference path will.
	const id = "11111111-1111-4111-8111-111111111111"
	if err := budgetLedger.Write(ctx, a.db, "home", func(q database.Queries) error {
		if err := budgetLedger.Bind(ctx, q, "ep", "alpha"); err != nil {
			return err
		}
		b, err := budgetLedger.ForEndpoint(ctx, q, "ep")
		if err != nil {
			return err
		}
		if _, err := budgetLedger.Reserve(ctx, q, b, []string{id}); err != nil {
			return err
		}
		body := `{"id":"` + id + `","endpoint":"ep","status":"pending","started_at":"2026-12-01T00:00:00+00:00"}`
		_, err = q.Exec(ctx, "INSERT INTO inference_requests(id,endpoint,status,body) VALUES ($1,'ep','pending',$2)", id, body)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	if held := obj(call("GET", "/v1/inference/budgets/alpha", "", 200)); held["held_usd"] != "1.500000" || held["pending"] != json.Number("1") && held["pending"] != float64(1) {
		t.Fatalf("held %v", held)
	}
	charge := `{"charge_usd":"0.75","evidence_ref":"invoice 7","expected_revision":0}`
	call("POST", "/v1/inference/requests/"+id+"/charge", charge, 409) // still pending
	if err := a.db.Write(ctx, "home", func(q database.Queries) error {
		_, err := q.Exec(ctx, "UPDATE inference_requests SET status='failed', body=jsonb_set(body::jsonb,'{status}','\"failed\"')::text WHERE id=$1", id)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	held := obj(call("GET", "/v1/inference/budgets/alpha/holds", "", 200))
	if items := held["items"].([]any); len(items) != 1 || obj(obj(items[0])["budget"])["held_usd"] != "1.500000" {
		t.Fatalf("holds %v", held)
	}
	settled := obj(call("POST", "/v1/inference/requests/"+id+"/charge", charge, 200))
	if reservation := obj(settled["budget"]); settled["id"] != id || reservation["recorded_charge_usd"] != "0.750000" || reservation["held_usd"] != "0.000000" {
		t.Fatalf("settled %v", settled)
	}
	// A repeat of the same settlement is refused and changes nothing.
	call("POST", "/v1/inference/requests/"+id+"/charge", charge, 409)
	call("POST", "/v1/inference/requests/22222222-2222-4222-8222-222222222222/charge", charge, 404)
	call("POST", "/v1/inference/requests/not-a-uuid/charge", charge, 422)
	after := obj(call("GET", "/v1/inference/budgets/alpha", "", 200))
	if after["recorded_charges_usd"] != "0.750000" || after["held_usd"] != "0.000000" || after["available_usd"] != "4.250000" {
		t.Fatalf("after %v", after)
	}
	events := call("GET", "/v1/inference/budgets/alpha/events", "", 200).([]any)
	var actions []string
	for _, e := range events {
		actions = append(actions, obj(e)["action"].(string))
	}
	if got := strings.Join(actions, ","); got != "created,endpoint_bound,reserved,charge_reconciled" {
		t.Fatalf("events %s", got)
	}
	if rest := call("GET", "/v1/inference/budgets/alpha/events?after="+budgetJSON(obj(events[1])["seq"]), "", 200).([]any); len(rest) != 2 {
		t.Fatalf("after cursor: %d", len(rest))
	}

	// Pausing and resuming.
	call("POST", "/v1/inference/budgets/alpha/state", `{"enabled":false,"reason":"review"}`, 200)
	if paused := obj(call("GET", "/v1/inference/budgets/alpha", "", 200)); paused["enabled"] != false || paused["can_dispatch"] != false {
		t.Fatalf("paused %v", paused)
	}
	call("POST", "/v1/inference/budgets/alpha/state", `{"enabled":true,"reason":"done"}`, 200)
	call("POST", "/v1/inference/budgets/missing/state", `{"enabled":true,"reason":"done"}`, 404)
}

func budgetJSON(v any) string {
	raw, _ := json.Marshal(v)
	return string(raw)
}

func TestWorkspaceBudgetRoutes(t *testing.T) {
	_, call := budgetAPI(t)
	empty := obj(call("GET", "/v1/workspace-budget", "", 200))
	if empty["revision"] != json.Number("0") && empty["revision"] != float64(0) || empty["held_usd"] != "0.000000" || empty["project_usage"] == nil {
		t.Fatalf("empty %v", empty)
	}
	call("GET", "/v1/workspace-budget?history=maybe", "", 422)
	call("GET", "/v1/workspace-budget/notice", "", 200)
	call("GET", "/v1/workspace-budget/preview", "", 422)
	call("GET", "/v1/workspace-budget/preview?reset_day=32", "", 422)
	preview := obj(call("GET", "/v1/workspace-budget/preview?reset_day=15&include_projects=true", "", 200))
	if preview["reset_day"] != float64(15) && preview["reset_day"] != json.Number("15") || preview["project_usage"] == nil {
		t.Fatalf("preview %v", preview)
	}
	policy := `{"limit_usd":"10","reset_day":1,"storage_reserve_usd":"1","projects":[{"project":"proj","limit_usd":"4"}],"expected_revision":0}`
	saved := obj(call("POST", "/v1/workspace-budget", policy, 200))
	if saved["available_usd"] != "9.000000" || saved["revision"] == nil || len(saved["history"].([]any)) != 1 {
		t.Fatalf("saved %v", saved)
	}
	conflict := obj(call("POST", "/v1/workspace-budget", policy, 409))
	if !strings.Contains(conflict["detail"].(string), "This budget changed") {
		t.Fatalf("conflict %v", conflict)
	}
	call("POST", "/v1/workspace-budget", strings.Replace(policy, `"expected_revision":0`, `"expected_revision":1,"expected_profile_sha256":"`+strings.Repeat("a", 64)+`"`, 1), 409)
	if again := obj(call("GET", "/v1/workspace-budget?history=true", "", 200)); len(again["history"].([]any)) != 1 || len(again["projects"].([]any)) != 1 {
		t.Fatalf("read %v", again)
	}
	if alert := obj(call("GET", "/v1/workspace-budget/notice", "", 200)); alert["alert"] != nil {
		t.Fatalf("alert %v", alert)
	}
}

func TestBudgetAdminRoles(t *testing.T) {
	for p, want := range map[principal]bool{
		{method: "operator_token"}:            true,
		{method: "company", role: "admin"}:    true,
		{method: "company", role: "operator"}: false,
		{method: "company", role: "viewer"}:   false,
		{method: "inference_credential"}:      false,
	} {
		if budgetAdmin(p) != want {
			t.Errorf("%+v: %v", p, !want)
		}
	}
}
