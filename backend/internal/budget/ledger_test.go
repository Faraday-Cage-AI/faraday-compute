package budget

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	neturl "net/url"
	"os"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// These tests need a PostgreSQL server (FARADAY_TEST_DATABASE_URL) and python3
// with psycopg, because the schema comes from the Python migrations. The first
// test migrates a template database and every test copies it.

var (
	templateOnce sync.Once
	templateName string
	templateErr  error
	dbCounter    atomic.Int64
)

func TestMain(m *testing.M) {
	code := m.Run()
	if base := os.Getenv("FARADAY_TEST_DATABASE_URL"); base != "" && templateName != "" {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		if c, err := pgx.Connect(ctx, base); err == nil {
			c.Exec(ctx, "DROP DATABASE IF EXISTS "+pgx.Identifier{templateName}.Sanitize()+" WITH (FORCE)")
			c.Close(ctx)
		}
		cancel()
	}
	os.Exit(code)
}

func withDatabase(t *testing.T, base, name string) string {
	t.Helper()
	u, err := neturl.Parse(base)
	if err != nil {
		t.Fatal(err)
	}
	u.Path = "/" + name
	q := u.Query()
	q.Del("dbname")
	u.RawQuery = q.Encode()
	return u.String()
}

func newDB(t *testing.T) *database.DB {
	t.Helper()
	db, _ := newDatabase(t)
	return db
}

// newDatabase also returns the URL, for tests that let Python use the same data.
func newDatabase(t *testing.T) (*database.DB, string) {
	t.Helper()
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" {
		t.Skip("set FARADAY_TEST_DATABASE_URL for integration tests")
	}
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	admin, err := pgx.Connect(ctx, base)
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close(context.Background())
	templateOnce.Do(func() {
		templateName = fmt.Sprintf("faraday_budget_tmpl_%d", time.Now().UnixNano())
		if _, templateErr = admin.Exec(ctx, "CREATE DATABASE "+pgx.Identifier{templateName}.Sanitize()); templateErr != nil {
			return
		}
		cmd := exec.CommandContext(ctx, "python3", "../database/fixture.py", "upgrade")
		cmd.Env = append(os.Environ(), "FIXTURE_DATABASE_URL="+withDatabase(t, base, templateName))
		if out, err := cmd.CombinedOutput(); err != nil {
			templateErr = fmt.Errorf("migrate: %w: %s", err, out)
		}
	})
	if templateErr != nil {
		t.Fatal(templateErr)
	}
	name := fmt.Sprintf("faraday_budget_%d_%d", time.Now().UnixNano(), dbCounter.Add(1))
	quoted := pgx.Identifier{name}.Sanitize()
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+quoted+" TEMPLATE "+pgx.Identifier{templateName}.Sanitize()); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		c, err := pgx.Connect(context.Background(), base)
		if err != nil {
			t.Error(err)
			return
		}
		defer c.Close(context.Background())
		if _, err := c.Exec(context.Background(), "DROP DATABASE "+quoted+" WITH (FORCE)"); err != nil {
			t.Error(err)
		}
	})
	url := withDatabase(t, base, name)
	db, err := database.Open(ctx, url, 32)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	return db, url
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// --- Python parity ----------------------------------------------------------

type pythonCases struct {
	USD []struct {
		JSON  string `json:"json"`
		Text  string `json:"text"`
		Error string `json:"error"`
	} `json:"usd"`
	Configs []struct {
		Config json.RawMessage `json:"config"`
		Digest string          `json:"digest"`
	} `json:"configs"`
}

func loadCases(t *testing.T) pythonCases {
	t.Helper()
	raw, err := os.ReadFile("testdata/python_budget_cases.json")
	must(t, err)
	var c pythonCases
	must(t, json.Unmarshal(raw, &c))
	return c
}

