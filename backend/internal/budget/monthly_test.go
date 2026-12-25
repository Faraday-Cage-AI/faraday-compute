package budget

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"reflect"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

var fixedNow = time.Date(2026, 12, 24, 15, 30, 0, 0, time.UTC)

func day(y int, m time.Month, d int) time.Time { return time.Date(y, m, d, 0, 0, 0, 0, time.UTC) }

func TestBoundaries(t *testing.T) {
	cases := []struct {
		day      int
		at, a, b time.Time
	}{
		{1, day(2026, 12, 24), day(2026, 12, 1), day(2027, 1, 1)},
		{15, day(2026, 12, 14), day(2026, 11, 15), day(2026, 12, 15)},
		{15, day(2026, 12, 15), day(2026, 12, 15), day(2027, 1, 15)},
		{31, day(2026, 2, 27), day(2026, 1, 31), day(2026, 2, 28)},
		{31, day(2026, 2, 28), day(2026, 2, 28), day(2026, 3, 31)},
		{31, day(2024, 3, 1), day(2024, 2, 29), day(2024, 3, 31)},
		{30, day(2026, 1, 5), day(2025, 12, 30), day(2026, 1, 30)},
	}
	for _, c := range cases {
		if a, b := Boundaries(c.day, c.at); !a.Equal(c.a) || !b.Equal(c.b) {
			t.Errorf("day %d at %s: %s..%s, want %s..%s", c.day, c.at.Format("2006-01-02"), a.Format("2006-01-02"), b.Format("2006-01-02"), c.a.Format("2006-01-02"), c.b.Format("2006-01-02"))
		}
	}
}

func TestArchivePrice(t *testing.T) {
	for _, c := range []struct {
		size int64
		rate string
		want int64
	}{
		{0, "0.023", 0}, {1, "0.023", 1}, {gib, "0.023", 23_000}, {5 * gib, "0.02345678", 117_284}, {64 * gib, "9999.99999999", 640_000_000_000}, {gib, "", 0},
	} {
		if got := archivePrice(c.size, c.rate); got != c.want {
			t.Errorf("%d at %q: %d, want %d", c.size, c.rate, got, c.want)
		}
	}
}

func tidy(t *testing.T, v any) any {
	t.Helper()
	raw, err := json.Marshal(v)
	must(t, err)
	return decode(t, raw)
}

func decode(t *testing.T, raw []byte) any {
	t.Helper()
	var out any
	must(t, json.Unmarshal(raw, &out))
	return out
}

func python(t *testing.T, url string, args ...string) any {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "python3", append([]string{"testdata/parity.py", url}, args...)...)
	cmd.Env = append(os.Environ(), "PARITY_NOW="+fixedNow.Format(time.RFC3339))
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Run(); err != nil {
		t.Fatalf("python %v: %v\n%s", args, err, stderr.String())
	}
	return decode(t, stdout.Bytes())
}

func exec2(t *testing.T, db *database.DB, sql string, args ...any) {
	t.Helper()
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), sql, args...)
		return err
	}))
}

// A managed run's journal rows, as the Python controller leaves them.
func seedRun(t *testing.T, db *database.DB, id, profile, phase, body string, holds ...[3]any) {
	t.Helper()
	exec2(t, db, "INSERT INTO managed_profiles(name,tenant,digest,body) VALUES ($1,'demo','d',$2) ON CONFLICT DO NOTHING", profile, `{"project":"proj"}`)
	exec2(t, db, "INSERT INTO managed_runs(id,tenant,profile,create_digest,phase,revision,body) VALUES ($1,'demo',$2,'c',$3,1,$4)", id, profile, phase, body)
	for _, h := range holds {
		exec2(t, db, "INSERT INTO managed_compute_holds(run_id,stage,reserved_micro,held_micro,charge_micro) VALUES ($1,$2,$3,$3,$4)", id, h[0], h[1], h[2])
	}
}

