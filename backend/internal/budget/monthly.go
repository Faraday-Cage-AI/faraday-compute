package budget

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math/big"
	"regexp"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// Monthly limits across one workspace's existing compute and inference
// ledgers. Policy, usage and admission read the same snapshot: there is no
// third copy of the money to synchronise or release when a provider call fails.

// ProjectLimit caps one project inside the workspace limit.
type ProjectLimit struct {
	Project  string  `json:"project"`
	LimitUSD Decimal `json:"-"`
}

// Policy is a workspace's monthly limit.
type Policy struct {
	LimitUSD          Decimal
	ResetDay          int
	StorageReserveUSD Decimal
	ArchiveRate       *string // USD per GiB-month, up to eight places; nil turns reserves off
	Projects          []ProjectLimit
}

// Change is a Policy with the concurrency checks a save carries.
type Change struct {
	Policy
	ArchiveRateGiven   bool
	ExpectedProfile    *string
	ExpectedProfileSet bool
	ExpectedRevision   int64
}

var rateShape = regexp.MustCompile(`^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$`)

// Check applies the model validator: every limit sits inside the workspace's.
func (p Policy) Check() string {
	if p.ArchiveRate != nil && archiveHundredths(*p.ArchiveRate).Sign() == 0 {
		return "Use a positive archive rate or null to turn off automatic reserves"
	}
	if p.StorageReserveUSD.Micro > p.LimitUSD.Micro {
		return "Storage reserve exceeds the workspace limit"
	}
	for _, project := range p.Projects {
		if project.LimitUSD.Micro > p.LimitUSD.Micro {
			return "Project limits cannot exceed the workspace limit"
		}
	}
	seen := map[string]bool{}
	for _, project := range p.Projects {
		if seen[project.Project] {
			return "Each project can have only one monthly limit"
		}
		seen[project.Project] = true
	}
	return ""
}

func (p Policy) stored() ([]byte, error) {
	type project struct {
		Project  string `json:"project"`
		LimitUSD string `json:"limit_usd"`
	}
	projects := []project{}
	for _, l := range p.Projects {
		projects = append(projects, project{l.Project, l.LimitUSD.Text})
	}
	return json.Marshal(struct {
		LimitUSD          string    `json:"limit_usd"`
		ResetDay          int       `json:"reset_day"`
		StorageReserveUSD string    `json:"storage_reserve_usd"`
		ArchiveRate       *string   `json:"archive_usd_per_gib_month"`
		Projects          []project `json:"projects"`
	}{p.LimitUSD.Text, p.ResetDay, p.StorageReserveUSD.Text, p.ArchiveRate, projects})
}

func loadPolicy(raw string) (Policy, error) {
	var stored struct {
		LimitUSD          string  `json:"limit_usd"`
		ResetDay          int     `json:"reset_day"`
		StorageReserveUSD string  `json:"storage_reserve_usd"`
		ArchiveRate       *string `json:"archive_usd_per_gib_month"`
		Projects          []struct {
			Project  string `json:"project"`
			LimitUSD string `json:"limit_usd"`
		} `json:"projects"`
	}
	if err := json.Unmarshal([]byte(raw), &stored); err != nil {
		return Policy{}, conflict(incomplete)
	}
	p := Policy{ResetDay: stored.ResetDay, ArchiveRate: stored.ArchiveRate}
	var k1, k2 string
	p.LimitUSD, k1 = ParseUSD(stored.LimitUSD)
	p.StorageReserveUSD, k2 = ParseUSD(stored.StorageReserveUSD)
	if k1 != "" || k2 != "" || p.ResetDay < 1 || p.ResetDay > 31 {
		return Policy{}, conflict(incomplete)
	}
	for _, l := range stored.Projects {
		d, kind := ParseUSD(l.LimitUSD)
		if kind != "" {
			return Policy{}, conflict(incomplete)
		}
		p.Projects = append(p.Projects, ProjectLimit{l.Project, d})
	}
	return p, nil
}

// BudgetExceeded refuses work a cap cannot cover.
type BudgetExceeded struct {
	Scope               string
	Available, Required int64
	OverLimitUSD        string
	conflict            *Conflict
}

func newExceeded(scope string, available, required int64, over string) *BudgetExceeded {
	return &BudgetExceeded{scope, available, required, over, &Conflict{Message: fmt.Sprintf(
		"Monthly %s budget has $%s available. This needs $%s. Ask a workspace admin to review Budgets.",
		scope, Dollars(available), Dollars(required))}}
}