func TestParseUSDMatchesPython(t *testing.T) {
	cases := loadCases(t)
	if len(cases.USD) < 40 {
		t.Fatalf("only %d cases", len(cases.USD))
	}
	for _, c := range cases.USD {
		dec := json.NewDecoder(strings.NewReader(c.JSON))
		dec.UseNumber()
		var raw any
		must(t, dec.Decode(&raw))
		got, kind := ParseUSD(raw)
		if kind != c.Error || kind == "" && got.Text != c.Text {
			t.Errorf("%s: got %q %q, Python %q %q", c.JSON, got.Text, kind, c.Text, c.Error)
		}
	}
}

func TestConfigDigestMatchesPython(t *testing.T) {
	for _, c := range loadCases(t).Configs {
		generic, err := toGeneric(json.RawMessage(c.Config))
		must(t, err)
		if got := contentDigest(generic); got != c.Digest {
			t.Errorf("%s: digest %s, Python %s", c.Config, got, c.Digest)
		}
		// The stored record must also pass the integrity check Python applies.
		var config Config
		must(t, json.Unmarshal(c.Config, &config))
		body, _ := json.Marshal(map[string]any{"config": json.RawMessage(c.Config), "created_at": "x", "digest": c.Digest})
		if _, ok := verify(string(body), config.Name); !ok {
			t.Errorf("%s fails verification", config.Name)
		}
	}
}

func TestCeilMicro(t *testing.T) {
	for in, want := range map[string]int64{"0": 0, "1": 1_000_000, "0.0000001": 1, "0.0000010": 1, "0.0000011": 2, "12.3456789": 12_345_679, "1E+1": 10_000_000} {
		if got, err := CeilMicro(in); err != nil || got != want {
			t.Errorf("%s: %d %v, want %d", in, got, err, want)
		}
	}
	for _, in := range []string{"-1", "x", "", "NaN"} {
		if _, err := CeilMicro(in); err == nil {
			t.Errorf("%q accepted", in)
		}
	}
}

// --- Ledger -----------------------------------------------------------------

var ledger = Ledger{}

func newBudget(name string, max, reserve string, concurrency int) NewBudget {
	return NewBudget{Name: name, Project: "proj", ApprovalRef: "ticket-1", MaxUSD: MustUSD(max),
		ReservePerRequest: MustUSD(reserve), MaxConcurrency: concurrency}
}

func create(t *testing.T, db *database.DB, in NewBudget) Summary {
	t.Helper()
	var s Summary
	must(t, ledger.Write(t.Context(), db, "home", func(q database.Queries) error {
		var err error
		s, err = ledger.Create(t.Context(), q, in)
		return err
	}))
	return s
}

// admit is one admission as the inference path performs it: read the bound
// budget and reserve under the write lock, then record the pending request.
func admit(ctx context.Context, db *database.DB, endpoint, id string) error {
	return ledger.Write(ctx, db, "home", func(q database.Queries) error {
		b, err := ledger.ForEndpoint(ctx, q, endpoint)
		if err != nil {
			return err
		}
		if _, err := ledger.Reserve(ctx, q, b, []string{id}); err != nil {
			return err
		}
		return addRequest(ctx, q, id, endpoint, "pending")
	})
}

func addRequest(ctx context.Context, q database.Queries, id, endpoint, status string) error {
	body, _ := json.Marshal(map[string]string{"id": id, "endpoint": endpoint, "status": status, "started_at": "2026-12-01T00:00:00+00:00"})
	_, err := q.Exec(ctx, "INSERT INTO inference_requests(id,endpoint,status,body) VALUES ($1,$2,$3,$4)", id, endpoint, status, string(body))
	return err
}

func setStatus(t *testing.T, db *database.DB, id, status string) {
	t.Helper()
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), "UPDATE inference_requests SET status=$1, body=jsonb_set(body::jsonb,'{status}',to_jsonb($1::text))::text WHERE id=$2", status, id)
		return err
	}))
}