func TestMonthlyMatchesPython(t *testing.T) {
	db, url := newDatabase(t)
	ctx := t.Context()
	l, m := Ledger{Now: func() time.Time { return fixedNow }}, Monthly{Now: func() time.Time { return fixedNow }}
	rate := "0.023"
	save := func(c Change, actor string) {
		t.Helper()
		must(t, db.Write(ctx, "home", func(q database.Queries) error {
			_, err := m.Save(ctx, q, c, actor, nil, nil)
			return err
		}))
	}
	save(Change{Policy: Policy{LimitUSD: MustUSD("100"), ResetDay: 15, StorageReserveUSD: MustUSD("5.50"), ArchiveRate: &rate,
		Projects: []ProjectLimit{{"proj", MustUSD("60")}, {"idle", MustUSD("10")}}}, ArchiveRateGiven: true}, "go-actor")

	// Inference spending: one settled, one failed and held, one pending.
	must(t, l.Write(ctx, db, "home", func(q database.Queries) error {
		_, err := l.Create(ctx, q, newBudget("alpha", "50", "1.25", 4))
		return err
	}))
	ids := []string{"11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222", "33333333-3333-4333-8333-333333333333"}
	for _, id := range ids {
		must(t, l.Write(ctx, db, "home", func(q database.Queries) error {
			b, err := l.Summarize(ctx, q, "alpha")
			if err != nil {
				return err
			}
			if _, err := l.Reserve(ctx, q, &b, []string{id}); err != nil {
				return err
			}
			return addRequest(ctx, q, id, "ep", "pending")
		}))
	}
	setStatus(t, db, ids[0], "completed")
	setStatus(t, db, ids[1], "failed")
	must(t, l.Write(ctx, db, "home", func(q database.Queries) error {
		_, err := l.Reconcile(ctx, q, ids[0], Charge{MustUSD("0.4"), "inv-1", 0})
		return err
	}))
	// Compute: an active training run, a stopped evaluation endpoint, and a corrected charge.
	seedRun(t, db, "run-1", "p1", "training", `{}`, [3]any{"training", 3_500_000, nil})
	seedRun(t, db, "run-2", "p1", "stopped", `{"serving_from":{"evaluation_only":{}}}`, [3]any{"serving", 2_000_000, nil})
	seedRun(t, db, "run-3", "p1", "artifact_ready", `{}`, [3]any{"training", 0, 1_250_000})
	exec2(t, db, "INSERT INTO managed_events(run_id,at,action,actor,detail) VALUES ('run-3','2026-12-10T00:00:00+00:00','charge_reconciled','op','{\"stage\":\"training\"}')")
	for _, a := range [][3]any{{"run-1", 5 << 30, 0}, {"run-3", 2 << 30, 1}} {
		exec2(t, db, "INSERT INTO managed_archive_holds(run_id,project,bytes,verified) VALUES ($1,'proj',$2,$3)", a[0], a[1], a[2])
	}

	compare := func(label string) {
		t.Helper()
		want := python(t, url, "read").(map[string]any)
		var got = map[string]any{}
		must(t, db.Read(ctx, "home", func(q database.Queries) error {
			var err error
			if got["read"], err = m.Read(ctx, q, true, true); err != nil {
				return err
			}
			if got["plain"], err = m.Read(ctx, q, false, false); err != nil {
				return err
			}
			if got["preview"], err = m.Preview(ctx, q, 20, true); err != nil {
				return err
			}
			notice, err := m.Alert(ctx, q)
			if err != nil {
				return err
			}
			got["notice"] = map[string]any{}
			if notice != nil {
				got["notice"] = map[string]any{"budget_alert": notice}
			}
			list, err := l.List(ctx, q)
			got["budgets"] = list
			return err
		}))
		have := tidy(t, got).(map[string]any)
		for _, key := range []string{"read", "plain", "preview", "notice", "budgets"} {
			if !reflect.DeepEqual(have[key], want[key]) {
				a, _ := json.MarshalIndent(have[key], "", " ")
				b, _ := json.MarshalIndent(want[key], "", " ")
				t.Errorf("%s: %s differs\n--- Go\n%s\n--- Python\n%s", label, key, a, b)
			}
		}
	}
	compare("seeded")

	// Python writes a policy revision and a budget; Go must read both identically.
	python(t, url, "save", `{"limit_usd":"120","reset_day":20,"storage_reserve_usd":"0","archive_usd_per_gib_month":"0.05","projects":[{"project":"proj","limit_usd":"20"}],"expected_revision":1}`)
	python(t, url, "create", "pyb")
	compare("after Python wrote")

	// And a Go save over it. Python's own report is the reference for the save result.
	rate = "0.05"
	save(Change{Policy: Policy{LimitUSD: MustUSD("130"), ResetDay: 20, StorageReserveUSD: MustUSD("0"), ArchiveRate: &rate,
		Projects: []ProjectLimit{{"proj", MustUSD("5")}}}, ArchiveRateGiven: true, ExpectedRevision: 2}, "go-actor")
	compare("after Go saved again")
}

