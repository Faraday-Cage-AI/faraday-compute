package main

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

type aliasStore struct {
	ctx                   context.Context
	q                     database.Queries
	actor, member, schema string
	funding               fundingPreview
}

func (a *api) aliasAuthority(ctx context.Context, q database.Queries, ws workspace, p principal) error {
	if p.method == "operator_token" {
		return nil
	}
	denied := apiError{403, "Sign in as a workspace operator to manage releases"}
	if a.company == nil || p.memberID == "" || p.email == "" || p.role != "admin" && p.role != "operator" {
		return denied
	}
	var id string
	err := q.QueryRow(ctx, `SELECT id FROM control.workspace_members WHERE realm=$1 AND space=$2 AND id=$3 AND email=$4 AND role IN ('admin','operator') AND status='active' AND (configured=0 OR $5) FOR SHARE`, a.company.realm, ws.space, p.memberID, p.email, slices.Contains(a.company.emails, p.email)).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return denied
	}
	return err
}

func (a *api) aliasAPI(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	path := strings.TrimPrefix(r.URL.Path, "/v1/inference/aliases")
	name, op, _ := strings.Cut(strings.TrimPrefix(path, "/"), "/")
	if path != "" && !nameShape.MatchString(name) {
		http.NotFound(w, r)
		return
	}
	write := r.Method == "POST"
	status := 200
	if write && name == "" {
		op = "create"
		status = 201
	}
	fields, ok := map[string]string{
		"create":          "name endpoint endpoint_digest budget_digest reason",
		"promote":         "expected_digest endpoint endpoint_digest budget_digest reason",
		"state":           "expected_digest enabled reason",
		"rollback":        "expected_digest to_revision reason",
		"rollout/preview": "id expected_digest action reason endpoint policy",
		"rollout/apply":   "id expected_digest action reason endpoint policy approval_sha256",
		"rollout/shadow":  "id expected_digest prompt expected max_tokens",
		"rollout/reviews": "request_id expected_digest passed",
	}[op]
	read := op == "" || op == "events" || op == "rollout"
	if !ok && !read || op == "create" && name != "" {
		http.NotFound(w, r)
		return
	}
	if read && r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	if !write && !read {
		methodNotAllowed(w, "POST")
		return
	}
	if !a.available(w) {
		return
	}
	var body object
	if write {
		b, errs, valid := decodeForm(w, r)
		if !valid {
			return
		}
		if len(errs) > 0 {
			respondValidation(w, errs)
			return
		}
		body = b
		extras(&errs, b, strings.Fields(fields)...)
		for _, k := range strings.Fields(fields) {
			switch k {
			case "name", "endpoint":
				if k == "endpoint" && strings.HasPrefix(op, "rollout/") && b["action"] != "shadow" {
					continue
				}
				body[k], _ = text(&errs, b, k, true, 1, 63, nameShape)
			case "expected_digest", "endpoint_digest", "budget_digest", "approval_sha256":
				body[k], _ = text(&errs, b, k, true, 64, 64, digestPattern)
			case "reason":
				body[k], _ = text(&errs, b, k, true, 1, 1000, nil)
			case "enabled", "passed":
				if _, ok := b[k].(bool); !ok {
					errs.add("bool_type", k)
				}
			case "id", "request_id":
				id, ok := pathUUID(str(b[k]))
				if !ok {
					errs.add("uuid_parsing", k)
				}
				body[k] = id
			case "to_revision":
				intField(&errs, b, k, true, true, 1, 1<<63-1, 0)
			case "max_tokens":
				intField(&errs, b, k, true, true, 1, 8192, 0)
			case "prompt", "expected":
				if !validText(b[k], 65536) || strings.TrimSpace(str(b[k])) == "" {
					errs.add("string_type", k)
				}
			}
		}
		if len(errs) > 0 {
			respondValidation(w, errs)
			return
		}
		if op == "create" {
			name = str(b["name"])
		}
	}
	ctx := r.Context()
	if op == "rollout/shadow" {
		a.shadowCheck(w, r, ws, p, name, body)
		return
	}
	tx := a.db.Read
	restricted := write || op == "rollout"
	// Recheck membership under the workspace lock, including release previews.
	if restricted {
		tx = a.db.Write
	}
	var out object
	err := tx(ctx, ws.schema, func(q database.Queries) error {
		if restricted {
			if err := a.aliasAuthority(ctx, q, ws, p); err != nil {
				return err
			}
		}
		s := aliasStore{ctx: ctx, q: q, actor: actorOf(p), member: p.memberID, schema: ws.schema}
		var err error
		switch {
		case name == "" || op == "events":
			out, err = s.page(name, r.URL.Query().Get("after"))
		case op == "create":
			out, err = s.create(body)
		default:
			b, e := currentAlias(ctx, q, name)
			if e != nil {
				return e
			}
			if write && body["expected_digest"] != b.digest {
				return conflictText("The model name changed. Review its current destination.")
			}
			record := obj(canonical(b.body))
			switch op {
			case "":
				out = s.describe(record)
			case "rollout":
				out, err = s.status(record, r.URL.Query().Get("shadow_request_id"))
			case "rollout/preview", "rollout/apply":
				out, err = s.plan(record, body, op == "rollout/apply")
			case "rollout/reviews":
				out, err = s.grade(record, body)
			default:
				out, err = s.change(b, record, op, body)
			}
		}
		return err
	})
	inferenceResult(w, status, out, err)
}