func read[T any](t *testing.T, db *database.DB, fn func(database.Queries) (T, error)) T {
	t.Helper()
	var out T
	must(t, db.Read(t.Context(), "home", func(q database.Queries) error {
		var err error
		out, err = fn(q)
		return err
	}))
	return out
}

func summary(t *testing.T, db *database.DB, name string) Summary {
	return read(t, db, func(q database.Queries) (Summary, error) { return ledger.Get(t.Context(), q, name) })
}

func settle(db *database.DB, id string, usd string, revision int64) error {
	return ledger.Write(context.Background(), db, "home", func(q database.Queries) error {
		_, err := ledger.Reconcile(context.Background(), q, id, Charge{MustUSD(usd), "invoice-1", revision})
		return err
	})
}

func bind(t *testing.T, db *database.DB, endpoint, budget string) {
	t.Helper()
	must(t, ledger.Write(t.Context(), db, "home", func(q database.Queries) error { return ledger.Bind(t.Context(), q, endpoint, budget) }))
}

func isConflict(err error, contains string) bool {
	var c *Conflict
	return errors.As(err, &c) && strings.Contains(c.Message, contains)
}

func TestCreateIsImmutableAndSummarized(t *testing.T) {
	db := newDB(t)
	s := create(t, db, newBudget("alpha", "5", "1", 2))
	if s.AvailableUSD != "5.000000" || s.HeldUSD != "0.000000" || !s.Enabled || !s.CanDispatch || s.Config.MaxUSD != "5" {
		t.Fatalf("summary %+v", s)
	}
	if want := contentDigest(map[string]any{"name": "alpha", "project": "proj", "max_usd": "5", "reserve_per_request_usd": "1", "max_concurrency": json.Number("2"), "approval_ref": "ticket-1"}); s.Digest != want {
		t.Fatalf("digest %s, want %s", s.Digest, want)
	}
	err := ledger.Write(t.Context(), db, "home", func(q database.Queries) error {
		_, err := ledger.Create(t.Context(), q, newBudget("alpha", "50", "1", 2))
		return err
	})
	if !isConflict(err, "immutable") {
		t.Fatalf("recreate: %v", err)
	}
	if all := read(t, db, func(q database.Queries) ([]Summary, error) { return ledger.List(t.Context(), q) }); len(all) != 1 {
		t.Fatalf("list %d", len(all))
	}
	err = db.Read(t.Context(), "home", func(q database.Queries) error {
		_, err := ledger.Get(t.Context(), q, "missing")
		return err
	})
	if !errors.Is(err, ErrNotFound) {
		t.Fatalf("missing: %v", err)
	}
}

func TestTamperedBudgetCannotAuthorizeSpend(t *testing.T) {
	db := newDB(t)
	create(t, db, newBudget("alpha", "5", "1", 2))
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `UPDATE inference_budgets SET body=replace(body,'"max_usd":"5"','"max_usd":"500"')`)
		return err
	}))
	err := db.Read(t.Context(), "home", func(q database.Queries) error {
		_, err := ledger.Get(t.Context(), q, "alpha")
		return err
	})
	var c *Conflict
	if !errors.As(err, &c) || !c.Unavailable {
		t.Fatalf("tampered budget read: %v", err)
	}
	// A deleted definition must not let a fresh allowance inherit its history.
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), "DELETE FROM inference_budgets")
		return err
	}))
	err = ledger.Write(t.Context(), db, "home", func(q database.Queries) error {
		_, err := ledger.Create(t.Context(), q, newBudget("alpha", "5", "1", 2))
		return err
	})
	if !isConflict(err, "integrity") {
		t.Fatalf("recreate after loss: %v", err)
	}
}