func TestMonthlySaveRules(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	m := Monthly{Now: func() time.Time { return fixedNow }}
	rate := "0.5"
	policy := func(limit string) Policy {
		return Policy{LimitUSD: MustUSD(limit), ResetDay: 1, StorageReserveUSD: MustUSD("0")}
	}
	save := func(c Change) error {
		return db.Write(ctx, "home", func(q database.Queries) error {
			_, err := m.Save(ctx, q, c, "tester", nil, nil)
			return err
		})
	}
	if err := save(Change{Policy: policy("10"), ExpectedRevision: 3}); !isConflict(err, "This budget changed") {
		t.Fatalf("stale first save: %v", err)
	}
	withRate := policy("10")
	withRate.ArchiveRate = &rate
	if err := save(Change{Policy: withRate, ArchiveRateGiven: true}); err != nil {
		t.Fatal(err)
	}
	if err := save(Change{Policy: policy("20"), ExpectedRevision: 1}); !isConflict(err, "Include the current archive rate") {
		t.Fatalf("dropped rate: %v", err)
	}
	if err := save(Change{Policy: policy("20"), ArchiveRateGiven: true, ExpectedRevision: 1}); err != nil {
		t.Fatalf("explicit null rate: %v", err)
	}
	// Concurrent saves from the same revision: exactly one lands.
	done := make(chan error, 8)
	for range 8 {
		go func() { done <- save(Change{Policy: policy("30"), ArchiveRateGiven: true, ExpectedRevision: 2}) }()
	}
	landed := 0
	for range 8 {
		if err := <-done; err == nil {
			landed++
		} else if !isConflict(err, "This budget changed") {
			t.Errorf("race: %v", err)
		}
	}
	if landed != 1 {
		t.Fatalf("%d saves landed", landed)
	}
	// The reviewed compute profile must match, or the save is refused.
	sha := "a" + string(make([]byte, 0))
	if err := save(Change{Policy: policy("40"), ArchiveRateGiven: true, ExpectedRevision: 3, ExpectedProfile: &sha, ExpectedProfileSet: true}); !isConflict(err, "Compute profile changed") {
		t.Fatalf("profile: %v", err)
	}
	// A removed administrator cannot save: authorize runs under the write lock.
	deny := conflict("not an admin")
	err := db.Write(ctx, "home", func(q database.Queries) error {
		_, err := m.Save(ctx, q, Change{Policy: policy("40"), ArchiveRateGiven: true, ExpectedRevision: 3}, "tester", nil, func(database.Queries) error { return deny })
		return err
	})
	if err != deny {
		t.Fatalf("authorize: %v", err)
	}
}