func (e *BudgetExceeded) Error() string { return e.conflict.Message }
func (e *BudgetExceeded) Unwrap() error { return e.conflict }

// Monthly reads and writes the workspace policy.
type Monthly struct {
	Now func() time.Time
}

func (m Monthly) now() time.Time {
	if m.Now != nil {
		return m.Now().UTC()
	}
	return time.Now().UTC()
}

func (m Monthly) today() time.Time {
	n := m.now()
	return time.Date(n.Year(), n.Month(), n.Day(), 0, 0, 0, 0, time.UTC)
}

func anchor(month time.Time, day int) time.Time {
	last := time.Date(month.Year(), month.Month()+1, 0, 0, 0, 0, 0, time.UTC).Day()
	return time.Date(month.Year(), month.Month(), min(day, last), 0, 0, 0, 0, time.UTC)
}

// Boundaries are UTC midnights. The 31st falls on the last day of shorter months.
func Boundaries(day int, at time.Time) (time.Time, time.Time) {
	first := time.Date(at.Year(), at.Month(), 1, 0, 0, 0, 0, time.UTC)
	current := anchor(first, day)
	if at.Before(current) {
		return anchor(first.AddDate(0, 0, -1), day), current
	}
	return current, anchor(first.AddDate(0, 0, 32), day)
}

type version struct {
	revision                      int64
	changedAt, actor, periodStart string
	resetDay                      int
	policy                        string
}

func latest(ctx context.Context, q database.Queries) (*version, error) {
	var v version
	err := q.QueryRow(ctx, `SELECT revision,changed_at,actor,period_start,reset_day,policy FROM workspace_budget_versions
        ORDER BY revision DESC LIMIT 1`).Scan(&v.revision, &v.changedAt, &v.actor, &v.periodStart, &v.resetDay, &v.policy)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return &v, err
}

func parseDay(s string) time.Time {
	t, err := time.Parse("2006-01-02", s[:min(10, len(s))])
	if err != nil {
		return time.Time{}
	}
	return t
}

// period: a reset-day edit must not discard charges already in the open period.
func (v *version) period(at time.Time) (time.Time, time.Time) {
	start, end := Boundaries(v.resetDay, at)
	if !start.After(parseDay(v.changedAt)) {
		start = parseDay(v.periodStart)
	}
	return start, end
}

// editPeriod: a first cap starts on its selected day. Edits keep the open period's spend.
func editPeriod(v *version, day int, at time.Time) (time.Time, time.Time) {
	if v != nil && v.resetDay == day {
		return v.period(at)
	}
	start, end := Boundaries(day, at)
	if v != nil {
		start, _ = v.period(at)
	}
	return start, end
}

type entry struct {
	project, kind string
	held          int64
	charged       *int64
	terminal      bool
}

var terminalPhases = []string{"stopped", "failed", "evaluation_failed", "artifact_ready"}

// entries counts outstanding holds of any age and the final amount of each
// charge posted or corrected since the reset. A correction replaces a charge.
// A run admitted by the Go operator (run_orders) has no managed_runs row; its
// project and phase come from its own record.
func entries(ctx context.Context, q database.Queries, start time.Time) ([]entry, error) {
	var out []entry
	rows, err := q.Query(ctx, `
        SELECT COALESCE(json_extract(p.body, '$.project'), o.project),
               CASE WHEN h.stage='serving' AND
                   json_extract(r.body, '$.serving_from.evaluation_only') IS NOT NULL
                   THEN 'evaluation' ELSE h.stage END,
               h.held_micro, h.charge_micro, COALESCE(r.phase, o.phase)
        FROM managed_compute_holds h
        LEFT JOIN managed_runs r ON r.id=h.run_id
        LEFT JOIN run_orders o ON o.id=h.run_id
        LEFT JOIN managed_profiles p ON p.name=r.profile AND p.tenant=r.tenant
        WHERE h.held_micro>0 OR (h.run_id,h.stage) IN (
            SELECT run_id, json_extract(detail, '$.stage')
            FROM managed_events WHERE action='charge_reconciled' AND at>=$1
        )`, start.Format("2006-01-02"))
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var project, phase *string
		var e entry
		if err := rows.Scan(&project, &e.kind, &e.held, &e.charged, &phase); err != nil {
			rows.Close()
			return nil, err
		}
		if project != nil {
			e.project = *project
		}
		e.terminal = phase != nil && slices.Contains(terminalPhases, *phase)
		out = append(out, e)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	inference, err := inferenceEntries(ctx, q, start)
	return append(out, inference...), err
}

