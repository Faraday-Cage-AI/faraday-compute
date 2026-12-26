package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// The read side of checkpoint_share_api for the home workspace: who a saved model is
// shared with, and each grant's history. Creating a grant that carries an allowance
// and revoking one need the active compute profile and the controller, which Python
// keeps, so POST /v1/managed-runs/{run}/shares and DELETE /v1/checkpoint-grants/{grant}
// are not served here.

var (
	sharesRoute  = regexp.MustCompile(`^/v1/managed-runs/([^/]+)/shares$`)
	historyRoute = regexp.MustCompile(`^/v1/checkpoint-grants/([^/]+)/history$`)
	grantRoute   = regexp.MustCompile(`^/v1/checkpoint-grants/([^/]+)$`)
)

const (
	shareDenied     = "This checkpoint is unavailable. Check project membership, source approval and link expiry."
	shareUnverified = "Could not verify checkpoint access. Refresh before trying again."
	maxCursor       = int64(1<<63 - 1)
)

var errShareDenied = apiError{403, shareDenied}

// validation reports a rejected parameter like FastAPI's handler: a name that is not
// a schema property is reported as "field".
func validation(w http.ResponseWriter, name, kind, message string) {
	if !schemaFields[name] {
		name = "field"
	}
	traceValidation(w, name, kind, message)
}

// beforeCursor reads Query(None, ge=1, le=2**63-1). The last value wins, as in FastAPI.
func beforeCursor(w http.ResponseWriter, rawQuery string) (int64, bool) {
	var value string
	var found bool
	for field := range strings.SplitSeq(rawQuery, "&") {
		key, raw, _ := strings.Cut(field, "=")
		if name, err := url.QueryUnescape(key); err == nil && name == "before" {
			found = true
			value, _ = url.QueryUnescape(raw)
		}
	}
	if !found {
		return maxCursor, true
	}
	raw := strings.TrimSpace(value)
	if whole, frac, ok := strings.Cut(raw, "."); ok && frac != "" && strings.Trim(frac, "0") == "" {
		raw = whole
	}
	n, err := strconv.ParseInt(raw, 10, 64)
	switch {
	case err != nil && !errors.Is(err, strconv.ErrRange):
		validation(w, "before", "int_parsing", "Enter a whole number.")
	case n < 1:
		validation(w, "before", "greater_than_equal", "Increase this value to the allowed range.")
	case err != nil:
		validation(w, "before", "less_than_equal", "Reduce this value to the allowed range.")
	default:
		return n, true
	}
	return 0, false
}

// shareOwner is checkpoint_sharing._owner for a read: an active administrator of
// the home workspace, and still a configured one if the sign-in list says they
// must be.
func (a *api) shareOwner(ctx context.Context, q database.Queries, p principal) (string, error) {
	return a.shareOwnerAt(ctx, q, p, false)
}

// shareOwnerAt holds the membership through commit when lock is set, so a stale
// session cannot write after a simultaneous demotion or removal.
func (a *api) shareOwnerAt(ctx context.Context, q database.Queries, p principal, lock bool) (string, error) {
	if p.memberID == "" || p.method != "cloudflare_access" && p.method != "cognito" {
		return "", errShareDenied
	}
	d := a.directory()
	var role, email string
	var configured int64
	query := "SELECT role, email, configured FROM control.workspace_members WHERE realm=$1 AND space='home' AND id=$2 AND status='active'"
	if lock {
		query += " FOR SHARE"
	}
	err := q.QueryRow(ctx, query, d.realm, p.memberID).Scan(&role, &email, &configured)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", errShareDenied
	}
	if err != nil {
		return "", err
	}
	listed := false
	for _, allowed := range d.emails {
		listed = listed || strings.EqualFold(allowed, email)
	}
	if role != "admin" || configured != 0 && !listed {
		return "", errShareDenied
	}
	return email, nil
}

func shareError(w http.ResponseWriter, err error) {
	var e apiError
	switch {
	case errors.As(err, &e):
		if e == errShareDenied {
			w.Header().Set("X-Faraday-Permission", "role")
		}
		reject(w, e.code, e.message)
	default:
		reject(w, 503, shareUnverified)
	}
}

// checkpointShares serves the share routes. It reports whether it took the path.
func (a *api) checkpointShares(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path := r.URL.Path
	shares, history := sharesRoute.FindStringSubmatch(path), historyRoute.FindStringSubmatch(path)
	grant := grantRoute.FindStringSubmatch(path)
	if ws.space != "home" || shares == nil && history == nil && grant == nil {
		return false
	}
	if a.writesGrant(w, r, ws, p, shares, grant) {
		return true
	}
	if r.Method != "GET" || grant != nil {
		return false
	}
	raw := ""
	if shares != nil {
		raw = shares[1]
	} else {
		raw = history[1]
	}
	identifier := traceUUID(raw)
	if identifier == "" {
		name := "run"
		if history != nil {
			name = "grant"
		}
		validation(w, name, "invalid", "Check this value and its related fields.")
		return true
	}
	identifier = strings.ReplaceAll(identifier, "-", "")
	before, ok := beforeCursor(w, r.URL.RawQuery)
	if !ok {
		return true
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return true
	}
	var out object
	err := a.db.Read(r.Context(), ws.schema, func(q database.Queries) error {
		email, err := a.shareOwner(r.Context(), q, p)
		if err != nil {
			return err
		}
		if shares != nil {
			out, err = a.grantList(r.Context(), q, ws, email, identifier, before)
		} else {
			out, err = a.grantHistory(r.Context(), q, ws, identifier, before)
		}
		return err
	})
	if err != nil {
		shareError(w, err)
		return true
	}
	respond(w, 200, out)
	return true
}