func TestMonthlyAdmission(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	l, m := Ledger{Now: func() time.Time { return fixedNow }}, Monthly{Now: func() time.Time { return fixedNow }}
	if err := db.Write(ctx, "home", func(q database.Queries) error { return m.RequireFunds(ctx, q, map[string]int64{"proj": 99_000_000}, 0) }); err != nil {
		t.Fatalf("no policy must restrict nothing: %v", err)
	}
	must(t, db.Write(ctx, "home", func(q database.Queries) error {
		_, err := m.Save(ctx, q, Change{Policy: Policy{LimitUSD: MustUSD("10"), ResetDay: 1, StorageReserveUSD: MustUSD("1"),
			Projects: []ProjectLimit{{"proj", MustUSD("4")}}}}, "t", nil, nil)
		return err
	}))
	require := func(project string, usd int64) error {
		return db.Write(ctx, "home", func(q database.Queries) error {
			return m.RequireFunds(ctx, q, map[string]int64{project: usd}, 0)
		})
	}
	if err := require("proj", 4_000_000); err != nil {
		t.Fatalf("exactly the project's allowance: %v", err)
	}
	var exceeded *BudgetExceeded
	err := require("proj", 4_000_001)
	if !asExceeded(err, &exceeded) || exceeded.Scope != "project" || exceeded.Available != 4_000_000 {
		t.Fatalf("over project: %v", err)
	}
	if err := require("other", 9_000_000); err != nil {
		t.Fatalf("exactly the workspace's remainder after the reserve: %v", err)
	}
	err = require("other", 9_000_001)
	if !asExceeded(err, &exceeded) || exceeded.Scope != "workspace" || err.Error() != "Monthly workspace budget has $9.000000 available. This needs $9.000001. Ask a workspace admin to review Budgets." {
		t.Fatalf("over workspace: %v", err)
	}
	// Holds count against both caps until a charge settles them.
	must(t, l.Write(ctx, db, "home", func(q database.Queries) error {
		if _, err := l.Create(ctx, q, newBudget("alpha", "50", "3", 4)); err != nil {
			return err
		}
		b, err := l.Summarize(ctx, q, "alpha")
		if err != nil {
			return err
		}
		if _, err := l.Reserve(ctx, q, &b, []string{"r1"}); err != nil {
			return err
		}
		return addRequest(ctx, q, "r1", "ep", "completed")
	}))
	if err := require("proj", 1_000_001); !asExceeded(err, &exceeded) {
		t.Fatalf("hold ignored: %v", err)
	}
	must(t, l.Write(ctx, db, "home", func(q database.Queries) error {
		_, err := l.Reconcile(ctx, q, "r1", Charge{MustUSD("0.5"), "e", 0})
		return err
	}))
	if err := require("proj", 3_500_000); err != nil {
		t.Fatalf("settling should free the hold: %v", err)
	}
	var workspace *int64
	var projects map[string]int64
	must(t, db.Read(ctx, "home", func(q database.Queries) error {
		var err error
		workspace, projects, err = m.CurrentLimits(ctx, q)
		return err
	}))
	if workspace == nil || *workspace != 8_500_000 || projects["proj"] != 3_500_000 {
		t.Fatalf("limits %v %v", workspace, projects)
	}
}

// An outstanding hold has no charge, so the recount over receipts must still
// report it as valid rather than yield a NULL flag.
func TestMonthlyReadsRecountHoldsWhenIndexIsPartial(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	l, m := Ledger{Now: func() time.Time { return fixedNow }}, Monthly{Now: func() time.Time { return fixedNow }}
	must(t, db.Write(ctx, "home", func(q database.Queries) error {
		_, err := m.Save(ctx, q, Change{Policy: Policy{LimitUSD: MustUSD("10"), ResetDay: 1, StorageReserveUSD: MustUSD("1"),
			Projects: []ProjectLimit{{"proj", MustUSD("4")}}}}, "t", nil, nil)
		return err
	}))
	must(t, l.Write(ctx, db, "home", func(q database.Queries) error {
		if _, err := l.Create(ctx, q, newBudget("alpha", "50", "3", 4)); err != nil {
			return err
		}
		b, err := l.Summarize(ctx, q, "alpha")
		if err != nil {
			return err
		}
		if _, err := l.Reserve(ctx, q, &b, []string{"r1"}); err != nil {
			return err
		}
		return addRequest(ctx, q, "r1", "ep", "pending")
	}))
	must(t, db.Write(ctx, "home", func(q database.Queries) error {
		_, err := q.Exec(ctx, "DELETE FROM inference_budget_days")
		return err
	}))
	must(t, db.Read(ctx, "home", func(q database.Queries) error {
		_, err := m.Read(ctx, q, false, true)
		return err
	}))
	must(t, db.Read(ctx, "home", func(q database.Queries) error {
		_, err := m.Preview(ctx, q, 1, true)
		return err
	}))
	var exceeded *BudgetExceeded
	err := db.Read(ctx, "home", func(q database.Queries) error {
		return m.RequireFunds(ctx, q, map[string]int64{"proj": 1_000_001}, 0)
	})
	if !asExceeded(err, &exceeded) {
		t.Fatalf("a hold counted from receipts must still cap admission: %v", err)
	}
}