func inferenceEntries(ctx context.Context, q database.Queries, start time.Time) ([]entry, error) {
	day := start.Format("2006-01-02")
	ready, err := dailyReady(ctx, q)
	if err != nil {
		return nil, err
	}
	var out []entry
	if ready {
		rows, err := q.Query(ctx, `SELECT json_extract(b.body,'$.config.project'), d.day,
            d.held_units, d.held_fraction, d.charged_units, d.charged_fraction, d.invalid
            FROM inference_budget_days d LEFT JOIN inference_budgets b ON b.name=d.budget
            WHERE d.requests>0 AND (d.day>=$1 OR d.held_units>0 OR d.held_fraction>0 OR d.invalid>0)`, day)
		if err != nil {
			return nil, err
		}
		defer rows.Close()
		for rows.Next() {
			var project *string
			var at string
			var hu, hf, cu, cf, invalid int64
			if err := rows.Scan(&project, &at, &hu, &hf, &cu, &cf, &invalid); err != nil {
				return nil, err
			}
			if invalid != 0 {
				return nil, conflict(incomplete)
			}
			name := ""
			if project != nil {
				name = *project
			}
			if held := hu*1_000_000 + hf; held != 0 {
				out = append(out, entry{project: name, kind: "inference", held: held})
			}
			if at >= day {
				charged := cu*1_000_000 + cf
				out = append(out, entry{project: name, kind: "inference", charged: &charged})
			}
		}
		return out, rows.Err()
	}
	// A corrected request can have several events. Select its current row once.
	// Keep holds and charges separate so one request with both still fails validation.
	rows, err := q.Query(ctx, `
        WITH totals AS (
            SELECT budget, SUM(held_micro) AS held, SUM(charge_micro) AS charged,
                   -- A group of holds has no charges, so MIN(charge_micro) is NULL.
                   COALESCE(MIN(held_micro)<0 OR MIN(charge_micro)<0, false) AS invalid
            FROM inference_budget_reservations
            WHERE held_micro>0 OR request_id IN (
                SELECT request_id FROM inference_budget_events
                WHERE action='charge_reconciled' AND at>=$1)
            GROUP BY budget, charge_micro IS NULL
        )
        SELECT json_extract(b.body,'$.config.project'), COALESCE(t.held,0)::bigint, t.charged::bigint, t.invalid
        FROM totals t LEFT JOIN inference_budgets b ON b.name=t.budget`, day)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var project *string
		var held int64
		var charged *int64
		var invalid bool
		if err := rows.Scan(&project, &held, &charged, &invalid); err != nil {
			return nil, err
		}
		if invalid {
			return nil, conflict(incomplete)
		}
		e := entry{kind: "inference", held: held, charged: charged}
		if project != nil {
			e.project = *project
		}
		out = append(out, e)
	}
	return out, rows.Err()
}

// --- Archive reserves ---------------------------------------------------------

const gib = int64(1) << 30

func archiveHundredths(rate string) *big.Int {
	whole, frac, _ := strings.Cut(rate, ".")
	frac += strings.Repeat("0", 8-len(frac))
	n, _ := new(big.Int).SetString(whole+frac, 10)
	return n
}

// archivePrice is one month, rounded up once per limit.
func archivePrice(size int64, rate string) int64 {
	if rate == "" {
		return 0
	}
	h := archiveHundredths(rate)
	denominator := big.NewInt(gib * 100)
	n := new(big.Int).Mul(big.NewInt(size), h)
	n.Add(n, denominator).Sub(n, big.NewInt(1)).Div(n, denominator)
	return n.Int64()
}

type archives struct {
	perProject                             map[string]int64
	published, pending, verified, awaiting int64
}

