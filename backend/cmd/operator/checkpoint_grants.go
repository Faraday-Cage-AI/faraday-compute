package main

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"regexp"
	"slices"
	"sort"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
	"github.com/jackc/pgx/v5"
)

// Creating and withdrawing a checkpoint grant: the write side of
// checkpoint_share_api for the home workspace. A grant gives another workspace
// of the same company time-limited access to one saved model, and lets that
// workspace spend a fixed allowance of the owner's money on evaluating or
// serving it. Nothing here takes a hold or starts compute: a hold is taken only
// when a session starts, in the transaction that rechecks the grant.
//
// Every check is repeated on the server in the transaction that writes: the
// signed-in administrator's current membership, the recipient's administrator,
// the model's release state, source consent for the recipient, and the expiry.

var (
	grantTarget     = regexp.MustCompile(`^ws-[a-f0-9]{16}$`)
	grantDigest     = regexp.MustCompile(`^[a-f0-9]{64}$`)
	grantPermission = []string{"inspect", "evaluate", "serve"}
)

const (
	maxGrantDays    = 30
	notInspectable  = "Choose the original training run with a passing evaluation"
	checkpointMoved = "The checkpoint changed. Open it again before sharing."
	grantIDUsed     = "That link ID has been used. Refresh access before trying again."
	grantExpiry     = "Choose an expiry within 30 days"
)

// shareClock is the clock grants are checked against.
var shareClock = time.Now

// grantRequest is the Grant model of checkpoint_sharing.
type grantRequest struct {
	id, artifact, workspace string
	permissions             []string
	expires                 int64
	allowance               budget.Decimal
}

func parseGrant(body object, errs *validationErrors) grantRequest {
	var g grantRequest
	if raw, present := body["id"]; !present {
		errs.add("missing", "id")
	} else if s, ok := raw.(string); !ok || traceUUID(s) == "" {
		errs.add("uuid_parsing", "id")
	} else {
		g.id = traceUUID(s)
		g.id = g.id[:8] + g.id[9:13] + g.id[14:18] + g.id[19:23] + g.id[24:]
	}
	g.artifact, _ = text(errs, body, "artifact_sha256", true, 0, 1<<20, grantDigest)
	g.workspace, _ = text(errs, body, "workspace", true, 0, 1<<20, grantTarget)
	switch list := body["permissions"].(type) {
	case nil:
		if _, present := body["permissions"]; present {
			errs.add("list_type", "permissions")
		} else {
			errs.add("missing", "permissions")
		}
	case []any:
		switch {
		case len(list) < 1:
			errs.add("too_short", "permissions")
		case len(list) > 3:
			errs.add("too_long", "permissions")
		}
		for i, item := range list {
			name, _ := item.(string)
			if !slices.Contains(grantPermission, name) {
				errs.add("literal_error", "permissions", i)
				continue
			}
			g.permissions = append(g.permissions, name)
		}
	default:
		errs.add("list_type", "permissions")
	}
	if n, ok := intField(errs, body, "expires_at", true, true, 1, 1<<63-1, 0); ok {
		g.expires = n
	}
	if _, present := body["allowance_usd"]; present {
		g.allowance, _ = usdField(errs, body, "allowance_usd")
	} else {
		g.allowance = budget.Decimal{Text: "0"}
	}
	extras(errs, body, "id", "artifact_sha256", "workspace", "permissions", "expires_at", "allowance_usd")
	if len(*errs) == 0 {
		sorted := slices.Clone(g.permissions)
		sort.Strings(sorted)
		if len(slices.Compact(sorted)) != len(sorted) {
			errs.add(valueFailure("Choose each permission once"))
		} else if (g.allowance.Micro > 0) != (slices.Contains(g.permissions, "evaluate") || slices.Contains(g.permissions, "serve")) {
			errs.add(valueFailure("Set an allowance only when granting evaluation or serving"))
		}
		g.permissions = sorted
	}
	return g
}

// targetAdmin is _target_admin: the administrator who holds the recipient
// workspace today. The grant records them, and a different administrator of that
// workspace later is not the person who accepted it.
func (a *api) targetAdmin(ctx context.Context, q database.Queries, space, email string, lock bool) (string, error) {
	query := "SELECT id FROM control.workspace_members WHERE realm=$1 AND space=$2 AND email=$3 AND status='active' AND role='admin'"
	if lock {
		query += " FOR SHARE"
	}
	var id string
	err := q.QueryRow(ctx, query, a.directory().realm, space, email).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", errShareDenied
	}
	return id, err
}