func TestAdmissionRefusals(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	var refusal *RequestError
	if err := admit(ctx, db, "unbound", "r0"); !errors.As(err, &refusal) || refusal.Code != "missing_budget" || refusal.Status != 403 {
		t.Fatalf("unbound: %v", err)
	}
	create(t, db, newBudget("alpha", "2.5", "1", 2))
	bind(t, db, "ep", "alpha")
	for _, id := range []string{"r1", "r2"} {
		must(t, admit(ctx, db, "ep", id))
	}
	if err := admit(ctx, db, "ep", "r3"); !errors.As(err, &refusal) || refusal.Code != "budget_request_allowance" || refusal.Status != 429 {
		t.Fatalf("funds: %v", err)
	}
	if s := summary(t, db, "alpha"); s.HeldUSD != "2.000000" || s.AvailableUSD != "0.500000" || s.Pending != 2 || s.CanDispatch {
		t.Fatalf("after two holds %+v", s)
	}
	// Roomy funds but a shared concurrency cap.
	create(t, db, newBudget("beta", "50", "1", 1))
	bind(t, db, "ep2", "beta")
	must(t, admit(ctx, db, "ep2", "q1"))
	if err := admit(ctx, db, "ep2", "q2"); !errors.As(err, &refusal) || refusal.Code != "budget_busy" {
		t.Fatalf("concurrency: %v", err)
	}
	// A pause blocks admission until review.
	must(t, ledger.Write(ctx, db, "home", func(q database.Queries) error {
		_, err := ledger.SetState(ctx, q, "beta", false, "review")
		return err
	}))
	if err := admit(ctx, db, "ep2", "q3"); !errors.As(err, &refusal) || refusal.Code != "budget_paused" {
		t.Fatalf("paused: %v", err)
	}
	// A refused admission leaves no hold behind.
	if s := summary(t, db, "beta"); s.Requests != 1 {
		t.Fatalf("beta requests %d", s.Requests)
	}
}

func TestEndpointBindingIsImmutable(t *testing.T) {
	db := newDB(t)
	create(t, db, newBudget("alpha", "5", "1", 2))
	create(t, db, newBudget("beta", "5", "1", 2))
	bind(t, db, "ep", "alpha")
	err := ledger.Write(t.Context(), db, "home", func(q database.Queries) error { return ledger.Bind(t.Context(), q, "ep", "beta") })
	if !isConflict(err, "immutable budget binding") {
		t.Fatalf("rebind: %v", err)
	}
	err = ledger.Write(t.Context(), db, "home", func(q database.Queries) error { return ledger.Bind(t.Context(), q, "ep3", "nope") })
	if !errors.Is(err, ErrNotFound) {
		t.Fatalf("unknown budget: %v", err)
	}
}