func (s *aliasStore) availableTarget(t object, project string) (*endpointProfile, object, error) {
	p, err := readEndpoint(s.ctx, s.q, str(t["endpoint"]), true, false)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil, conflictText("Choose a registered endpoint")
	}
	if err != nil {
		return nil, nil, err
	}
	if p.budget == nil || p.digest != t["endpoint_digest"] || p.budget.Digest != t["budget_digest"] || project != "" && p.budget.Config.Project != project {
		return nil, nil, conflictText("Endpoint, project or budget differs from the reviewed version")
	}
	var managed bool
	if err = s.q.QueryRow(s.ctx, "SELECT EXISTS(SELECT FROM managed_endpoints WHERE endpoint=$1)", p.cfg.Name).Scan(&managed); err != nil {
		return nil, nil, err
	}
	out := p.render()
	s.funding.describe(s.ctx, s.q, p, out)
	funded, _ := out["funded_requests"].(int64)
	if managed || p.cfg.onPython() != "" || p.cfg.policyFault() != "" || !p.enabled || !p.budget.CanDispatch || funded < 1 || credentialFault(getenv(deref(p.cfg.APIKeyEnv))) {
		return nil, nil, conflictText("Target unavailable. Check access, funding and endpoint support.")
	}
	return p, out, nil
}

func (s *aliasStore) target(t object, project string) (*endpointProfile, object, error) {
	p, out, err := s.availableTarget(t, project)
	if err != nil {
		return nil, nil, err
	}
	if _, err = s.checkpoint(p, false); err != nil {
		return nil, nil, err
	}
	return p, out, nil
}

func (s *aliasStore) check(record object) (object, error) {
	project := str(record["project"])
	_, out, err := s.target(record, project)
	stage := obj(record["rollout"])
	if n := number(stage["percent"]); err == nil && n > 0 && n < 100 {
		_, _, err = s.target(obj(stage["candidate"]), project)
	}
	return out, err
}

func (s *aliasStore) describe(record object) object {
	out := maps.Clone(record)
	target, err := s.check(record)
	out["target"], out["blocker"] = target, nil
	if err != nil {
		out["blocker"] = "Target unavailable. Check access, lease and budget."
	} else if record["enabled"] != true {
		out["blocker"] = "This model name is paused"
	}
	return out
}

func (s *aliasStore) page(name, after string) (object, error) {
	var rows pgx.Rows
	var err error
	if name == "" {
		if len(after) > 100 {
			return nil, apiError{422, "Invalid cursor"}
		}
		rows, err = s.q.Query(s.ctx, "SELECT name FROM inference_aliases WHERE name>$1 ORDER BY name LIMIT 201", after)
	} else {
		var cursor int64
		if after != "" {
			cursor, err = strconv.ParseInt(after, 10, 64)
			if err != nil || cursor < 0 {
				return nil, apiError{422, "Invalid revision"}
			}
		}
		rows, err = s.q.Query(s.ctx, "SELECT body FROM inference_alias_events WHERE name=$1 AND revision>$2 ORDER BY revision LIMIT 201", name, cursor)
	}
	if err != nil {
		return nil, err
	}
	values, err := pgx.CollectRows(rows, pgx.RowTo[string])
	if err != nil {
		return nil, err
	}
	items, failures := []object{}, []object{}
	out := object{"next_cursor": nil}
	for _, v := range values[:min(len(values), 200)] {
		if name == "" {
			b, e := currentAlias(s.ctx, s.q, v)
			if e != nil {
				var conflict conflictText
				if !errors.As(e, &conflict) {
					return nil, e
				}
				failures = append(failures, object{"name": v, "detail": "Model name could not be verified"})
				continue
			}
			items = append(items, s.describe(obj(canonical(b.body))))
		} else {
			b, e := readAlias(v, name)
			if e != nil {
				return nil, e
			}
			items = append(items, obj(canonical(b.body)))
		}
	}
	if len(values) > 200 {
		if name == "" {
			out["next_cursor"] = values[199]
		} else {
			out["next_cursor"] = items[199]["revision"]
		}
	}
	out["items"] = items
	if name == "" {
		out["errors"] = failures
	}
	return out, nil
}