// shareParent is what a grant needs to know of the model it shares.
type shareParent struct {
	artifactSHA string
	project     string
	submittedBy any
	evidence    string
	policies    []any
	// allowance checks, read from the model's saved profile
	profileName string
	model       string
	native      bool
	cleaned     bool
}

// sharedModel reads the model a grant would name, from the Go controller's
// checkpoints first and from the run journal otherwise, and applies the
// release and consent rules to either.
func (a *api) sharedModel(ctx context.Context, q database.Queries, ws workspace, run string) (shareParent, error) {
	c, err := loadSavedCheckpoint(ctx, q, ws.tenant, run)
	switch {
	case err == nil:
		if !c.releasable() {
			return shareParent{}, conflict(notInspectable)
		}
		profile, source, err := a.checkpointConsent(ctx, q, ws, c)
		if err != nil {
			return shareParent{}, err
		}
		return shareParent{
			artifactSHA: c.artifactSHA, project: str(profile["project"]), submittedBy: nil,
			evidence: str(source["evidence_kind"]), policies: source["policies"].([]any),
			profileName: c.profile, model: c.model, native: true, cleaned: c.cleanupComplete,
		}, nil
	case !errors.Is(err, notFound):
		return shareParent{}, err
	}
	// A run written by the Python controller.
	journal, err := loadRun(ctx, q, ws.tenant, run)
	if err != nil {
		return shareParent{}, err
	}
	result := obj(journal["result"])
	if journal["serving_from"] != nil || obj(result["artifact"])["kind"] != "causal-lm" || obj(result["evaluation"])["gate_passed"] != true {
		return shareParent{}, conflict(notInspectable)
	}
	profile, err := a.artifactAccess(ctx, q, ws, journal, false)
	if err != nil {
		return shareParent{}, err
	}
	source := obj(journal["source"])
	policies, _ := source["policies"].([]any)
	return shareParent{
		artifactSHA: str(obj(result["artifact"])["sha256"]), project: str(profile["project"]), submittedBy: journal["submitted_by"],
		evidence: str(source["evidence_kind"]), policies: policies, profileName: str(journal["profile"]),
		model: str(obj(journal["request"])["model"]), cleaned: result["cleanup_complete"] == true && journal["phase"] == "stopped",
	}, nil
}

// recipientAllowed is _source: company data must already name the recipient
// workspace in every policy of every input.
func (p shareParent) recipientAllowed(target string) error {
	if p.evidence == "synthetic" {
		return nil
	}
	if len(p.policies) == 0 {
		return errShareDenied
	}
	for _, item := range p.policies {
		principals, _ := obj(item)["principals"].([]any)
		if !slices.Contains(principals, any(target)) {
			return errShareDenied
		}
	}
	return nil
}

// fundedSession checks what a grant with an allowance needs: the model's
// original storage and compute must still be the ones the workspace runs today,
// so a session the grant pays for can be served from the same place.
func (a *api) fundedSession(ctx context.Context, q database.Queries, ws workspace, parent shareParent) error {
	if a.managed == nil || !parent.cleaned {
		return errShareDenied
	}
	active, err := a.managed.activeProfile(ctx, q, ws)
	if err != nil {
		return errShareDenied
	}
	original, err := namedProfile(ctx, q, ws.tenant, parent.profileName)
	if err != nil || active.target != compute.SageMaker || original.target != active.target ||
		active.project != original.project || active.sharedRoot != original.sharedRoot {
		return errShareDenied
	}
	for _, m := range active.models {
		if m["name"] == parent.model {
			return nil
		}
	}
	return errShareDenied
}

// grantTerms is _terms.
func grantTerms(id, target string, expires int64, permissions string, allowance, committed int64) (object, error) {
	var granted []any
	if err := json.Unmarshal([]byte(permissions), &granted); err != nil {
		return nil, err
	}
	return object{
		"id": id, "workspace": target, "expires_at": jsonInt(expires), "permissions": granted,
		"allowance_usd": dollars(allowance), "remaining_usd": dollars(allowance - committed),
	}, nil
}

func (a *api) shareEvent(ctx context.Context, q database.Queries, grant, member, action string, session *string, amount *int64) error {
	_, err := q.Exec(ctx, "INSERT INTO control.checkpoint_share_events(grant_id,at,member,action,session_id,committed_micro) VALUES($1,$2,$3,$4,$5,$6)",
		grant, shareClock().Unix(), member, action, session, amount)
	return err
}

