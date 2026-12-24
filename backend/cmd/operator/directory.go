package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
	"golang.org/x/text/cases"
)

type object = map[string]any
type apiError struct {
	code    int
	message string
}

func (e apiError) Error() string { return e.message }

func conflict(message string) error { return apiError{409, message} }

var forbidden = apiError{403, "You do not have access to this workspace action."}
var malformed = apiError{422, "Invalid request body"}

func result(w http.ResponseWriter, status int, out any, err error) {
	var e apiError
	switch {
	case err == nil:
		respond(w, status, out)
	case errors.As(err, &e):
		reject(w, e.code, e.message)
	case errors.Is(err, pgx.ErrNoRows):
		reject(w, 404, "Resource not found")
	default:
		reject(w, 503, unavailable.detail)
	}
}

func decodeBody(w http.ResponseWriter, r *http.Request, v any) error {
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20))
	dec.DisallowUnknownFields()
	dec.UseNumber()
	if dec.Decode(v) != nil || dec.Decode(new(any)) != io.EOF {
		return malformed
	}
	return nil
}

func randomID(size int) string {
	b := make([]byte, size)
	rand.Read(b)
	return hex.EncodeToString(b)
}

type directory struct {
	realm  string
	emails []string
}
type member struct {
	ID        string `json:"id"`
	Email     string `json:"email"`
	Role      string `json:"role"`
	Status    string `json:"status"`
	Expires   *int64 `json:"expires"`
	Protected bool   `json:"protected"`
}

func (d directory) members(ctx context.Context, q database.Queries, space, email string) ([]member, error) {
	rows, err := q.Query(ctx, `SELECT id,email,role,status,expires,configured FROM control.workspace_members WHERE realm=$1 AND space=$2 AND ($3='' OR email=$3) ORDER BY rowid`, d.realm, space, email)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	list := []member{}
	for rows.Next() {
		var m member
		var configured int
		if err := rows.Scan(&m.ID, &m.Email, &m.Role, &m.Status, &m.Expires, &configured); err != nil {
			return nil, err
		}
		m.Protected = space == "home" && len(d.emails) > 0 && m.Email == d.emails[0]
		switch {
		case m.Protected:
			m.Role, m.Status, m.Expires = "admin", "active", nil
		case m.Status == "removed" || configured != 0 && !slices.Contains(d.emails, m.Email):
			continue
		case m.Status == "pending" && (m.Expires == nil || *m.Expires <= time.Now().Unix()):
			m.Status = "expired"
		}
		list = append(list, m)
	}
	return list, rows.Err()
}

func (d directory) access(ctx context.Context, q database.Queries, space string, p principal) (member, error) {
	if p.method == "operator_token" {
		return member{Role: "admin", Status: "active"}, nil
	}
	if p.email == "" {
		return member{}, forbidden
	}
	list, err := d.members(ctx, q, space, p.email)
	if err != nil || len(list) == 0 {
		return member{}, err
	}
	return list[0], nil
}

func audit(ctx context.Context, q database.Queries, space, actor, action, email, role string) error {
	if actor == "" {
		actor = "operator-token"
	}
	_, err := q.Exec(ctx, `INSERT INTO control.workspace_events(at,space,actor,action,subject,role) VALUES($1,$2,$3,$4,NULLIF($5,''),NULLIF($6,''))`, timestamp(time.Now()), space, actor, action, email, role)
	return err
}

func (d directory) list(ctx context.Context, q database.Queries, p principal) (any, error) {
	rows, err := q.Query(ctx, "SELECT id,name FROM workspaces ORDER BY rowid")
	if err != nil {
		return nil, err
	}
	spaces, err := pgx.CollectRows(rows, pgx.RowToStructByPos[struct{ ID, Name string }])
	if err != nil {
		return nil, err
	}
	items := []object{}
	canCreate := false
	for _, s := range spaces {
		m, err := d.access(ctx, q, s.ID, p)
		if err != nil {
			return nil, err
		}
		var invite any
		switch m.Status {
		case "pending":
			invite = m.ID
		case "active":
			if s.ID == "home" {
				canCreate = m.Role == "admin"
			}
		default:
			continue
		}
		items = append(items, object{"id": s.ID, "name": s.Name, "role": m.Role, "invitation": invite, "expires": m.Expires})
	}
	var email any
	if p.email != "" {
		email = p.email
	}
	return object{"workspaces": items, "can_create": canCreate, "company_sign_in": len(d.emails) > 0, "email": email}, nil
}