func TestSettlementKeepsHoldsUntilEvidencedCharge(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	create(t, db, newBudget("alpha", "5", "1", 4))
	bind(t, db, "ep", "alpha")
	must(t, admit(ctx, db, "ep", "r1"))

	// A pending request cannot be settled: the provider may still charge it.
	if err := settle(db, "r1", "0.4", 0); !isConflict(err, "unknown outcome") {
		t.Fatalf("pending: %v", err)
	}
	// A failed request keeps its full hold. Nothing releases money implicitly.
	setStatus(t, db, "r1", "failed")
	if s := summary(t, db, "alpha"); s.HeldUSD != "1.000000" || s.RecordedChargesUSD != "0.000000" || s.Pending != 0 {
		t.Fatalf("failed request %+v", s)
	}
	// An estimate never lowers or releases a hold.
	must(t, ledger.Write(ctx, db, "home", func(q database.Queries) error { return ledger.Estimate(ctx, q, "r1", "0.2") }))
	if s := summary(t, db, "alpha"); s.HeldUSD != "1.000000" || s.UnknownEstimates != 0 {
		t.Fatalf("after estimate %+v", s)
	}
	// A wrong revision is refused without effect.
	if err := settle(db, "r1", "0.4", 7); !isConflict(err, "revision changed") {
		t.Fatalf("stale revision: %v", err)
	}
	if s := summary(t, db, "alpha"); s.HeldUSD != "1.000000" {
		t.Fatalf("refusal changed the hold: %+v", s)
	}

	must(t, settle(db, "r1", "0.4", 0))
	s := summary(t, db, "alpha")
	if s.HeldUSD != "0.000000" || s.RecordedChargesUSD != "0.400000" || s.AvailableUSD != "4.600000" || !s.Enabled {
		t.Fatalf("settled %+v", s)
	}

	// Settling the same request again, with the stale or the new revision, is
	// harmless: it is refused or corrects the one charge, never adds a second.
	if err := settle(db, "r1", "0.4", 0); !isConflict(err, "revision changed") {
		t.Fatalf("duplicate: %v", err)
	}
	must(t, settle(db, "r1", "0.4", 1))
	if s := summary(t, db, "alpha"); s.RecordedChargesUSD != "0.400000" || s.HeldUSD != "0.000000" {
		t.Fatalf("corrected duplicate %+v", s)
	}
	res := read(t, db, func(q database.Queries) (*Reservation, error) { return ReservationOf(ctx, q, "r1") })
	if res.Revision != 2 || *res.RecordedChargeUSD != "0.400000" {
		t.Fatalf("reservation %+v", res)
	}

	events := read(t, db, func(q database.Queries) ([]Event, error) { return ledger.Audit(ctx, q, "alpha", 0) })
	var actions []string
	for _, e := range events {
		actions = append(actions, e.Action)
	}
	if got := strings.Join(actions, ","); got != "created,endpoint_bound,reserved,charge_reconciled,charge_reconciled" {
		t.Fatalf("audit trail %s", got)
	}
	last := events[len(events)-1]
	var detail struct {
		Before, After *Reservation
		EvidenceRef   string `json:"evidence_ref"`
		Verified      bool   `json:"provider_verified"`
	}
	must(t, json.Unmarshal(last.Detail, &detail))
	if detail.EvidenceRef != "invoice-1" || detail.Verified || detail.Before.Revision != 1 || detail.After.Revision != 2 {
		t.Fatalf("audit detail %s", last.Detail)
	}
	// Audit pages by sequence number.
	rest := read(t, db, func(q database.Queries) ([]Event, error) { return ledger.Audit(ctx, q, "alpha", events[2].Seq) })
	if len(rest) != 2 {
		t.Fatalf("after cursor: %d events", len(rest))
	}
}

func TestOverrunsPauseUntilReconciled(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	create(t, db, newBudget("alpha", "3", "1", 4))
	bind(t, db, "ep", "alpha")
	must(t, admit(ctx, db, "ep", "r1"))
	must(t, ledger.Write(ctx, db, "home", func(q database.Queries) error { return ledger.Estimate(ctx, q, "r1", "1.2500001") }))
	s := summary(t, db, "alpha")
	if s.Enabled || s.ReviewRequired != 1 || s.HeldUSD != "1.250001" {
		t.Fatalf("overrun estimate %+v", s)
	}
	resume := func() error {
		return ledger.Write(ctx, db, "home", func(q database.Queries) error {
			_, err := ledger.SetState(ctx, q, "alpha", true, "looks fine")
			return err
		})
	}
	if err := resume(); !isConflict(err, "Reconcile overrun requests") {
		t.Fatalf("resume with a review pending: %v", err)
	}
	setStatus(t, db, "r1", "completed")
	// A charge above the reservation keeps the budget paused after settlement.
	must(t, settle(db, "r1", "1.5", 0))
	if s := summary(t, db, "alpha"); s.Enabled || s.ReviewRequired != 0 || s.RecordedChargesUSD != "1.500000" {
		t.Fatalf("after overrun charge %+v", s)
	}
	must(t, resume())
	if !summary(t, db, "alpha").Enabled {
		t.Fatal("not resumed")
	}
	// A charge that leaves the budget over its limit pauses it and blocks resume.
	must(t, admit(ctx, db, "ep", "r2"))
	setStatus(t, db, "r2", "completed")
	must(t, settle(db, "r2", "2.5", 0))
	s = summary(t, db, "alpha")
	if s.Enabled || s.OverLimitUSD != "1.000000" || s.AvailableUSD != "0.000000" {
		t.Fatalf("over limit %+v", s)
	}
	if err := resume(); !isConflict(err, "resolve the excess") {
		t.Fatalf("resume over limit: %v", err)
	}
}