func archiveTotals(ctx context.Context, q database.Queries) (archives, error) {
	a := archives{perProject: map[string]int64{}}
	var missing bool
	if err := q.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM managed_compute_holds h LEFT JOIN managed_archive_holds a
        ON h.run_id=a.run_id WHERE h.stage='training' AND a.run_id IS NULL)`).Scan(&missing); err != nil {
		return a, err
	}
	if missing {
		return a, conflict("Incomplete archive accounting. Ask the operator to check the managed journal.")
	}
	rows, err := q.Query(ctx, `SELECT project, SUM(bytes)::bigint, verified, COUNT(*) FROM managed_archive_holds
        WHERE bytes>0 GROUP BY project, verified`)
	if err != nil {
		return a, err
	}
	defer rows.Close()
	for rows.Next() {
		var project string
		var size, verified, count int64
		if err := rows.Scan(&project, &size, &verified, &count); err != nil {
			return a, err
		}
		a.perProject[project] += size
		if verified != 0 {
			a.published += size
			a.verified += count
		} else {
			a.pending += size
			a.awaiting += count
		}
	}
	return a, rows.Err()
}

// --- Snapshot ---------------------------------------------------------------------

type pair struct{ held, charged int64 }

func amounts(p pair, limit *int64, reserve int64) map[string]any {
	out := map[string]any{"held_usd": Dollars(p.held), "recorded_usd": Dollars(p.charged)}
	if limit != nil {
		available := *limit - p.held - p.charged - reserve
		status := "ok"
		if available <= 0 {
			status = "exhausted"
		} else if available*5 <= *limit {
			status = "near"
		}
		out["limit_usd"] = Dollars(*limit)
		out["available_usd"] = Dollars(max(0, available))
		out["over_limit_usd"] = Dollars(max(0, -available))
		out["status"] = status
	}
	return out
}

// SnapshotOptions picks the extra detail a snapshot carries. Detail is for
// workspace admins: keep it off the admission and notice paths.
type SnapshotOptions struct {
	History         bool
	At              *time.Time
	PreviewDay      int
	IncludeArchives bool
	IncludeProjects bool
}

type ordered struct {
	keys []string
	m    map[string]*pair
}

func (o *ordered) at(key string) *pair {
	if o.m == nil {
		o.m = map[string]*pair{}
	}
	if p, ok := o.m[key]; ok {
		return p
	}
	o.keys = append(o.keys, key)
	o.m[key] = &pair{}
	return o.m[key]
}

// Snapshot sums policy, holds and charges in the caller's transaction.
func (m Monthly) Snapshot(ctx context.Context, q database.Queries, o SnapshotOptions) (map[string]any, error) {
	at := m.today()
	if o.At != nil {
		at = *o.At
	}
	row, err := latest(ctx, q)
	if err != nil {
		return nil, err
	}
	var policy *Policy
	if row != nil {
		p, err := loadPolicy(row.policy)
		if err != nil {
			return nil, err
		}
		policy = &p
	}
	day := 1
	if policy != nil {
		day = policy.ResetDay
	}
	if o.PreviewDay != 0 {
		day = o.PreviewDay
	}
	start, end := editPeriod(row, day, at)
	list, err := entries(ctx, q, start)
	if err != nil {
		return nil, err
	}
	byProject, byKind := &ordered{}, &ordered{}
	activity := map[string]map[string]*pair{}
	finished := map[string]int64{}
	var held, charged int64
	for _, e := range list {
		charge := int64(0)
		if e.charged != nil {
			charge = *e.charged
		}
		if e.project == "" || e.held < 0 || e.charged != nil && (*e.charged < 0 || e.held != 0) {
			return nil, conflict(incomplete)
		}
		for _, p := range []*pair{byProject.at(e.project), byKind.at(e.kind)} {
			p.held += e.held
			p.charged += charge
		}
		if o.IncludeProjects {
			if activity[e.project] == nil {
				activity[e.project] = map[string]*pair{}
			}
			if activity[e.project][e.kind] == nil {
				activity[e.project][e.kind] = &pair{}
			}
			activity[e.project][e.kind].held += e.held
			activity[e.project][e.kind].charged += charge
			if e.terminal {
				finished[e.project] += e.held
			}
		}
		held += e.held
		charged += charge
	}
	var fixed int64
	rate := ""
	if policy != nil {
		fixed = policy.StorageReserveUSD.Micro
		if policy.ArchiveRate != nil {
			rate = *policy.ArchiveRate
		}
	}
	var reserved int64
	archive := map[string]any{}
	var sizes map[string]int64
	unavailableArchive := false
	if rate != "" || o.IncludeArchives {
		a, err := archiveTotals(ctx, q)
		var c *Conflict
		switch {
		case errors.As(err, &c):
			if rate != "" {
				return nil, err
			}
			unavailableArchive = true
			archive["archive_accounting_unavailable"] = true
		case err != nil:
			return nil, err
		default:
			sizes = a.perProject
			total := a.published + a.pending
			reserved = archivePrice(total, rate)
			if rate != "" {
				archive["archive_usd_per_gib_month"] = rate
			} else {
				archive["archive_usd_per_gib_month"] = nil
			}
			archive["archive_bytes"] = total
			archive["archive_pending_bytes"] = a.pending
			archive["verified_archives"] = a.verified
			archive["pending_archives"] = a.awaiting
			archive["archive_reserve_usd"] = Dollars(reserved)
		}
	}
	var limit *int64
	if policy != nil {
		limit = &policy.LimitUSD.Micro
	}
	result := amounts(pair{held, charged}, limit, fixed+reserved)
	for k, v := range archive {
		result[k] = v
	}
	revision := int64(0)
	if row != nil {
		revision = row.revision
	}
	usage := map[string]any{}
	for _, k := range byKind.keys {
		usage[k] = amounts(*byKind.m[k], nil, 0)
	}
	projects := []map[string]any{}
	if policy != nil {
		for _, p := range policy.Projects {
			size := sizes[p.Project]
			price := archivePrice(size, rate)
			entry := amounts(*byProject.at(p.Project), &p.LimitUSD.Micro, price)
			entry["project"] = p.Project
			if rate != "" {
				entry["archive_bytes"], entry["archive_reserve_usd"] = size, Dollars(price)
			}
			projects = append(projects, entry)
		}
	}
	result["revision"], result["reset_day"] = revision, day
	result["period_start"], result["next_reset"] = start.Format("2006-01-02"), end.Format("2006-01-02")
	result["storage_reserve_usd"], result["usage"], result["projects"] = Dollars(fixed), usage, projects
	if o.IncludeProjects {
		result["project_usage"] = projectUsage(byProject, activity, finished, sizes, rate)
		var pending int64
		for _, v := range finished {
			pending += v
		}
		inference := int64(0)
		if p := byKind.m["inference"]; p != nil {
			inference = p.held
		}
		result["finished_compute_held_usd"] = Dollars(pending)
		result["active_compute_held_usd"] = Dollars(held - pending - inference)
		if unavailableArchive {
			for _, item := range result["project_usage"].([]map[string]any) {
				delete(item, "archive_bytes")
				delete(item, "archive_reserve_usd")
			}
		}
	}
	if o.History {
		rows, err := q.Query(ctx, `SELECT revision,changed_at,actor,policy FROM workspace_budget_versions ORDER BY revision DESC LIMIT 10`)
		if err != nil {
			return nil, err
		}
		history := []map[string]any{}
		for rows.Next() {
			var rev int64
			var changed, actor, policy string
			if err := rows.Scan(&rev, &changed, &actor, &policy); err != nil {
				rows.Close()
				return nil, err
			}
			history = append(history, map[string]any{"revision": rev, "changed_at": changed, "actor": actor, "policy": json.RawMessage(policy)})
		}
		if err := rows.Err(); err != nil {
			return nil, err
		}
		result["history"] = history
	}
	return result, nil
}

// projectUsage includes uncapped projects, even those with only retained archives.
func projectUsage(by *ordered, activity map[string]map[string]*pair, finished map[string]int64, sizes map[string]int64, rate string) []map[string]any {
	names := map[string]bool{}
	for _, k := range by.keys {
		names[k] = true
	}
	for k := range sizes {
		names[k] = true
	}
	committed := func(project string) int64 {
		p := pair{}
		if v := by.m[project]; v != nil {
			p = *v
		}
		return p.held + p.charged + archivePrice(sizes[project], rate)
	}
	list := make([]string, 0, len(names))
	for k := range names {
		list = append(list, k)
	}
	sort.Slice(list, func(i, j int) bool {
		if a, b := committed(list[i]), committed(list[j]); a != b {
			return a > b
		}
		return list[i] < list[j]
	})
	rows := []map[string]any{}
	for _, project := range list {
		size := sizes[project]
		p := pair{}
		if v := by.m[project]; v != nil {
			p = *v
		}
		var compute int64
		usage := map[string]any{}
		for kind, v := range activity[project] {
			usage[kind] = amounts(*v, nil, 0)
			if kind != "inference" {
				compute += v.held
			}
		}
		row := amounts(p, nil, 0)
		row["project"], row["usage"] = project, usage
		row["active_compute_held_usd"] = Dollars(compute - finished[project])
		row["finished_compute_held_usd"] = Dollars(finished[project])
		row["archive_bytes"], row["archive_reserve_usd"] = size, Dollars(archivePrice(size, rate))
		rows = append(rows, row)
	}
	return rows
}

// Read is a consistent report in the caller's snapshot.
func (m Monthly) Read(ctx context.Context, q database.Queries, history, includeProjects bool) (map[string]any, error) {
	return m.Snapshot(ctx, q, SnapshotOptions{History: history, IncludeArchives: true, IncludeProjects: includeProjects})
}

// Preview shows what is already committed in a proposed period, without writing a policy.
func (m Monthly) Preview(ctx context.Context, q database.Queries, resetDay int, includeProjects bool) (map[string]any, error) {
	info, err := m.Snapshot(ctx, q, SnapshotOptions{PreviewDay: resetDay, IncludeArchives: true, IncludeProjects: includeProjects})
	if err != nil {
		return nil, err
	}
	keys := []string{"revision", "reset_day", "period_start", "next_reset", "held_usd", "recorded_usd"}
	if n, _ := info["archive_bytes"].(int64); n != 0 {
		keys = append(keys, "archive_bytes")
	}
	if includeProjects {
		keys = append(keys, "project_usage")
		if _, ok := info["archive_accounting_unavailable"]; ok {
			keys = append(keys, "archive_accounting_unavailable")
		}
	}
	out := map[string]any{}
	for _, k := range keys {
		out[k] = info[k]
	}
	return out, nil
}

func available(item map[string]any) int64 {
	d, _ := ParseUSD(item["available_usd"].(string))
	return d.Micro
}

// Alert is the nearest-to-exhausted cap, or nil when every cap is healthy.
func (m Monthly) Alert(ctx context.Context, q database.Queries) (map[string]any, error) {
	row, err := latest(ctx, q)
	if err != nil || row == nil {
		return nil, err
	}
	info, err := m.Snapshot(ctx, q, SnapshotOptions{})
	if err != nil {
		return nil, err
	}
	warnings := []map[string]any{}
	for _, item := range append([]map[string]any{info}, info["projects"].([]map[string]any)...) {
		if item["status"] != "ok" {
			warnings = append(warnings, item)
		}
	}
	if len(warnings) == 0 {
		return nil, nil
	}
	top := warnings[0]
	for _, w := range warnings[1:] {
		if available(w) < available(top) {
			top = w
		}
	}
	var project any
	if p, ok := top["project"]; ok {
		project = p
	}
	return map[string]any{"status": top["status"], "available_usd": top["available_usd"], "project": project,
		"next_reset": info["next_reset"], "other_alerts": len(warnings) - 1}, nil
}

// Compute is the part of a report that comes from the managed compute profile.
// It is nil until managed training moves to Go.
type Compute interface {
	Overlay(ctx context.Context, q database.Queries) (map[string]any, error)
}

// Save writes a new policy revision. Authorize runs in the same transaction,
// after the write lock, so a removed administrator cannot save.
func (m Monthly) Save(ctx context.Context, q database.Queries, change Change, actor string, compute Compute, authorize func(database.Queries) error) (map[string]any, error) {
	policy, err := change.Policy.stored()
	if err != nil {
		return nil, err
	}
	if authorize != nil {
		if err := authorize(q); err != nil {
			return nil, err
		}
	}
	row, err := latest(ctx, q)
	if err != nil {
		return nil, err
	}
	current := int64(0)
	if row != nil {
		current = row.revision
	}
	if change.ExpectedRevision != current {
		return nil, conflict("This budget changed. Reload Budgets before saving again.")
	}
	if row != nil && !change.ArchiveRateGiven {
		var old struct {
			Rate *string `json:"archive_usd_per_gib_month"`
		}
		if json.Unmarshal([]byte(row.policy), &old) == nil && old.Rate != nil && *old.Rate != "" {
			return nil, conflict("Include the current archive rate or explicitly set it to null.")
		}
	}
	// Check the reviewed destination in the same transaction as the revision.
	overlay := map[string]any{}
	if compute != nil {
		if overlay, err = compute.Overlay(ctx, q); err != nil {
			return nil, err
		}
	}
	if change.ExpectedProfileSet {
		var digest *string
		if profile, ok := overlay["compute_profile"].(map[string]any); ok {
			if s, ok := profile["profile_sha256"].(string); ok {
				digest = &s
			}
		}
		if digest == nil && change.ExpectedProfile != nil || digest != nil && (change.ExpectedProfile == nil || *digest != *change.ExpectedProfile) {
			return nil, conflict("Compute profile changed. Reload Budgets before saving again.")
		}
	}
	stamp := m.now()
	at := time.Date(stamp.Year(), stamp.Month(), stamp.Day(), 0, 0, 0, 0, time.UTC)
	start, _ := editPeriod(row, change.ResetDay, at)
	if _, err := q.Exec(ctx, `INSERT INTO workspace_budget_versions(changed_at,actor,period_start,reset_day,policy) VALUES ($1,$2,$3,$4,$5)`,
		stamp.Format("2006-01-02T15:04:05.000000+00:00"), actor, start.Format("2006-01-02"), change.ResetDay, string(policy)); err != nil {
		return nil, err
	}
	report, err := m.Snapshot(ctx, q, SnapshotOptions{History: true, At: &at, IncludeArchives: true, IncludeProjects: true})
	if err != nil {
		return nil, err
	}
	for k, v := range overlay {
		report[k] = v
	}
	return report, nil
}

// ArchiveAllowance is a stable upper bound for a reviewed run, unaffected by
// other projects' rounding.
func (m Monthly) ArchiveAllowance(ctx context.Context, q database.Queries, size int64) (int64, error) {
	if size == 0 {
		return 0, nil
	}
	row, err := latest(ctx, q)
	if err != nil || row == nil {
		return 0, err
	}
	p, err := loadPolicy(row.policy)
	if p.ArchiveRate == nil || err != nil {
		return 0, err
	}
	return archivePrice(size, *p.ArchiveRate), nil
}

// FundingBlocks checks every applicable cap once. Admission stops at the first.
// It is safe in previews. Call it under the write lock before dispatch.
func (m Monthly) FundingBlocks(ctx context.Context, q database.Queries, required map[string]int64, archiveBytes int64) ([]error, error) {
	row, err := latest(ctx, q)
	if err != nil || row == nil {
		return nil, err
	}
	summary, err := m.Snapshot(ctx, q, SnapshotOptions{})
	if err != nil {
		return nil, err
	}
	rate, _ := summary["archive_usd_per_gib_month"].(string)
	increase := func(scope map[string]any) int64 {
		if rate == "" || archiveBytes == 0 {
			return 0
		}
		before, _ := scope["archive_bytes"].(int64)
		return archivePrice(before+archiveBytes, rate) - archivePrice(before, rate)
	}
	if archiveBytes != 0 && len(required) != 1 {
		return nil, conflict("A new archive must belong to one project")
	}
	var sum int64
	for _, v := range required {
		sum += v
	}
	var blocks []error
	total := sum + increase(summary)
	if total > available(summary) {
		blocks = append(blocks, newExceeded("workspace", available(summary), total, summary["over_limit_usd"].(string)))
	}
	for _, project := range summary["projects"].([]map[string]any) {
		need, ok := required[project["project"].(string)]
		if !ok {
			continue
		}
		if amount := need + increase(project); amount > available(project) {
			blocks = append(blocks, newExceeded("project", available(project), amount, project["over_limit_usd"].(string)))
		}
	}
	return blocks, nil
}

// RequireFunds refuses admission when any cap cannot cover the request.
func (m Monthly) RequireFunds(ctx context.Context, q database.Queries, required map[string]int64, archiveBytes int64) error {
	blocks, err := m.FundingBlocks(ctx, q, required, archiveBytes)
	if err != nil || len(blocks) == 0 {
		return err
	}
	return blocks[0]
}

// CurrentLimits are the monthly balances in microdollars. An unset policy adds
// no restrictions: the workspace balance is nil.
func (m Monthly) CurrentLimits(ctx context.Context, q database.Queries) (*int64, map[string]int64, error) {
	row, err := latest(ctx, q)
	if err != nil || row == nil {
		return nil, map[string]int64{}, err
	}
	summary, err := m.Snapshot(ctx, q, SnapshotOptions{})
	if err != nil {
		return nil, nil, err
	}
	total := available(summary)
	projects := map[string]int64{}
	for _, p := range summary["projects"].([]map[string]any) {
		projects[p["project"].(string)] = available(p)
	}
	return &total, projects, nil
}
