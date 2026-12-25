package main

import (
	"encoding/json"
	"errors"
	"log/slog"
	"math"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// Budgets: inference allowances, their holds and settlements, and the
// workspace's monthly limit. The routes keep the Python operator's paths,
// bodies, refusals and 422 responses.

var (
	budgetRoute = regexp.MustCompile(`^/v1/inference/budgets/([^/]+)(?:/(events|holds|state))?$`)
	chargeRoute = regexp.MustCompile(`^/v1/inference/requests/([^/]+)/charge$`)
	rateShape   = regexp.MustCompile(`^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$`)
	intText     = regexp.MustCompile(`^[+-]?[0-9]+$`)
)

var budgetLedger = budget.Ledger{}
var monthlyBudget = budget.Monthly{}

// budgetAdmin is access.budget_admin: the operator token or a workspace admin.
func budgetAdmin(p principal) bool { return p.method == "operator_token" || p.role == "admin" }

// budgetResult maps ledger errors to the Python operator's responses.
func budgetResult(w http.ResponseWriter, status int, out any, err error) {
	var conflicted *budget.Conflict
	var refused *budget.RequestError
	switch {
	case err == nil:
		respond(w, status, out)
	case errors.As(err, &conflicted):
		reject(w, 409, conflicted.Message)
	case errors.As(err, &refused):
		respond(w, refused.Status, map[string]any{"detail": refused.Message, "request_id": nil})
	case errors.Is(err, budget.ErrNotFound), errors.Is(err, pgx.ErrNoRows):
		reject(w, 404, "Resource not found")
	default:
		var e apiError
		if errors.As(err, &e) {
			reject(w, e.code, e.message)
			return
		}
		slog.Error("budget request failed", "error", err)
		reject(w, 503, unavailable.detail)
	}
}

func (a *api) budgets(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path := r.URL.Path
	switch {
	case path == "/v1/inference/budgets":
		a.budgetCollection(w, r, ws)
	case budgetRoute.MatchString(path):
		a.budgetItem(w, r, ws, budgetRoute.FindStringSubmatch(path))
	case chargeRoute.MatchString(path):
		a.reconcileCharge(w, r, ws, chargeRoute.FindStringSubmatch(path)[1])
	case path == "/v1/workspace-budget":
		a.workspaceBudget(w, r, ws, p)
	case path == "/v1/workspace-budget/notice":
		a.budgetNotice(w, r, ws, p)
	case path == "/v1/workspace-budget/preview":
		a.budgetPreview(w, r, ws, p)
	default:
		return false
	}
	return true
}

// --- Body validation, field by field as Pydantic reports it --------------------

func decodeForm(w http.ResponseWriter, r *http.Request) (object, validationErrors, bool) {
	body, errs, ok := decodeJSONObject(w, r)
	if ok && body == nil && len(errs) == 0 {
		errs.add("model_attributes_type")
	}
	return body, errs, ok
}

// usdField is the USD type: a non-negative decimal of at most six places.
func usdField(errs *validationErrors, body object, field string, loc ...any) (budget.Decimal, bool) {
	path := append(append([]any{}, loc...), field)
	raw, present := body[field]
	if !present {
		errs.add("missing", path...)
		return budget.Decimal{}, false
	}
	d, kind := budget.ParseUSD(raw)
	if kind != "" {
		errs.add(kind, path...)
		return d, false
	}
	return d, true
}

// intField reads an integer. Lax mode takes whole floats, digit strings and
// booleans; strict mode takes only a JSON integer.
func intField(errs *validationErrors, body object, field string, required, strict bool, lo, hi int64, def int64) (int64, bool) {
	raw, present := body[field]
	if !present {
		if required {
			errs.add("missing", field)
		}
		return def, false
	}
	var n int64
	switch v := raw.(type) {
	case json.Number:
		text := string(v)
		parsed, err := strconv.ParseInt(text, 10, 64)
		if err != nil {
			f, ferr := strconv.ParseFloat(text, 64)
			if strict || ferr != nil && !intText.MatchString(text) {
				errs.add("int_type", field)
				return def, false
			}
			if ferr != nil || f != math.Trunc(f) {
				errs.add("int_from_float", field)
				return def, false
			}
			if math.Abs(f) >= 1<<63 {
				errs.add(map[bool]string{true: "greater_than_equal", false: "less_than_equal"}[f < 0], field)
				return def, false
			}
			parsed = int64(f)
		}
		n = parsed
	case bool:
		if strict {
			errs.add("int_type", field)
			return def, false
		}
		if v {
			n = 1
		}
	case string:
		text := strings.TrimSpace(v)
		if strict {
			errs.add("int_type", field)
			return def, false
		}
		parsed, err := strconv.ParseInt(text, 10, 64)
		if err != nil || !intText.MatchString(text) {
			errs.add("int_parsing", field)
			return def, false
		}
		n = parsed
	default:
		errs.add("int_type", field)
		return def, false
	}
	switch {
	case n < lo:
		errs.add("greater_than_equal", field)
	case n > hi:
		errs.add("less_than_equal", field)
	default:
		return n, true
	}
	return def, false
}

func boolField(errs *validationErrors, body object, field string) (bool, bool) {
	raw, present := body[field]
	if !present {
		errs.add("missing", field)
		return false, false
	}
	switch v := raw.(type) {
	case bool:
		return v, true
	case json.Number:
		if v == "1" || v == "1.0" {
			return true, true
		}
		if v == "0" || v == "0.0" {
			return false, true
		}
	case string:
		switch strings.ToLower(strings.TrimSpace(v)) {
		case "1", "on", "t", "true", "y", "yes":
			return true, true
		case "0", "off", "f", "false", "n", "no":
			return false, true
		}
	}
	errs.add("bool_parsing", field)
	return false, false
}

// --- Inference budgets ---------------------------------------------------------

func (a *api) budgetCollection(w http.ResponseWriter, r *http.Request, ws workspace) {
	if r.Method != "GET" && r.Method != "POST" {
		methodNotAllowed(w, "GET, POST")
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	ctx := r.Context()
	if r.Method == "GET" {
		var out []budget.Summary
		err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
			var err error
			out, err = budgetLedger.List(ctx, q)
			return err
		})
		budgetResult(w, 200, out, err)
		return
	}
	body, errs, ok := decodeForm(w, r)
	if !ok {
		return
	}
	var in budget.NewBudget
	if len(errs) == 0 {
		in = parseNewBudget(body, &errs)
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	var out budget.Summary
	err := budgetLedger.Write(ctx, a.db, ws.schema, func(q database.Queries) error {
		var err error
		out, err = budgetLedger.Create(ctx, q, in)
		return err
	})
	budgetResult(w, 201, out, err)
}

func parseNewBudget(body object, errs *validationErrors) budget.NewBudget {
	var in budget.NewBudget
	in.Name, _ = text(errs, body, "name", true, 0, math.MaxInt32, nameShape)
	in.Project, _ = text(errs, body, "project", true, 0, math.MaxInt32, nameShape)
	in.MaxUSD, _ = usdField(errs, body, "max_usd")
	in.ReservePerRequest, _ = usdField(errs, body, "reserve_per_request_usd")
	concurrency, _ := intField(errs, body, "max_concurrency", false, false, 1, 128, 4)
	in.MaxConcurrency = int(concurrency)
	in.ApprovalRef, _ = text(errs, body, "approval_ref", true, 1, 500, nil)
	extras(errs, body, "name", "project", "max_usd", "reserve_per_request_usd", "max_concurrency", "approval_ref")
	if len(*errs) == 0 && !(0 < in.ReservePerRequest.Micro && in.ReservePerRequest.Micro <= in.MaxUSD.Micro && in.MaxUSD.Micro <= 1_000_000_000_000) {
		errs.add(valueFailure("Use a positive reservation within a budget of at most USD 1,000,000"))
	}
	return in
}

func (a *api) budgetItem(w http.ResponseWriter, r *http.Request, ws workspace, m []string) {
	name, sub := m[1], m[2]
	allowed := "GET"
	if sub == "state" {
		allowed = "POST"
	}
	if r.Method != allowed {
		methodNotAllowed(w, allowed)
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	ctx := r.Context()
	switch sub {
	case "state":
		body, errs, ok := decodeForm(w, r)
		if !ok {
			return
		}
		var enabled bool
		var reason string
		if len(errs) == 0 {
			enabled, _ = boolField(&errs, body, "enabled")
			reason, _ = text(&errs, body, "reason", true, 1, 500, nil)
			extras(&errs, body, "enabled", "reason")
		}
		if len(errs) > 0 {
			respondValidation(w, errs)
			return
		}
		var out budget.Summary
		err := budgetLedger.Write(ctx, a.db, ws.schema, func(q database.Queries) error {
			var err error
			out, err = budgetLedger.SetState(ctx, q, name, enabled, reason)
			return err
		})
		budgetResult(w, 200, out, err)
	case "events", "holds":
		after, errs := cursorParam(r)
		if len(errs) > 0 {
			respondValidation(w, errs)
			return
		}
		var out any
		err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
			var err error
			if sub == "events" {
				out, err = budgetLedger.Audit(ctx, q, name, after)
			} else {
				out, err = budgetLedger.HeldRequests(ctx, q, name, after)
			}
			return err
		})
		budgetResult(w, 200, out, err)
	default:
		var out budget.Summary
		err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
			var err error
			out, err = budgetLedger.Get(ctx, q, name)
			return err
		})
		budgetResult(w, 200, out, err)
	}
}

