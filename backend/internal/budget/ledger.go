package budget

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// Config is an immutable allowance. Amounts are Python's decimal strings.
type Config struct {
	Name                 string `json:"name"`
	Project              string `json:"project"`
	MaxUSD               string `json:"max_usd"`
	ReservePerRequestUSD string `json:"reserve_per_request_usd"`
	MaxConcurrency       int    `json:"max_concurrency"`
	ApprovalRef          string `json:"approval_ref"`
}

// NewBudget is a validated request to create a budget.
type NewBudget struct {
	Name, Project, ApprovalRef string
	MaxUSD, ReservePerRequest  Decimal
	MaxConcurrency             int
}

// Definition is the stored budget without usage.
type Definition struct {
	Config    Config `json:"config"`
	CreatedAt string `json:"created_at"`
	Digest    string `json:"digest"`
	Enabled   bool   `json:"enabled"`

	maxMicro, reserveMicro int64
}

// Summary is a definition with the usage counted in one snapshot.
type Summary struct {
	Definition
	HeldUSD            string `json:"held_usd"`
	RecordedChargesUSD string `json:"recorded_charges_usd"`
	AvailableUSD       string `json:"available_usd"`
	OverLimitUSD       string `json:"over_limit_usd"`
	Requests           int64  `json:"requests"`
	UnknownEstimates   int64  `json:"unknown_estimates"`
	ReviewRequired     int64  `json:"review_required"`
	Pending            int64  `json:"pending"`
	CanDispatch        bool   `json:"can_dispatch"`

	Held, Charged, Available, OverLimit int64 `json:"-"`
}

// Reservation is one request's hold. A nil charge means unsettled.
type Reservation struct {
	Name                string  `json:"name"`
	ReservedUSD         string  `json:"reserved_usd"`
	HeldUSD             string  `json:"held_usd"`
	RecordedChargeUSD   *string `json:"recorded_charge_usd"`
	EstimatedUSD        *string `json:"estimated_usd"`
	ReviewRequired      bool    `json:"review_required"`
	Revision            int64   `json:"revision"`
	reservedMicro, held int64
	charge              *int64
}

// Charge records the provider cost of a finished request.
type Charge struct {
	ChargeUSD        Decimal
	EvidenceRef      string
	ExpectedRevision int64
}

// Event is one audit row.
type Event struct {
	Seq       int64           `json:"seq"`
	Budget    string          `json:"budget"`
	RequestID *string         `json:"request_id"`
	At        string          `json:"at"`
	Action    string          `json:"action"`
	Detail    json.RawMessage `json:"detail"`
	Rowid     int64           `json:"rowid"`
}

// Ledger is local admission accounting. Holds are never released on a token
// estimate: only an explicit, evidenced charge settles one.
type Ledger struct {
	Now func() time.Time
}

func (l Ledger) now() string {
	t := time.Now()
	if l.Now != nil {
		t = l.Now()
	}
	return t.UTC().Format("2006-01-02T15:04:05.000000+00:00")
}

// contentDigest is portable_runtime.content_digest: sorted keys, compact
// separators, UTF-8 left alone, numbers kept as written.
func contentDigest(value any) string {
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if enc.Encode(value) != nil {
		return ""
	}
	text := strings.TrimSuffix(b.String(), "\n")
	// Go escapes the line separators that Python leaves as characters.
	text = strings.NewReplacer(`\u2028`, "\u2028", `\u2029`, "\u2029").Replace(text)
	return fmt.Sprintf("%x", sha256.Sum256([]byte(text)))
}

func (l Ledger) event(ctx context.Context, q database.Queries, budget, action string, detail any, requestID *string) error {
	raw, err := json.Marshal(detail)
	if err != nil {
		return err
	}
	_, err = q.Exec(ctx, "INSERT INTO inference_budget_events(budget,request_id,at,action,detail) VALUES ($1,$2,$3,$4,$5)",
		budget, requestID, l.now(), action, string(raw))
	return err
}

