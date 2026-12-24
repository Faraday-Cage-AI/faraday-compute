package main

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

var credentialPath = regexp.MustCompile(`^/v1/(trace-credentials|inference/credentials)(?:/([^/]+))?$`)
var uuidText = regexp.MustCompile(`^[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}$`)

type grantKind struct{ prefix, field, token string }

var traceGrant = grantKind{"trace", "spec", "fct_"}
var modelGrant = grantKind{"inference", "body", "fci_"}

func (a *api) manageCredentials(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	m := credentialPath.FindStringSubmatch(r.URL.Path)
	k := traceGrant
	if m[1] == "inference/credentials" {
		k = modelGrant
	}
	id := m[2]
	ctx := r.Context()
	var out any
	switch {
	case r.Method == "GET":
		if id != "" && !uuidText.MatchString(id) {
			reject(w, 422, malformed.message)
			return
		}
		err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
			var err error
			out, err = k.read(ctx, q, ws, strings.ToLower(id))
			return err
		})
		result(w, 200, out, err)
	case r.Method == "POST" && (id == "" || id == "members" && k == modelGrant):
		var spec object
		if decodeBody(w, r, &spec) != nil {
			reject(w, 422, malformed.message)
			return
		}
		trimPolicy(spec)
		if !uuidText.MatchString(str(spec["request_id"])) || !policyName.MatchString(str(spec["name"])) || !bound(spec, "expires_in_hours", 24, 720) {
			reject(w, 422, malformed.message)
			return
		}
		spec["request_id"] = strings.ToLower(str(spec["request_id"]))
		email := ""
		if id == "members" {
			email = str(spec["member_email"])
			delete(spec, "member_email")
			if len(email) > 254 || !grantEmail.MatchString(email) {
				reject(w, 422, malformed.message)
				return
			}
			email = strings.ToLower(email)
		}
		if !safeValues(spec) {
			message := "Remove secrets from the application policy"
			if k == traceGrant {
				message = "Remove secrets from the credential policy"
			}
			reject(w, 422, message)
			return
		}
		if k == traceGrant && !tracePolicy(spec, ws.tenant) || k == modelGrant && !inferencePolicy(spec) {
			reject(w, 422, malformed.message)
			return
		}
		err := a.db.Write(ctx, ws.schema, func(q database.Queries) error {
			if err := a.requireAdmin(ctx, q, ws, p); err != nil {
				return err
			}
			var err error
			out, err = k.issue(ctx, q, ws, a.company, p.email, email, spec)
			return err
		})
		result(w, 201, out, err)
	default:
		reject(w, 405, "Method Not Allowed")
	}
}

// Hold the current membership through commit so a stale session cannot issue
// or revoke after a simultaneous demotion or removal and re-invitation.
func (a *api) requireAdmin(ctx context.Context, q database.Queries, ws workspace, p principal) error {
	if p.method == "operator_token" {
		return nil
	}
	d := a.directory()
	var role string
	var configured int
	err := q.QueryRow(ctx, `SELECT role,configured FROM control.workspace_members WHERE realm=$1 AND space=$2 AND email=$3 AND id=$4 AND status='active' FOR SHARE`, d.realm, ws.space, p.email, p.memberID).Scan(&role, &configured)
	if errors.Is(err, pgx.ErrNoRows) {
		return forbidden
	}
	if err != nil {
		return err
	}
	if configured != 0 && !slices.Contains(d.emails, p.email) || role != "admin" && !(ws.space == "home" && len(d.emails) > 0 && d.emails[0] == p.email) {
		return forbidden
	}
	return nil
}