// queryValue is the last value of a parameter, as FastAPI reads it.
func queryValue(r *http.Request, name string) (string, bool) {
	var value string
	var found bool
	for field := range strings.SplitSeq(r.URL.RawQuery, "&") {
		key, raw, _ := strings.Cut(field, "=")
		if k, err := url.QueryUnescape(key); err == nil && k == name {
			if v, err := url.QueryUnescape(raw); err == nil {
				value, found = v, true
			}
		}
	}
	return value, found
}

func cursorParam(r *http.Request) (int64, validationErrors) {
	var errs validationErrors
	raw, found := queryValue(r, "after")
	if !found {
		return 0, nil
	}
	n, err := strconv.ParseInt(strings.TrimSpace(raw), 10, 64)
	switch {
	case !intText.MatchString(strings.TrimSpace(raw)) && !errors.Is(err, strconv.ErrRange):
		errs.add("int_parsing", "after")
	case err != nil && strings.HasPrefix(strings.TrimSpace(raw), "-"):
		errs.add("greater_than_equal", "after")
	case err != nil:
		errs.add("less_than_equal", "after")
	case n < 0:
		errs.add("greater_than_equal", "after")
	}
	return n, errs
}

func (a *api) reconcileCharge(w http.ResponseWriter, r *http.Request, ws workspace, raw string) {
	if r.Method != "POST" {
		methodNotAllowed(w, "POST")
		return
	}
	id := traceUUID(raw)
	if id == "" {
		traceValidation(w, "request_id", "invalid", "Check this value and its related fields.")
		return
	}
	body, errs, ok := decodeForm(w, r)
	if !ok {
		return
	}
	var charge budget.Charge
	if len(errs) == 0 {
		charge.ChargeUSD, _ = usdField(&errs, body, "charge_usd")
		charge.EvidenceRef, _ = text(&errs, body, "evidence_ref", true, 1, 500, nil)
		charge.ExpectedRevision, _ = intField(&errs, body, "expected_revision", true, false, 0, 2_147_483_647, 0)
		extras(&errs, body, "charge_usd", "evidence_ref", "expected_revision")
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	ctx := r.Context()
	var out map[string]json.RawMessage
	err := budgetLedger.Write(ctx, a.db, ws.schema, func(q database.Queries) error {
		if _, err := budgetLedger.Reconcile(ctx, q, id, charge); err != nil {
			return err
		}
		var stored string
		if err := q.QueryRow(ctx, "SELECT body FROM inference_requests WHERE id=$1", id).Scan(&stored); err != nil {
			return err
		}
		if err := json.Unmarshal([]byte(stored), &out); err != nil {
			return err
		}
		reservation, err := budget.ReservationOf(ctx, q, id)
		if err != nil {
			return err
		}
		out["budget"], err = json.Marshal(reservation)
		return err
	})
	budgetResult(w, 200, out, err)
}

// --- Workspace monthly limit ---------------------------------------------------

func (a *api) workspaceBudget(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "GET" && r.Method != "POST" {
		methodNotAllowed(w, "GET, POST")
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	ctx := r.Context()
	if r.Method == "GET" {
		history := false
		if raw, found := queryValue(r, "history"); found {
			var errs validationErrors
			history, _ = boolField(&errs, object{"history": raw}, "history")
			if len(errs) > 0 {
				respondValidation(w, errs)
				return
			}
		}
		admin := budgetAdmin(p)
		var out map[string]any
		err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
			var err error
			out, err = monthlyBudget.Read(ctx, q, history && admin, admin)
			return err
		})
		if err == nil && admin {
			suggestArchiveRate(out)
		}
		budgetResult(w, 200, out, err)
		return
	}
	if !budgetAdmin(p) {
		reject(w, 403, "Ask a workspace admin to change the monthly budget.")
		return
	}
	body, errs, ok := decodeForm(w, r)
	if !ok {
		return
	}
	var change budget.Change
	if len(errs) == 0 {
		change = parseChange(body, &errs)
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	actor := p.email
	if actor == "" {
		actor = "operator-token"
	}
	var out map[string]any
	err := a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		var err error
		out, err = monthlyBudget.Save(ctx, q, change, actor, nil, func(q database.Queries) error {
			return a.requireAdmin(ctx, q, ws, p)
		})
		return err
	})
	if err == nil {
		suggestArchiveRate(out)
	}
	budgetResult(w, 200, out, err)
}