func TestSettlingAnUnknownRequestIsNotFound(t *testing.T) {
	db := newDB(t)
	if err := settle(db, "nope", "1", 0); !errors.Is(err, ErrNotFound) {
		t.Fatalf("unknown request: %v", err)
	}
}

func TestHeldRequestsPage(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	create(t, db, newBudget("alpha", "1000", "1", 128))
	bind(t, db, "ep", "alpha")
	for i := range 60 {
		must(t, admit(ctx, db, "ep", fmt.Sprintf("r%02d", i)))
		setStatus(t, db, fmt.Sprintf("r%02d", i), "completed")
	}
	must(t, settle(db, "r00", "0.5", 0))
	first := read(t, db, func(q database.Queries) (Held, error) { return ledger.HeldRequests(ctx, q, "alpha", 0) })
	if len(first.Items) != 50 || first.NextCursor == nil {
		t.Fatalf("first page %d, cursor %v", len(first.Items), first.NextCursor)
	}
	var item struct {
		ID     string
		Budget Reservation
	}
	must(t, json.Unmarshal(first.Items[0], &item))
	if item.ID != "r01" || item.Budget.HeldUSD != "1.000000" {
		t.Fatalf("first item %s", first.Items[0])
	}
	next := read(t, db, func(q database.Queries) (Held, error) { return ledger.HeldRequests(ctx, q, "alpha", *first.NextCursor) })
	if len(next.Items) != 9 || next.NextCursor != nil {
		t.Fatalf("second page %d, cursor %v", len(next.Items), next.NextCursor)
	}
}

// totalsAgree checks the daily index against a recount of the raw receipts, and
// that every dollar is either held or charged exactly once.
func totalsAgree(t *testing.T, db *database.DB, budget string) {
	t.Helper()
	var held, charged, requests int64
	must(t, db.Read(t.Context(), "home", func(q database.Queries) error {
		if err := q.QueryRow(t.Context(), `SELECT coalesce(sum(held_micro),0)::bigint, coalesce(sum(charge_micro),0)::bigint, count(*)
            FROM inference_budget_reservations WHERE budget=$1`, budget).Scan(&held, &charged, &requests); err != nil {
			return err
		}
		ready, err := dailyReady(t.Context(), q)
		if err != nil || !ready {
			t.Fatalf("index not ready: %v %v", ready, err)
		}
		got, err := usage(t.Context(), q, budget)
		if err != nil {
			return err
		}
		if got.held != held || got.charged != charged || got.requests != requests {
			t.Fatalf("index %+v, receipts held=%d charged=%d requests=%d", got, held, charged, requests)
		}
		return nil
	}))
}