func (k grantKind) issue(ctx context.Context, q database.Queries, ws workspace, c *company, actor, email string, spec object) (object, error) {
	if actor == "" {
		actor = "operator-token"
	}
	id := str(spec["request_id"])
	now := time.Now()
	created := timestamp(now)
	expires := timestamp(now.Add(time.Duration(number(spec["expires_in_hours"])) * time.Hour))
	var token, key string
	if email != "" {
		if c == nil {
			return nil, apiError{403, "Configure company sign-in before adding members"}
		}
		if slices.Contains(c.emails, email) {
			return nil, apiError{403, "Operators already have workspace access"}
		}
		key = "member:" + digest(object{"tenant": ws.tenant, "team": c.team, "audience": c.audience, "origin": c.origin, "email": email})
		var active bool
		if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM inference_credentials WHERE token_hash=$1 AND revoked_at IS NULL AND expires_at>$2)", key, created).Scan(&active); err != nil {
			return nil, err
		}
		if active {
			return nil, conflict("Revoke this member’s current access before replacing it")
		}
	} else {
		b := make([]byte, 32)
		rand.Read(b)
		token = k.token + strings.ReplaceAll(id, "-", "") + "." + base64.RawURLEncoding.EncodeToString(b)
		key = hash(token)
	}
	var count int
	var duplicate bool
	if err := q.QueryRow(ctx, "SELECT count(*), count(*) FILTER(WHERE id=$1)>0 FROM "+k.prefix+"_credentials", id).Scan(&count, &duplicate); err != nil {
		return nil, err
	}
	if duplicate {
		if k == modelGrant {
			return nil, conflict("This credential request exists. Inspect and revoke it before replacing its unrecoverable secret.")
		}
		return nil, conflict("This credential request already exists. Its secret cannot be retrieved; inspect and revoke it before creating a replacement.")
	}
	if count >= 500 {
		return nil, conflict("Credential capacity reached; operator maintenance is required")
	}
	body := spec
	if k == modelGrant {
		contracts := []object{}
		for _, m := range spec["models"].([]any) {
			contract, err := modelContract(ctx, q, spec, obj(m))
			if err != nil {
				return nil, err
			}
			contracts = append(contracts, contract)
		}
		body = object{"spec": spec, "contracts": contracts}
		if email != "" {
			body["member_email"] = email
		}
	} else {
		var mismatch bool
		if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM trace_credential_owner WHERE tenant<>$1)", ws.tenant).Scan(&mismatch); err != nil {
			return nil, err
		}
		if mismatch {
			return nil, conflict("Trace credentials belong to another tenant")
		}
		if _, err := q.Exec(ctx, "INSERT INTO trace_credential_owner VALUES($1) ON CONFLICT DO NOTHING", ws.tenant); err != nil {
			return nil, err
		}
	}
	envelope := k.envelope(ws, id, key, created, expires, actor, body)
	raw, err := json.Marshal(body)
	if err != nil {
		return nil, err
	}
	_, err = q.Exec(ctx, "INSERT INTO "+k.prefix+"_credentials(id,name,"+k.field+",digest,token_hash,created_at,expires_at,created_by) VALUES($1,$2,$3,$4,$5,$6,$7,$8)", id, spec["name"], string(raw), digest(envelope), key, created, expires, actor)
	if err != nil {
		return nil, err
	}
	if _, err = q.Exec(ctx, "INSERT INTO "+k.prefix+"_credential_events(credential_id,at,action,actor) VALUES($1,$2,'issued',$3)", id, created, actor); err != nil {
		return nil, err
	}
	out, err := k.read(ctx, q, ws, id)
	if err != nil {
		return nil, err
	}
	delete(out, "events")
	if token != "" {
		out["token"] = token
	}
	return out, nil
}

func (k grantKind) envelope(ws workspace, id, key, created, expires, actor string, body object) object {
	e := object{"id": id, "token_hash": key, "created_at": created, "expires_at": expires, "created_by": actor, k.field: body}
	if k == modelGrant {
		e["tenant"] = ws.tenant
	}
	return e
}