func (s *aliasStore) save(record object) error {
	record["actor"], record["at"] = s.actor, timestamp(time.Now())
	delete(record, "digest")
	record["digest"] = digest(record)
	raw, err := json.Marshal(record)
	if err != nil {
		return err
	}
	_, err = s.q.Exec(s.ctx, "INSERT INTO inference_alias_events(name,revision,body) VALUES($1,$2,$3)", record["name"], number(record["revision"]), string(raw))
	if err != nil {
		return err
	}
	_, err = s.q.Exec(s.ctx, "INSERT INTO inference_aliases(name,body) VALUES($1,$2) ON CONFLICT(name) DO UPDATE SET body=excluded.body", record["name"], string(raw))
	return err
}

func (s *aliasStore) create(b object) (object, error) {
	var used bool
	if err := s.q.QueryRow(s.ctx, "SELECT EXISTS(SELECT FROM inference_aliases WHERE name=$1 UNION ALL SELECT FROM inference_endpoints WHERE name=$1)", b["name"]).Scan(&used); err != nil {
		return nil, err
	}
	if used {
		return nil, conflictText("This model name already exists")
	}
	p, _, err := s.target(b, "")
	if err != nil {
		return nil, err
	}
	b["project"], b["revision"], b["enabled"], b["action"] = p.budget.Config.Project, jsonInt(1), true, "created"
	b["previous_digest"], b["restored_revision"] = nil, nil
	if err = s.save(b); err != nil {
		return nil, err
	}
	return s.describe(b), nil
}

func nextAlias(record object, reason any, action string) object {
	next := maps.Clone(record)
	next["previous_digest"], next["revision"], next["restored_revision"] = record["digest"], jsonInt(int64(number(record["revision"]))+1), nil
	next["action"], next["reason"] = action, reason
	return next
}
func bindAlias(record, target object) {
	for _, k := range []string{"endpoint", "endpoint_digest", "budget_digest"} {
		record[k] = target[k]
	}
}
func (s *aliasStore) change(current *aliasBinding, record object, op string, b object) (object, error) {
	if current.rollout && op != "state" {
		return nil, conflictText("Finish or roll back the rollout first")
	}
	next := nextAlias(record, b["reason"], "promoted")
	switch op {
	case "state":
		if b["enabled"] == current.enabled {
			return nil, conflictText("This model name already has that state")
		}
		next["enabled"], next["action"] = b["enabled"], "paused"
		if b["enabled"] == true {
			next["action"] = "resumed"
		}
	case "promote":
		bindAlias(next, b)
	case "rollback":
		rev := number(b["to_revision"])
		if rev >= int(current.revision) {
			return nil, conflictText("Choose an earlier revision")
		}
		var raw string
		if err := s.q.QueryRow(s.ctx, "SELECT body FROM inference_alias_events WHERE name=$1 AND revision=$2", current.name, rev).Scan(&raw); err != nil {
			return nil, err
		}
		old, err := readAlias(raw, current.name)
		if err != nil {
			return nil, err
		}
		if old.rollout || old.revision != int64(rev) {
			return nil, conflictText("Choose a stable revision")
		}
		bindAlias(next, obj(canonical(old.body)))
		next["action"], next["restored_revision"] = "rolled_back", rev
	}
	if next["action"] != "paused" {
		if _, err := s.check(next); err != nil {
			return nil, err
		}
	}
	if op == "promote" && current.endpoint == next["endpoint"] && current.endpointDigest == next["endpoint_digest"] && current.budgetDigest == next["budget_digest"] {
		return nil, conflictText("Choose a different destination")
	}
	if err := s.save(next); err != nil {
		return nil, err
	}
	return s.describe(next), nil
}