func TestConcurrentReservationsNeverOverspend(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	// 12.5 dollars at 1.25 each fits ten holds, but only eight may run at once.
	create(t, db, newBudget("alpha", "12.5", "1.25", 8))
	bind(t, db, "ep", "alpha")
	var wg sync.WaitGroup
	var admitted, refused atomic.Int64
	for i := range 40 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			err := admit(ctx, db, "ep", fmt.Sprintf("c%02d", i))
			var refusal *RequestError
			switch {
			case err == nil:
				admitted.Add(1)
			case errors.As(err, &refusal) && (refusal.Code == "budget_busy" || refusal.Code == "budget_request_allowance"):
				refused.Add(1)
			default:
				t.Errorf("admit %d: %v", i, err)
			}
		}()
	}
	wg.Wait()
	if admitted.Load() != 8 || refused.Load() != 32 {
		t.Fatalf("admitted %d, refused %d", admitted.Load(), refused.Load())
	}
	s := summary(t, db, "alpha")
	if s.HeldUSD != "10.000000" || s.Pending != 8 || s.AvailableUSD != "2.500000" {
		t.Fatalf("summary %+v", s)
	}
	totalsAgree(t, db, "alpha")

	// Finish them all, then refill: with the concurrency freed, funds are what
	// limit further admissions.
	for i := range 40 {
		id := fmt.Sprintf("c%02d", i)
		var status string
		must(t, db.Read(ctx, "home", func(q database.Queries) error {
			err := q.QueryRow(ctx, "SELECT status FROM inference_requests WHERE id=$1", id).Scan(&status)
			if errors.Is(err, pgx.ErrNoRows) {
				status = ""
				return nil
			}
			return err
		}))
		if status != "" {
			setStatus(t, db, id, "completed")
		}
	}
	for i := range 20 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := admit(ctx, db, "ep", fmt.Sprintf("d%02d", i)); err != nil {
				var refusal *RequestError
				if !errors.As(err, &refusal) {
					t.Errorf("admit d%d: %v", i, err)
				}
			}
		}()
	}
	wg.Wait()
	s = summary(t, db, "alpha")
	if s.HeldUSD != "12.500000" || s.AvailableUSD != "0.000000" || s.Requests != 10 {
		t.Fatalf("after refill %+v", s)
	}
	totalsAgree(t, db, "alpha")
}

func TestConcurrentDuplicateSettlementIsHarmless(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	create(t, db, newBudget("alpha", "10", "1", 8))
	bind(t, db, "ep", "alpha")
	for i := range 5 {
		id := fmt.Sprintf("s%d", i)
		must(t, admit(ctx, db, "ep", id))
		setStatus(t, db, id, "completed")
	}
	// Twenty retries race to settle each request with the same stale revision.
	var wg sync.WaitGroup
	var won, refused atomic.Int64
	for i := range 5 {
		for range 20 {
			wg.Add(1)
			go func() {
				defer wg.Done()
				switch err := settle(db, fmt.Sprintf("s%d", i), "0.35", 0); {
				case err == nil:
					won.Add(1)
				case isConflict(err, "revision changed"):
					refused.Add(1)
				default:
					t.Errorf("settle s%d: %v", i, err)
				}
			}()
		}
	}
	wg.Wait()
	if won.Load() != 5 || refused.Load() != 95 {
		t.Fatalf("won %d, refused %d", won.Load(), refused.Load())
	}
	s := summary(t, db, "alpha")
	if s.RecordedChargesUSD != "1.750000" || s.HeldUSD != "0.000000" || s.AvailableUSD != "8.250000" {
		t.Fatalf("summary %+v", s)
	}
	totalsAgree(t, db, "alpha")
	// One charge event per request: the audit trail does not double count either.
	events := read(t, db, func(q database.Queries) ([]Event, error) { return ledger.Audit(ctx, q, "alpha", 0) })
	charges := 0
	for _, e := range events {
		if e.Action == "charge_reconciled" {
			charges++
		}
	}
	if charges != 5 {
		t.Fatalf("%d charge events", charges)
	}
}