func decodeObject(raw string) object {
	var v object
	dec := json.NewDecoder(strings.NewReader(raw))
	dec.UseNumber()
	if !json.Valid([]byte(raw)) || dec.Decode(&v) != nil {
		return nil
	}
	return v
}

func (k grantKind) read(ctx context.Context, q database.Queries, ws workspace, id string) (object, error) {
	used := "used"
	if k == modelGrant {
		used = "0 AS used"
	}
	rows, err := q.Query(ctx, "SELECT id,name,"+k.field+",digest,token_hash,created_at,expires_at,created_by,revoked_at,revoked_by,last_used_at,"+used+" FROM "+k.prefix+"_credentials WHERE ($1='' OR id=$1) ORDER BY rowid DESC", id)
	if err != nil {
		return nil, err
	}
	records, err := pgx.CollectRows(rows, pgx.RowToMap)
	if err != nil {
		return nil, err
	}
	items, failures := []object{}, []object{}
	for _, row := range records {
		item, err := k.public(ctx, q, ws, row)
		if err != nil {
			var e apiError
			if id != "" || !errors.As(err, &e) {
				return nil, err
			}
			message := "Policy integrity check failed"
			if k == modelGrant {
				message = "Application policy or accounting could not be verified"
			}
			failures = append(failures, object{"id": row["id"], "error": message})
			continue
		}
		if id != "" {
			events, err := q.Query(ctx, "SELECT at,action,actor FROM "+k.prefix+"_credential_events WHERE credential_id=$1 ORDER BY seq", id)
			if err != nil {
				return nil, err
			}
			item["events"], err = pgx.CollectRows(events, pgx.RowToMap)
			return item, err
		}
		items = append(items, item)
	}
	if id != "" {
		return nil, pgx.ErrNoRows
	}
	return object{"items": items, "errors": failures}, nil
}

func (k grantKind) public(ctx context.Context, q database.Queries, ws workspace, row object) (object, error) {
	body := decodeObject(str(row[k.field]))
	id := str(row["id"])
	env := k.envelope(ws, id, str(row["token_hash"]), str(row["created_at"]), str(row["expires_at"]), str(row["created_by"]), body)
	if body == nil || digest(env) != row["digest"] {
		return nil, apiError{403, "Credential policy integrity check failed"}
	}
	item := object{}
	for _, key := range strings.Fields("id created_at created_by expires_at revoked_at revoked_by last_used_at") {
		item[key] = row[key]
	}
	status := "active"
	if k == traceGrant {
		used, _ := row["used"].(int64)
		item["tenant"], item["used"], item["name"] = ws.tenant, used, row["name"]
		for _, key := range []string{"capture", "max_records", "records_per_minute"} {
			item[key] = body[key]
		}
		if used >= int64(number(body["max_records"])) {
			status = "exhausted"
		}
	} else {
		spec := obj(body["spec"])
		for _, key := range strings.Fields("name project models approval_ref max_usd expires_in_hours max_requests requests_per_minute max_concurrency max_input_chars max_output_tokens") {
			item[key] = spec[key]
		}
		item["contracts"] = body["contracts"]
		if body["member_email"] != nil {
			item["member_email"] = body["member_email"]
		}
		usage, err := totals(ctx, q, id, true)
		if err != nil {
			return nil, err
		}
		remaining := max(0, number(spec["max_requests"])-usage.used)
		available := micros(spec["max_usd"]) - usage.held - usage.charged
		item["used"], item["requests_remaining"], item["pending"] = usage.used, remaining, usage.pending
		item["held_usd"], item["recorded_charges_usd"] = dollars(usage.held), dollars(usage.charged)
		item["available_usd"], item["over_limit_usd"] = dollars(max(0, available)), dollars(max(0, -available))
		if remaining == 0 || available <= 0 {
			status = "exhausted"
		}
	}
	if row["revoked_at"] != nil {
		status = "revoked"
	} else if str(row["expires_at"]) <= timestamp(time.Now()) {
		status = "expired"
	}
	item["status"] = status
	return item, nil
}