// createGrant is CheckpointShares.grant.
func (a *api) createGrant(w http.ResponseWriter, r *http.Request, ws workspace, p principal, run string) {
	body, errs, ok := decodeForm(w, r)
	if !ok {
		return
	}
	var g grantRequest
	if len(errs) == 0 {
		g = parseGrant(body, &errs)
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	ctx := r.Context()
	var out object
	err := a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		email, err := a.shareOwnerAt(ctx, q, p, true)
		if err != nil {
			return err
		}
		admin, err := a.targetAdmin(ctx, q, g.workspace, email, true)
		if err != nil {
			return err
		}
		parent, err := a.sharedModel(ctx, q, ws, run)
		if err != nil {
			if errors.Is(err, notFound) || errors.Is(err, pgx.ErrNoRows) {
				// Python reports a run it cannot find as a conflict, not a refusal.
				return conflict(shareDenied)
			}
			return err
		}
		if err := parent.recipientAllowed(g.workspace); err != nil {
			return err
		}
		if g.allowance.Micro > 0 {
			if err := a.fundedSession(ctx, q, ws, parent); err != nil {
				return err
			}
		}
		if g.artifact != parent.artifactSHA {
			return conflict(checkpointMoved)
		}
		now := shareClock().Unix()
		if !(now < g.expires && g.expires <= now+maxGrantDays*86400) {
			return conflict(grantExpiry)
		}
		var target, permissions string
		var expires, allowance, committed int64
		err = q.QueryRow(ctx, `
			INSERT INTO control.checkpoint_shares(id,realm,tenant,run_id,artifact_sha256,project,target,grantor,target_admin,submitted_by,permissions,created_at,expires_at,allowance_micro)
			VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14) ON CONFLICT DO NOTHING
			RETURNING target, expires_at, permissions, allowance_micro, committed_micro`,
			g.id, a.directory().realm, ws.tenant, run, g.artifact, parent.project, g.workspace, p.memberID, admin, parent.submittedBy,
			grantJSON(g.permissions), now, g.expires, g.allowance.Micro).Scan(&target, &expires, &permissions, &allowance, &committed)
		if errors.Is(err, pgx.ErrNoRows) {
			return conflict(grantIDUsed)
		}
		if err != nil {
			return err
		}
		if err := a.shareEvent(ctx, q, g.id, p.memberID, "grant", nil, nil); err != nil {
			return err
		}
		out, err = grantTerms(g.id, target, expires, permissions, allowance, committed)
		return err
	})
	if err != nil {
		shareError(w, err)
		return
	}
	respond(w, 201, out)
}

func grantJSON(v any) string {
	raw, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return string(raw)
}

// revokeGrant is CheckpointShares.revoke. The grant stops working at once:
// every later read and every session start checks revoked_at in its own
// transaction. A session that is already running is asked to stop.
func (a *api) revokeGrant(w http.ResponseWriter, r *http.Request, ws workspace, p principal, grant string) {
	ctx := r.Context()
	var session *string
	err := a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		if _, err := a.shareOwnerAt(ctx, q, p, true); err != nil {
			return err
		}
		var revoked *int64
		err := q.QueryRow(ctx, "SELECT revoked_at FROM control.checkpoint_shares WHERE realm=$1 AND tenant=$2 AND id=$3 FOR UPDATE", a.directory().realm, ws.tenant, grant).Scan(&revoked)
		if errors.Is(err, pgx.ErrNoRows) {
			return errShareDenied
		}
		if err != nil {
			return err
		}
		if revoked != nil {
			return nil
		}
		if _, err := q.Exec(ctx, "UPDATE control.checkpoint_shares SET revoked_at=$1 WHERE id=$2", shareClock().Unix(), grant); err != nil {
			return err
		}
		if err := a.shareEvent(ctx, q, grant, p.memberID, "revoke", nil, nil); err != nil {
			return err
		}
		err = q.QueryRow(ctx, "SELECT session_id FROM control.checkpoint_share_events WHERE grant_id=$1 AND action IN ('evaluate','serve') ORDER BY seq DESC LIMIT 1", grant).Scan(&session)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		return err
	})
	if err != nil {
		shareError(w, err)
		return
	}
	if session != nil {
		// The newest session of the grant is asked to stop. A session that already
		// finished, or one the Python controller owns, has nothing to cancel.
		a.stopShareSession(ctx, ws, *session, actorOf(p))
	}
	respond(w, 200, object{"revoked": true})
}

// stopShareSession asks a session a grant started to stop. Only a run this
// controller owns can be cancelled here.
func (a *api) stopShareSession(ctx context.Context, ws workspace, session, by string) {
	if a.managed == nil {
		return
	}
	if _, err := a.managed.space(ws).Cancel(ctx, session, "The checkpoint grant was withdrawn", by); err != nil && !errors.Is(err, runs.ErrNotFound) {
		slog.Error("could not stop the session of a revoked grant", "session", session, "error", err)
	}
}