func asExceeded(err error, target **BudgetExceeded) bool {
	e, ok := err.(*BudgetExceeded)
	if ok {
		*target = e
	}
	return ok
}

// Concurrent admissions against a monthly cap never exceed it: each reserves
// under the write lock after reading the same totals it is checked against.
func TestMonthlyCapHoldsUnderConcurrency(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	l, m := Ledger{}, Monthly{}
	must(t, db.Write(ctx, "home", func(q database.Queries) error {
		_, err := m.Save(ctx, q, Change{Policy: Policy{LimitUSD: MustUSD("5"), ResetDay: 1, StorageReserveUSD: MustUSD("0")}}, "t", nil, nil)
		return err
	}))
	must(t, l.Write(ctx, db, "home", func(q database.Queries) error {
		_, err := l.Create(ctx, q, newBudget("alpha", "500", "1", 128))
		return err
	}))
	bind(t, db, "ep", "alpha")
	admitted := make(chan bool, 40)
	for i := range 40 {
		go func() {
			err := l.Write(ctx, db, "home", func(q database.Queries) error {
				if err := m.RequireFunds(ctx, q, map[string]int64{"proj": 1_000_000}, 0); err != nil {
					return err
				}
				b, err := l.ForEndpoint(ctx, q, "ep")
				if err != nil {
					return err
				}
				id := string(rune('a'+i%26)) + string(rune('a'+i/26))
				if _, err := l.Reserve(ctx, q, b, []string{id}); err != nil {
					return err
				}
				return addRequest(ctx, q, id, "ep", "pending")
			})
			admitted <- err == nil
		}()
	}
	count := 0
	for range 40 {
		if <-admitted {
			count++
		}
	}
	if count != 5 {
		t.Fatalf("%d admitted against a five dollar cap", count)
	}
	var report map[string]any
	must(t, db.Read(ctx, "home", func(q database.Queries) error {
		var err error
		report, err = m.Read(ctx, q, false, false)
		return err
	}))
	if report["held_usd"] != "5.000000" || report["available_usd"] != "0.000000" || report["status"] != "exhausted" {
		t.Fatalf("report %v", report)
	}
}

func TestAmountStatus(t *testing.T) {
	limit := int64(100_000_000)
	for _, c := range []struct {
		held, charged, reserve  int64
		status, available, over string
	}{
		{0, 0, 0, "ok", "100.000000", "0.000000"},
		{79_999_999, 0, 0, "ok", "20.000001", "0.000000"},
		{40_000_000, 40_000_000, 0, "near", "20.000000", "0.000000"},
		{0, 0, 100_000_000, "exhausted", "0.000000", "0.000000"},
		{60_000_000, 50_000_000, 0, "exhausted", "0.000000", "10.000000"},
	} {
		got := amounts(pair{c.held, c.charged}, &limit, c.reserve)
		if got["status"] != c.status || got["available_usd"] != c.available || got["over_limit_usd"] != c.over {
			t.Errorf("%+v: %v", c, got)
		}
	}
}