// suggestArchiveRate adds the installation's configured archive rate for admins.
func suggestArchiveRate(out map[string]any) {
	if rate := strings.TrimSpace(os.Getenv("FARADAY_ARCHIVE_USD_PER_GIB_MONTH")); rate != "" && rateShape.MatchString(rate) {
		out["suggested_archive_usd_per_gib_month"] = rate
	}
}

func parseChange(body object, errs *validationErrors) budget.Change {
	var c budget.Change
	c.LimitUSD, _ = usdField(errs, body, "limit_usd")
	day, _ := intField(errs, body, "reset_day", true, true, 1, 31, 0)
	c.ResetDay = int(day)
	c.StorageReserveUSD, _ = usdField(errs, body, "storage_reserve_usd")
	if raw, present := body["archive_usd_per_gib_month"]; present {
		c.ArchiveRateGiven = true
		switch v := raw.(type) {
		case nil:
		case string:
			rate := strings.TrimSpace(v)
			if rateShape.MatchString(rate) {
				c.ArchiveRate = &rate
			} else {
				errs.add("string_pattern_mismatch", "archive_usd_per_gib_month")
			}
		default:
			errs.add("string_type", "archive_usd_per_gib_month")
		}
	}
	switch list := body["projects"].(type) {
	case nil:
		if _, present := body["projects"]; present {
			errs.add("list_type", "projects")
		} else {
			errs.add("missing", "projects")
		}
	case []any:
		if len(list) > 32 {
			errs.add("too_long", "projects")
			break
		}
		for i, item := range list {
			entry, isObject := item.(object)
			if !isObject {
				errs.add("model_attributes_type", "projects", i)
				continue
			}
			var project budget.ProjectLimit
			var nested validationErrors
			project.Project, _ = text(&nested, entry, "project", true, 0, math.MaxInt32, nameShape)
			project.LimitUSD, _ = usdField(&nested, entry, "limit_usd")
			extras(&nested, entry, "project", "limit_usd")
			for _, e := range nested {
				errs.add(e.kind, append([]any{"projects", i}, e.loc...)...)
			}
			c.Projects = append(c.Projects, project)
		}
	default:
		errs.add("list_type", "projects")
	}
	if raw, present := body["expected_profile_sha256"]; present {
		c.ExpectedProfileSet = true
		switch v := raw.(type) {
		case nil:
		case string:
			digest := strings.TrimSpace(v)
			if digestPattern.MatchString(digest) {
				c.ExpectedProfile = &digest
			} else {
				errs.add("string_pattern_mismatch", "expected_profile_sha256")
			}
		default:
			errs.add("string_type", "expected_profile_sha256")
		}
	}
	c.ExpectedRevision, _ = intField(errs, body, "expected_revision", true, true, 0, 1<<53-1, 0)
	extras(errs, body, "limit_usd", "reset_day", "storage_reserve_usd", "archive_usd_per_gib_month", "projects", "expected_profile_sha256", "expected_revision")
	if len(*errs) == 0 {
		if message := c.Policy.Check(); message != "" {
			errs.add(valueFailure(message))
		}
	}
	return c
}

func (a *api) budgetNotice(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	if !budgetAdmin(p) {
		reject(w, 403, "Budget notices are for workspace admins.")
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	ctx := r.Context()
	var alert map[string]any
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var err error
		alert, err = monthlyBudget.Alert(ctx, q)
		return err
	})
	budgetResult(w, 200, map[string]any{"alert": alert}, err)
}

func (a *api) budgetPreview(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	var errs validationErrors
	query := object{}
	for _, name := range []string{"reset_day", "include_projects"} {
		if raw, found := queryValue(r, name); found {
			query[name] = raw
		}
	}
	day, _ := intField(&errs, query, "reset_day", true, false, 1, 31, 0)
	include := false
	if _, found := query["include_projects"]; found {
		include, _ = boolField(&errs, query, "include_projects")
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	if !budgetAdmin(p) {
		reject(w, 403, "Ask a workspace admin to preview budget changes.")
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	ctx := r.Context()
	var out map[string]any
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var err error
		out, err = monthlyBudget.Preview(ctx, q, int(day), include)
		return err
	})
	budgetResult(w, 200, out, err)
}