// checkUnused: a lost definition must not let a fresh allowance inherit old
// endpoints or release historical holds.
func checkUnused(ctx context.Context, q database.Queries, name string) error {
	var used bool
	if err := q.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM inference_budget_bindings WHERE budget=$1
        UNION ALL SELECT 1 FROM inference_budget_reservations WHERE budget=$1
        UNION ALL SELECT 1 FROM inference_budget_events WHERE budget=$1)`, name).Scan(&used); err != nil {
		return err
	}
	if used {
		return unavailable("Existing budget records failed their integrity check")
	}
	return nil
}

// Create stores a new immutable budget and returns its summary.
func (l Ledger) Create(ctx context.Context, q database.Queries, in NewBudget) (Summary, error) {
	var exists bool
	if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM inference_budgets WHERE name=$1)", in.Name).Scan(&exists); err != nil {
		return Summary{}, err
	}
	if exists {
		return Summary{}, conflict("Budget names and allowances are immutable. Review a new budget.")
	}
	if err := checkUnused(ctx, q, in.Name); err != nil {
		return Summary{}, err
	}
	config := Config{in.Name, in.Project, in.MaxUSD.Text, in.ReservePerRequest.Text, in.MaxConcurrency, in.ApprovalRef}
	generic, _ := toGeneric(config)
	body := map[string]any{"config": config, "created_at": l.now(), "digest": contentDigest(generic)}
	raw, err := json.Marshal(body)
	if err != nil {
		return Summary{}, err
	}
	if _, err := q.Exec(ctx, "INSERT INTO inference_budgets(name,enabled,body) VALUES ($1,1,$2)", in.Name, string(raw)); err != nil {
		return Summary{}, err
	}
	if err := l.event(ctx, q, in.Name, "created", body, nil); err != nil {
		return Summary{}, err
	}
	return l.Get(ctx, q, in.Name)
}

func toGeneric(v any) (any, error) {
	raw, err := json.Marshal(v)
	if err != nil {
		return nil, err
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	var out any
	return out, dec.Decode(&out)
}

var errIntegrity = unavailable("Budget configuration failed its integrity check")

// Definition reads and verifies a stored budget. Only an absent row means
// setup is allowed; a broken record needs operator review.
func ReadDefinition(ctx context.Context, q database.Queries, name string) (Definition, error) {
	var enabled int64
	var raw string
	err := q.QueryRow(ctx, "SELECT enabled,body FROM inference_budgets WHERE name=$1", name).Scan(&enabled, &raw)
	if errors.Is(err, pgx.ErrNoRows) {
		if err := checkUnused(ctx, q, name); err != nil {
			return Definition{}, err
		}
		return Definition{}, ErrNotFound
	}
	if err != nil {
		return Definition{}, err
	}
	d, ok := verify(raw, name)
	if !ok {
		return Definition{}, errIntegrity
	}
	d.Enabled = enabled != 0
	return d, nil
}

func verify(raw, name string) (Definition, bool) {
	var d Definition
	var envelope struct {
		Config    json.RawMessage `json:"config"`
		CreatedAt string          `json:"created_at"`
		Digest    string          `json:"digest"`
	}
	if json.Unmarshal([]byte(raw), &envelope) != nil || len(envelope.Config) == 0 {
		return d, false
	}
	dec := json.NewDecoder(bytes.NewReader(envelope.Config))
	dec.DisallowUnknownFields()
	if dec.Decode(&d.Config) != nil {
		return d, false
	}
	generic, err := toGeneric(json.RawMessage(envelope.Config))
	if err != nil || d.Config.Name != name || contentDigest(generic) != envelope.Digest {
		return d, false
	}
	max, k1 := ParseUSD(d.Config.MaxUSD)
	reserve, k2 := ParseUSD(d.Config.ReservePerRequestUSD)
	if k1 != "" || k2 != "" || reserve.Micro <= 0 || reserve.Micro > max.Micro || d.Config.MaxConcurrency < 1 || d.Config.MaxConcurrency > 128 {
		return d, false
	}
	d.CreatedAt, d.Digest, d.maxMicro, d.reserveMicro = envelope.CreatedAt, envelope.Digest, max.Micro, reserve.Micro
	return d, true
}

// Summarize counts one budget's usage in the caller's snapshot.
func (l Ledger) Summarize(ctx context.Context, q database.Queries, name string) (Summary, error) {
	d, err := ReadDefinition(ctx, q, name)
	if err != nil {
		return Summary{}, err
	}
	t, err := usage(ctx, q, name)
	if err != nil {
		var c *Conflict
		if errors.As(err, &c) {
			return Summary{}, unavailable(c.Message)
		}
		return Summary{}, err
	}
	if t.missing != 0 {
		return Summary{}, unavailable("Incomplete inference budget accounting")
	}
	committed := t.held + t.charged
	available := max(0, d.maxMicro-committed)
	over := max(0, committed-d.maxMicro)
	return Summary{
		Definition: d, HeldUSD: Dollars(t.held), RecordedChargesUSD: Dollars(t.charged),
		AvailableUSD: Dollars(available), OverLimitUSD: Dollars(over),
		Requests: t.requests, UnknownEstimates: t.unknownEstimates, ReviewRequired: t.reviews, Pending: t.pending,
		CanDispatch: d.Enabled && available >= d.reserveMicro && t.pending < int64(d.Config.MaxConcurrency),
		Held:        t.held, Charged: t.charged, Available: available, OverLimit: over,
	}, nil
}

// Get is a read-only summary.
func (l Ledger) Get(ctx context.Context, q database.Queries, name string) (Summary, error) {
	return l.Summarize(ctx, q, name)
}

// List summarizes every budget, newest first.
func (l Ledger) List(ctx context.Context, q database.Queries) ([]Summary, error) {
	rows, err := q.Query(ctx, "SELECT name FROM inference_budgets ORDER BY rowid DESC")
	if err != nil {
		return nil, err
	}
	names, err := pgx.CollectRows(rows, pgx.RowTo[string])
	if err != nil {
		return nil, err
	}
	out := []Summary{}
	for _, name := range names {
		s, err := l.Summarize(ctx, q, name)
		if err != nil {
			return nil, err
		}
		out = append(out, s)
	}
	return out, nil
}

// Audit returns up to 200 events after a sequence number.
func (l Ledger) Audit(ctx context.Context, q database.Queries, name string, after int64) ([]Event, error) {
	if _, err := l.Summarize(ctx, q, name); err != nil {
		return nil, err
	}
	rows, err := q.Query(ctx, `SELECT seq,budget,request_id,at,action,detail,rowid FROM inference_budget_events
        WHERE budget=$1 AND seq>$2 ORDER BY seq LIMIT 200`, name, after)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Event{}
	for rows.Next() {
		var e Event
		var detail string
		if err := rows.Scan(&e.Seq, &e.Budget, &e.RequestID, &e.At, &e.Action, &detail, &e.Rowid); err != nil {
			return nil, err
		}
		e.Detail = json.RawMessage(detail)
		out = append(out, e)
	}
	return out, rows.Err()
}

// Held is a page of requests whose hold is not yet settled.
type Held struct {
	Items      []json.RawMessage `json:"items"`
	NextCursor *int64            `json:"next_cursor"`
}

// HeldRequests lists unsettled requests, 50 per page by reservation order.
func (l Ledger) HeldRequests(ctx context.Context, q database.Queries, name string, after int64) (Held, error) {
	if _, err := l.Summarize(ctx, q, name); err != nil {
		return Held{}, err
	}
	rows, err := q.Query(ctx, `SELECT b.rowid,r.body,r.id FROM inference_budget_reservations b
        JOIN inference_requests r ON r.id=b.request_id
        WHERE b.budget=$1 AND b.charge_micro IS NULL AND b.rowid>$2 ORDER BY b.rowid LIMIT 51`, name, after)
	if err != nil {
		return Held{}, err
	}
	type row struct {
		cursor   int64
		body, id string
	}
	list, err := pgx.CollectRows(rows, func(r pgx.CollectableRow) (row, error) {
		var x row
		return x, r.Scan(&x.cursor, &x.body, &x.id)
	})
	if err != nil {
		return Held{}, err
	}
	out := Held{Items: []json.RawMessage{}}
	for _, r := range list[:min(len(list), 50)] {
		var body map[string]json.RawMessage
		if json.Unmarshal([]byte(r.body), &body) != nil {
			return Held{}, unavailable("Incomplete inference budget accounting")
		}
		res, err := ReservationOf(ctx, q, r.id)
		if err != nil {
			return Held{}, err
		}
		body["budget"], _ = json.Marshal(res)
		item, _ := json.Marshal(body)
		out.Items = append(out.Items, item)
	}
	if len(list) > 50 {
		out.NextCursor = &list[49].cursor
	}
	return out, nil
}

// Bind attaches an endpoint to a budget. The binding is immutable.
func (l Ledger) Bind(ctx context.Context, q database.Queries, endpoint, budget string) error {
	if _, err := l.Summarize(ctx, q, budget); err != nil {
		return err
	}
	var bound bool
	if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM inference_budget_bindings WHERE endpoint=$1)", endpoint).Scan(&bound); err != nil {
		return err
	}
	if bound {
		return conflict("This endpoint already has an immutable budget binding")
	}
	if _, err := q.Exec(ctx, "INSERT INTO inference_budget_bindings(endpoint,budget) VALUES ($1,$2)", endpoint, budget); err != nil {
		return err
	}
	return l.event(ctx, q, budget, "endpoint_bound", map[string]string{"endpoint": endpoint}, nil)
}

// ForEndpoint returns the budget bound to an endpoint, or nil when unbound.
func (l Ledger) ForEndpoint(ctx context.Context, q database.Queries, endpoint string) (*Summary, error) {
	var name string
	err := q.QueryRow(ctx, "SELECT budget FROM inference_budget_bindings WHERE endpoint=$1", endpoint).Scan(&name)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	s, err := l.Summarize(ctx, q, name)
	return &s, err
}

// Reserve holds the per-request allowance for each request before dispatch.
// Call it in the same write transaction that read the summary: the workspace
// write lock is what makes concurrent admissions add up.
func (l Ledger) Reserve(ctx context.Context, q database.Queries, budget *Summary, requestIDs []string) (map[string]string, error) {
	if budget == nil {
		return nil, &RequestError{403, "Attach a reviewed inference budget first.", "missing_budget"}
	}
	if !budget.Enabled {
		return nil, &RequestError{403, "This inference budget is paused. Review charges before resuming.", "budget_paused"}
	}
	n := int64(len(requestIDs))
	if budget.Available < n*budget.reserveMicro {
		return nil, &RequestError{429, "This budget has insufficient available funds for the next request hold.", "budget_request_allowance"}
	}
	if budget.Pending+n > int64(budget.Config.MaxConcurrency) {
		return nil, &RequestError{429, "This budget is at its shared concurrency limit.", "budget_busy"}
	}
	held := budget.reserveMicro
	for _, id := range requestIDs {
		if _, err := q.Exec(ctx, "INSERT INTO inference_budget_reservations(request_id,budget,reserved_micro,held_micro) VALUES ($1,$2,$3,$3)",
			id, budget.Config.Name, held); err != nil {
			return nil, err
		}
	}
	detail := map[string]string{"name": budget.Config.Name, "digest": budget.Digest, "reserved_usd": Dollars(held)}
	for i := range requestIDs {
		if err := l.event(ctx, q, budget.Config.Name, "reserved", detail, &requestIDs[i]); err != nil {
			return nil, err
		}
	}
	return detail, nil
}

// Estimate raises a hold to a request's estimated exposure and pauses the
// budget when the estimate exceeds its reservation. It never lowers a hold.
func (l Ledger) Estimate(ctx context.Context, q database.Queries, requestID, cost string) error {
	if cost == "" {
		return nil
	}
	exposure, err := CeilMicro(cost)
	if err != nil {
		return err
	}
	var budget string
	var reserved, held int64
	err = q.QueryRow(ctx, "SELECT budget,reserved_micro,held_micro FROM inference_budget_reservations WHERE request_id=$1 FOR UPDATE", requestID).
		Scan(&budget, &reserved, &held)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil // Historical requests have no budget accounting.
	}
	if err != nil {
		return err
	}
	overrun := exposure > reserved
	if _, err := q.Exec(ctx, "UPDATE inference_budget_reservations SET estimated_usd=$1, held_micro=$2, review_required=$3 WHERE request_id=$4",
		cost, max(held, exposure), boolInt(overrun), requestID); err != nil {
		return err
	}
	if !overrun {
		return nil
	}
	if _, err := q.Exec(ctx, "UPDATE inference_budgets SET enabled=0 WHERE name=$1", budget); err != nil {
		return err
	}
	return l.event(ctx, q, budget, "estimate_overrun", map[string]string{"estimated_usd": cost}, &requestID)
}

func boolInt(b bool) int {
	if b {
		return 1
	}
	return 0
}

// ReservationOf reads one request's hold, or nil for a historical request.
func ReservationOf(ctx context.Context, q database.Queries, requestID string) (*Reservation, error) {
	var r Reservation
	var estimated *string
	var review int64
	err := q.QueryRow(ctx, `SELECT budget,reserved_micro,held_micro,charge_micro,estimated_usd,review_required,revision
        FROM inference_budget_reservations WHERE request_id=$1`, requestID).
		Scan(&r.Name, &r.reservedMicro, &r.held, &r.charge, &estimated, &review, &r.Revision)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	r.ReservedUSD, r.HeldUSD = Dollars(r.reservedMicro), Dollars(r.held)
	if r.charge != nil {
		c := Dollars(*r.charge)
		r.RecordedChargeUSD = &c
	}
	r.EstimatedUSD, r.ReviewRequired = estimated, review != 0
	return &r, nil
}

// Reconcile settles a finished request's hold into an explicit, evidenced
// charge. ExpectedRevision makes it safe to repeat: a duplicate, stale or
// concurrent settlement is refused and changes nothing, so no amount is ever
// counted twice. A charge above the reservation, or one that leaves the budget
// over its limit, pauses the budget.
func (l Ledger) Reconcile(ctx context.Context, q database.Queries, requestID string, charge Charge) (*Reservation, error) {
	var budget, status string
	var revision int64
	var reserved int64
	err := q.QueryRow(ctx, `SELECT b.budget,b.reserved_micro,b.revision,r.status FROM inference_budget_reservations b
        JOIN inference_requests r ON r.id=b.request_id WHERE b.request_id=$1 FOR UPDATE OF b`, requestID).
		Scan(&budget, &reserved, &revision, &status)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	if status == "pending" {
		return nil, conflict("Check that the runner has stopped and acknowledge the unknown outcome first")
	}
	if revision != charge.ExpectedRevision {
		return nil, conflict("Charge revision changed. Reload the request before reconciling again.")
	}
	before, err := ReservationOf(ctx, q, requestID)
	if err != nil {
		return nil, err
	}
	if _, err := q.Exec(ctx, `UPDATE inference_budget_reservations SET held_micro=0, charge_micro=$1,
        review_required=0, revision=revision+1 WHERE request_id=$2`, charge.ChargeUSD.Micro, requestID); err != nil {
		return nil, err
	}
	summary, err := l.Summarize(ctx, q, budget)
	if err != nil {
		return nil, err
	}
	if charge.ChargeUSD.Micro > reserved || summary.OverLimit > 0 {
		if _, err := q.Exec(ctx, "UPDATE inference_budgets SET enabled=0 WHERE name=$1", budget); err != nil {
			return nil, err
		}
	}
	after, err := ReservationOf(ctx, q, requestID)
	if err != nil {
		return nil, err
	}
	detail := map[string]any{"before": before, "after": after, "evidence_ref": charge.EvidenceRef,
		"recorded_by": "operator", "provider_verified": false}
	return after, l.event(ctx, q, budget, "charge_reconciled", detail, &requestID)
}

// SetState pauses or resumes a budget. Resuming needs every overrun reconciled
// and the excess resolved.
func (l Ledger) SetState(ctx context.Context, q database.Queries, name string, enabled bool, reason string) (Summary, error) {
	current, err := l.Summarize(ctx, q, name)
	if err != nil {
		return Summary{}, err
	}
	if enabled && (current.ReviewRequired > 0 || current.OverLimit > 0) {
		return Summary{}, conflict("Reconcile overrun requests and resolve the excess before resuming this budget")
	}
	if _, err := q.Exec(ctx, "UPDATE inference_budgets SET enabled=$1 WHERE name=$2", boolInt(enabled), name); err != nil {
		return Summary{}, err
	}
	action := "paused"
	if enabled {
		action = "resumed"
	}
	if err := l.event(ctx, q, name, action, map[string]string{"reason": reason}, nil); err != nil {
		return Summary{}, err
	}
	return l.Summarize(ctx, q, name)
}

// Write runs fn in a workspace write transaction after making sure the daily
// index is complete. Every function above that changes reservations, requests
// or events belongs inside it: the workspace lock serializes admissions and
// settlements, so concurrent callers cannot spend the same funds twice.
func (l Ledger) Write(ctx context.Context, db *database.DB, schema string, fn func(database.Queries) error) error {
	return db.Write(ctx, schema, func(q database.Queries) error {
		if err := BeginWrite(ctx, q); err != nil {
			return err
		}
		return fn(q)
	})
}