type usageTotals struct {
	used, pending int
	held, charged int64
}

func dollars(v int64) string { return fmt.Sprintf("%d.%06d", v/1000000, v%1000000) }

func totals(ctx context.Context, q database.Queries, id string, application bool) (usageTotals, error) {
	source := " FROM inference_budget_reservations b LEFT JOIN inference_requests r ON r.id=b.request_id WHERE b.budget=$1"
	if application {
		source = " FROM inference_credential_requests c LEFT JOIN inference_requests r ON r.id=c.request_id LEFT JOIN inference_budget_reservations b ON b.request_id=c.request_id WHERE c.credential_id=$1"
	}
	var u usageTotals
	var missing int
	err := q.QueryRow(ctx, `SELECT count(*),count(*) FILTER(WHERE r.status='pending'),coalesce(sum(b.held_micro),0),coalesce(sum(b.charge_micro),0),count(*) FILTER(WHERE r.status IS NULL OR b.held_micro IS NULL)`+source, id).Scan(&u.used, &u.pending, &u.held, &u.charged, &missing)
	if err == nil && missing > 0 {
		err = apiError{403, "Application accounting is incomplete; ask the operator"}
	}
	return u, err
}

func modelContract(ctx context.Context, q database.Queries, spec, grant object) (object, error) {
	var raw, budgetRaw, budgetName string
	var enabled, funded int
	err := q.QueryRow(ctx, `SELECT e.body,e.enabled,b.body,b.enabled,b.name FROM inference_endpoints e JOIN inference_budget_bindings x ON x.endpoint=e.name JOIN inference_budgets b ON b.name=x.budget WHERE e.name=$1`, grant["endpoint"]).Scan(&raw, &enabled, &budgetRaw, &funded, &budgetName)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, apiError{403, "The approved model configuration is unavailable"}
	}
	if err != nil {
		return nil, err
	}
	e, b := decodeObject(raw), decodeObject(budgetRaw)
	config, budget := obj(e["config"]), obj(b["config"])
	if config["name"] != grant["endpoint"] || budget["name"] != budgetName || digest(config) != e["digest"] || digest(budget) != b["digest"] || config["budget"] != nil && config["budget"] != budgetName {
		return nil, conflict("Endpoint or budget configuration failed its integrity check")
	}
	if grant["digest"] != e["digest"] || grant["budget_digest"] != b["digest"] || budget["project"] != spec["project"] {
		return nil, apiError{403, "The approved model or budget configuration changed"}
	}
	capture := obj(config["trace"])
	recording := object{"mode": "off", "fields": []string{}, "retention_days": nil}
	if capture != nil {
		if capture["project"] != spec["project"] {
			return nil, apiError{403, "Model recording belongs to another project"}
		}
		recording["mode"], recording["retention_days"] = "metadata", 7
		if consent := obj(capture["consent"]); consent != nil {
			recording = object{"mode": "content", "fields": consent["fields"], "retention_days": consent["retention_days"]}
		}
	}
	u, err := totals(ctx, q, budgetName, false)
	if err != nil {
		return nil, err
	}
	hold := micros(budget["reserve_per_request_usd"])
	if enabled == 0 || funded == 0 || hold <= 0 || micros(budget["max_usd"])-u.held-u.charged < hold || u.pending >= number(budget["max_concurrency"]) {
		return nil, conflict("Choose enabled models with an available shared budget")
	}
	if hold > micros(spec["max_usd"]) {
		return nil, apiError{422, "The application allowance must cover one request hold for every chosen model"}
	}
	return object{"endpoint": config["name"], "model": config["model"], "revision": config["model_revision"], "destination": config["base_url"], "data_policy_ref": config["data_policy_ref"], "recording": recording, "reserve_per_request_usd": budget["reserve_per_request_usd"]}, nil
}