func (d directory) create(ctx context.Context, q database.Queries, p principal, name string) (any, error) {
	normalized := cases.Fold().String(name)
	var exists bool
	var count int
	if err := q.QueryRow(ctx, "SELECT count(*),count(*) FILTER(WHERE normalized=$1)>0 FROM workspaces", normalized).Scan(&count, &exists); err != nil {
		return nil, err
	}
	if exists {
		return nil, conflict("There is already a workspace with that name")
	}
	if count >= 16 {
		return nil, conflict("This installation has reached its workspace limit")
	}
	id := "ws-" + randomID(8)
	if _, err := q.Exec(ctx, "INSERT INTO workspaces(id,name,normalized) VALUES($1,$2,$3)", id, name, normalized); err != nil {
		return nil, err
	}
	if _, err := q.Exec(ctx, "SELECT control.provision_workspace($1)", strings.Replace(id, "-", "_", 1)); err != nil {
		return nil, err
	}
	if p.email != "" {
		if _, err := q.Exec(ctx, "INSERT INTO workspace_members VALUES($1,$2,$3,$4,'admin','active',NULL,0)", d.realm, id, p.email, randomID(16)); err != nil {
			return nil, err
		}
	}
	return object{"id": id, "name": name}, audit(ctx, q, id, p.email, "created", "", "")
}

var inviteEmail = regexp.MustCompile(`^[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$`)

func (d directory) administer(ctx context.Context, q database.Queries, p principal, action, space, id, email, role, name string) (any, error) {
	if action == "list" {
		return d.list(ctx, q, p)
	}
	actor, err := d.access(ctx, q, space, p)
	if err != nil {
		return nil, err
	}
	if action == "accept" {
		if actor.Status != "pending" || actor.ID != id {
			return nil, forbidden
		}
		if _, err = q.Exec(ctx, "UPDATE workspace_members SET status='active',expires=NULL WHERE id=$1", id); err != nil {
			return nil, err
		}
		return object{"id": space}, audit(ctx, q, space, p.email, "joined", p.email, actor.Role)
	}
	if actor.Status != "active" || actor.Role != "admin" {
		return nil, forbidden
	}
	if action == "create" {
		return d.create(ctx, q, p, name)
	}
	var found bool
	if err = q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM workspaces WHERE id=$1)", space).Scan(&found); err != nil {
		return nil, err
	}
	if !found {
		return nil, pgx.ErrNoRows
	}
	members, err := d.members(ctx, q, space, "")
	if err != nil {
		return nil, err
	}
	if action == "members" {
		return members, nil
	}
	var target member
	admins := 0
	for _, m := range members {
		if m.ID == id {
			target = m
		}
		if m.Role == "admin" && m.Status == "active" {
			admins++
		}
		if action == "invited" && m.Email == email && m.Status != "expired" {
			return nil, conflict("This person is already a member or has a pending invite")
		}
	}
	if action == "invited" {
		if len(d.emails) == 0 {
			return nil, conflict("Set up company sign-in before inviting people")
		}
		id = randomID(16)
		configured := 0
		if space == "home" && slices.Contains(d.emails, email) {
			configured = 1
		}
		if _, err = q.Exec(ctx, "DELETE FROM workspace_members WHERE realm=$1 AND space=$2 AND email=$3", d.realm, space, email); err != nil {
			return nil, err
		}
		if _, err = q.Exec(ctx, "INSERT INTO workspace_members VALUES($1,$2,$3,$4,$5,'pending',$6,$7)", d.realm, space, email, id, role, time.Now().Unix()+7*86400, configured); err != nil {
			return nil, err
		}
		return object{"id": id}, audit(ctx, q, space, p.email, action, email, role)
	}
	if target.ID == "" {
		return nil, pgx.ErrNoRows
	}
	if target.Protected || target.Email == p.email {
		return nil, conflict("You cannot change your own access or the recovery administrator")
	}
	if role != "" && target.Status != "active" {
		return nil, conflict("Cancel the invitation and invite again with the new role")
	}
	if target.Status == "active" && target.Role == "admin" && role != "admin" && admins < 2 {
		return nil, conflict("Add another active administrator first")
	}
	if role == "" {
		_, err = q.Exec(ctx, "UPDATE workspace_members SET status='removed',expires=NULL WHERE id=$1", id)
	} else {
		_, err = q.Exec(ctx, "UPDATE workspace_members SET role=$1 WHERE id=$2", role, id)
	}
	if err != nil {
		return nil, err
	}
	if role != "admin" {
		tag, err := q.Exec(ctx, "UPDATE budget_emails SET enabled=0,revision=revision+1,attempt=NULL WHERE realm=$1 AND space=$2 AND member=$3 AND enabled=1", d.realm, space, id)
		if err != nil {
			return nil, err
		}
		if tag.RowsAffected() > 0 {
			if err = audit(ctx, q, space, p.email, "budget_emails_disabled", "", ""); err != nil {
				return nil, err
			}
		}
		if _, err = q.Exec(ctx, "UPDATE billing_contacts SET member=NULL,revision=revision+1 WHERE realm=$1 AND space=$2 AND member=$3", d.realm, space, id); err != nil {
			return nil, err
		}
	}
	return object{"id": id}, audit(ctx, q, space, p.email, action, target.Email, role)
}