func TestSettlementsAndAdmissionsInterleave(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	create(t, db, newBudget("alpha", "6", "1", 6))
	bind(t, db, "ep", "alpha")
	for i := range 6 {
		must(t, admit(ctx, db, "ep", fmt.Sprintf("a%d", i)))
	}
	for i := range 6 {
		setStatus(t, db, fmt.Sprintf("a%d", i), "completed")
	}
	// While three requests settle for less than their holds, new admissions race
	// for the funds those settlements free. Whatever the order, the books balance.
	var wg sync.WaitGroup
	var accepted atomic.Int64
	for i := range 3 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := settle(db, fmt.Sprintf("a%d", i), "0.25", 0); err != nil {
				t.Errorf("settle: %v", err)
			}
		}()
	}
	for i := range 10 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			err := admit(ctx, db, "ep", fmt.Sprintf("b%d", i))
			var refusal *RequestError
			if err == nil {
				accepted.Add(1)
			} else if !errors.As(err, &refusal) || refusal.Code != "budget_request_allowance" {
				t.Errorf("admit: %v", err)
			}
		}()
	}
	wg.Wait()
	s := summary(t, db, "alpha")
	if s.Held+s.Charged > 6_000_000 || s.OverLimit != 0 || s.RecordedChargesUSD != "0.750000" {
		t.Fatalf("books %+v", s)
	}
	// All ten attempts may run before any settlement frees a full dollar.
	// Check the actual admissions, then prove the freed $2.25 buys exactly two.
	if s.Requests != 6+accepted.Load() || s.Requests > 8 {
		t.Fatalf("requests %d, accepted %d", s.Requests, accepted.Load())
	}
	totalsAgree(t, db, "alpha")
	for i := s.Requests; i < 8; i++ {
		must(t, admit(ctx, db, "ep", fmt.Sprintf("after%d", i)))
	}
	var refusal *RequestError
	if err := admit(ctx, db, "ep", "excess"); !errors.As(err, &refusal) || refusal.Code != "budget_request_allowance" {
		t.Fatalf("excess admission: %v", err)
	}
	if final := summary(t, db, "alpha"); final.Requests != 8 || final.Held != 5_000_000 || final.Charged != 750_000 {
		t.Fatalf("final books %+v", final)
	}
	totalsAgree(t, db, "alpha")
}

func TestPartialIndexNeverCreatesHeadroom(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	create(t, db, newBudget("alpha", "2", "1", 4))
	bind(t, db, "ep", "alpha")
	must(t, admit(ctx, db, "ep", "r1"))
	must(t, admit(ctx, db, "ep", "r2"))
	// Truncate the index, as an interrupted upgrade could.
	must(t, db.Write(ctx, "home", func(q database.Queries) error {
		_, err := q.Exec(ctx, "DELETE FROM inference_budget_days")
		return err
	}))
	// Reads recount the receipts instead of trusting the partial index.
	if s := summary(t, db, "alpha"); s.HeldUSD != "2.000000" || s.AvailableUSD != "0.000000" {
		t.Fatalf("read with partial index %+v", s)
	}
	// A writer repairs the index before it looks at any total, so it cannot admit
	// against missing ones. The repair rolls back with a refused writer and is
	// kept by the next one that commits.
	var refusal *RequestError
	if err := admit(ctx, db, "ep", "r3"); !errors.As(err, &refusal) || refusal.Code != "budget_request_allowance" {
		t.Fatalf("admission with partial index: %v", err)
	}
	create(t, db, newBudget("beta", "5", "1", 4))
	totalsAgree(t, db, "alpha")
}

func TestFailedRollbackLeavesNoHold(t *testing.T) {
	db := newDB(t)
	ctx := t.Context()
	create(t, db, newBudget("alpha", "5", "1", 4))
	bind(t, db, "ep", "alpha")
	// The dispatch fails to record its request after reserving: the whole
	// admission rolls back, so there is nothing to release or reconcile.
	boom := errors.New("storage failure")
	err := ledger.Write(ctx, db, "home", func(q database.Queries) error {
		b, err := ledger.ForEndpoint(ctx, q, "ep")
		if err != nil {
			return err
		}
		if _, err := ledger.Reserve(ctx, q, b, []string{"lost"}); err != nil {
			return err
		}
		return boom
	})
	if !errors.Is(err, boom) {
		t.Fatalf("err %v", err)
	}
	if s := summary(t, db, "alpha"); s.Requests != 0 || s.HeldUSD != "0.000000" {
		t.Fatalf("summary %+v", s)
	}
	if events := read(t, db, func(q database.Queries) ([]Event, error) { return ledger.Audit(ctx, q, "alpha", 0) }); len(events) != 2 {
		t.Fatalf("a rolled-back reservation left %d events", len(events))
	}
	totalsAgree(t, db, "alpha")
}