// optionalValue turns a SQL NULL into JSON null.
func optionalValue[T any](v *T) any {
	if v == nil {
		return nil
	}
	return *v
}

func (a *api) grantList(ctx context.Context, q database.Queries, ws workspace, email, run string, before int64) (object, error) {
	rows, err := q.Query(ctx, "SELECT w.id, w.name FROM control.workspace_members m JOIN control.workspaces w ON w.id=m.space "+
		"WHERE m.realm=$1 AND m.email=$2 AND m.space<>'home' AND m.role='admin' AND m.status='active' ORDER BY w.name", a.directory().realm, email)
	if err != nil {
		return nil, err
	}
	targets := []any{}
	for rows.Next() {
		var id, name string
		if err := rows.Scan(&id, &name); err != nil {
			rows.Close()
			return nil, err
		}
		targets = append(targets, object{"id": id, "name": name})
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, err
	}
	// A usable artifact is not required to inspect history or remove a grant.
	rows, err = q.Query(ctx, "SELECT g.rowid, g.id, g.target, g.expires_at, g.permissions, g.allowance_micro, g.committed_micro, g.grantor, g.submitted_by, "+
		"g.artifact_sha256, g.project, g.created_at, g.revoked_at, w.name FROM control.checkpoint_shares g JOIN control.workspaces w ON g.target=w.id "+
		"WHERE g.realm=$1 AND g.tenant=$2 AND g.run_id=$3 AND g.rowid<$4 ORDER BY g.rowid DESC LIMIT 21", a.directory().realm, ws.tenant, run, before)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []any{}
	var cursor, last int64
	for rows.Next() {
		var id, target, permissions, grantor, sha, project, name string
		var expires, allowance, committed, created int64
		var submitted *string
		var revoked *int64
		if err := rows.Scan(&cursor, &id, &target, &expires, &permissions, &allowance, &committed, &grantor, &submitted, &sha, &project, &created, &revoked, &name); err != nil {
			return nil, err
		}
		if len(items) == 20 {
			// A twenty-first row only says there is another page.
			return object{"targets": targets, "items": items, "next_before": jsonInt(last)}, rows.Err()
		}
		var granted []any
		if err := json.Unmarshal([]byte(permissions), &granted); err != nil {
			return nil, err
		}
		items = append(items, object{
			"id": id, "workspace": target, "expires_at": jsonInt(expires), "permissions": granted,
			"allowance_usd": dollars(allowance), "remaining_usd": dollars(allowance - committed),
			"target_name": name, "run_id": run, "submitted_by": optionalValue(submitted), "grantor": grantor,
			"artifact_sha256": sha, "project": project, "created_at": jsonInt(created), "revoked_at": optionalValue(revoked),
		})
		last = cursor
	}
	return object{"targets": targets, "items": items, "next_before": nil}, rows.Err()
}

func (a *api) grantHistory(ctx context.Context, q database.Queries, ws workspace, grant string, before int64) (object, error) {
	var found string
	err := q.QueryRow(ctx, "SELECT id FROM control.checkpoint_shares WHERE realm=$1 AND tenant=$2 AND id=$3", a.directory().realm, ws.tenant, grant).Scan(&found)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, errShareDenied
	}
	if err != nil {
		return nil, err
	}
	rows, err := q.Query(ctx, "SELECT seq, at, member, action, session_id, committed_micro FROM control.checkpoint_share_events WHERE grant_id=$1 AND seq<$2 ORDER BY seq DESC LIMIT 51", grant, before)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []any{}
	for rows.Next() {
		var seq, at int64
		var member, action string
		var session *string
		var committed *int64
		if err := rows.Scan(&seq, &at, &member, &action, &session, &committed); err != nil {
			return nil, err
		}
		if len(items) == 50 {
			return object{"items": items, "next_before": items[49].(object)["seq"]}, rows.Err()
		}
		items = append(items, object{"seq": jsonInt(seq), "at": jsonInt(at), "member": member, "action": action,
			"session_id": optionalValue(session), "committed_micro": optionalValue(committed)})
	}
	return object{"items": items, "next_before": nil}, rows.Err()
}

// writesGrant takes the routes that create and withdraw a grant. It reports
// whether it answered.
func (a *api) writesGrant(w http.ResponseWriter, r *http.Request, ws workspace, p principal, shares, grant []string) bool {
	switch {
	case shares != nil && r.Method == "POST":
		run := traceUUID(shares[1])
		if run == "" {
			validation(w, "run", "invalid", "Check this value and its related fields.")
			return true
		}
		if !a.writeReady(w) {
			return true
		}
		a.createGrant(w, r, ws, p, strings.ReplaceAll(run, "-", ""))
	case grant != nil && r.Method == "DELETE":
		id := traceUUID(grant[1])
		if id == "" {
			validation(w, "grant", "invalid", "Check this value and its related fields.")
			return true
		}
		if !a.writeReady(w) {
			return true
		}
		a.revokeGrant(w, r, ws, p, strings.ReplaceAll(id, "-", ""))
	default:
		return false
	}
	return true
}

func (a *api) writeReady(w http.ResponseWriter) bool {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return false
	}
	return true
}