func (a *api) workspaceRoutes(w http.ResponseWriter, r *http.Request, p principal) {
	mux := http.NewServeMux()
	route := func(pattern, action string) {
		mux.HandleFunc(pattern, func(w http.ResponseWriter, r *http.Request) {
			if a.db == nil {
				reject(w, 503, unavailable.detail)
				return
			}
			var name, email, role string
			status := 200
			space := r.PathValue("space")
			if space == "" {
				space = "home"
			}
			switch action {
			case "create":
				var body struct {
					Name string `json:"name"`
				}
				if decodeBody(w, r, &body) != nil {
					reject(w, 422, malformed.message)
					return
				}
				body.Name = strings.TrimSpace(body.Name)
				first, _ := utf8.DecodeRuneInString(body.Name)
				if utf8.RuneCountInString(body.Name) > 48 || (!unicode.IsLetter(first) && !unicode.IsNumber(first)) || strings.IndexFunc(body.Name, func(c rune) bool { return !unicode.IsPrint(c) }) >= 0 {
					reject(w, 422, malformed.message)
					return
				}
				name = strings.Join(strings.Fields(body.Name), " ")
				status = 201
			case "invited", "role_changed":
				var body map[string]string
				if decodeBody(w, r, &body) != nil {
					reject(w, 422, malformed.message)
					return
				}
				role = strings.TrimSpace(body["role"])
				if !slices.Contains([]string{"admin", "operator", "viewer"}, role) {
					reject(w, 422, malformed.message)
					return
				}
				if action == "invited" {
					body["email"] = strings.TrimSpace(body["email"])
					if len(body) != 2 || len(body["email"]) > 254 || !inviteEmail.MatchString(body["email"]) || strings.Contains(body["email"], "..") {
						reject(w, 422, malformed.message)
						return
					}
					email = strings.ToLower(body["email"])
					status = 201
				} else if len(body) != 1 {
					reject(w, 422, malformed.message)
					return
				}
			}
			tx := a.db.Write
			if r.Method == "GET" {
				tx = a.db.Read
			}
			var out any
			err := tx(r.Context(), "control", func(q database.Queries) error {
				var err error
				out, err = a.directory().administer(r.Context(), q, p, action, space, r.PathValue("id"), email, role, name)
				return err
			})
			result(w, status, out, err)
		})
	}
	route("GET /v1/workspaces", "list")
	route("POST /v1/workspaces", "create")
	route("GET /v1/workspaces/{space}/members", "members")
	route("POST /v1/workspaces/{space}/invitations", "invited")
	route("POST /v1/workspaces/{space}/invitations/{id}/accept", "accept")
	route("PATCH /v1/workspaces/{space}/members/{id}", "role_changed")
	route("DELETE /v1/workspaces/{space}/members/{id}", "removed")
	mux.ServeHTTP(w, r)
}

func (a *api) directory() directory {
	if a.company == nil {
		return directory{realm: hash("\x00\x00")}
	}
	return directory{a.company.realm, a.company.emails}
}

func (a *api) bootstrap(ctx context.Context) error {
	d := a.directory()
	return a.db.Write(ctx, "control", func(q database.Queries) error {
		if _, err := q.Exec(ctx, "INSERT INTO workspaces VALUES('home',$1,$2) ON CONFLICT DO NOTHING", a.tenant, cases.Fold().String(a.tenant)); err != nil {
			return err
		}
		for _, email := range d.emails {
			if _, err := q.Exec(ctx, "INSERT INTO workspace_members VALUES($1,'home',$2,$3,'admin','active',NULL,1) ON CONFLICT DO NOTHING", d.realm, email, randomID(16)); err != nil {
				return err
			}
		}
		members, err := d.members(ctx, q, "home", "")
		if err != nil {
			return err
		}
		admins := []string{}
		for _, m := range members {
			if m.Status == "active" && m.Role == "admin" {
				admins = append(admins, m.ID)
			}
		}
		for _, cleanup := range []struct{ sql, action string }{
			{"UPDATE billing_contacts SET member=NULL,revision=revision+1 WHERE realm=$1 AND space='home' AND member IS NOT NULL AND member<>ALL($2)", "billing_contact_cleared"},
			{"UPDATE budget_emails SET enabled=0,revision=revision+1,attempt=NULL WHERE realm=$1 AND space='home' AND enabled=1 AND member<>ALL($2)", "budget_emails_disabled"},
		} {
			tag, err := q.Exec(ctx, cleanup.sql, d.realm, admins)
			if err != nil {
				return err
			}
			for range tag.RowsAffected() {
				if err := audit(ctx, q, "home", "configuration", cleanup.action, "", ""); err != nil {
					return err
				}
			}
		}
		return nil
	})
}
