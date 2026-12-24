package main

import (
	"context"
	"crypto/rsa"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"math/big"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/golang-jwt/jwt/v5"
	"github.com/jackc/pgx/v5"
)

type company struct {
	team, audience, origin, realm, issuer string
	emails                                []string
	mu                                    sync.Mutex
	keys                                  map[string]*rsa.PublicKey
	refreshed, retry                      time.Time
}

func loadCompany() (*company, error) {
	env := func(key string) string { return strings.TrimSpace(os.Getenv("FARADAY_" + key)) }
	c := &company{team: env("ACCESS_TEAM"), audience: env("ACCESS_AUDIENCE"), origin: env("STUDIO_ORIGIN")}
	for _, s := range strings.Split(env("ACCESS_EMAILS"), ",") {
		if email := strings.ToLower(strings.TrimSpace(s)); email != "" {
			if len(email) > 254 || !regexp.MustCompile(`^[^@\s*]+@[^@\s*]+\.[^@\s*]+$`).MatchString(email) {
				return nil, errors.New("invalid Access email")
			}
			c.emails = append(c.emails, email)
		}
	}
	if c.team+c.audience+c.origin == "" && len(c.emails) == 0 {
		return nil, nil
	}
	u, err := url.Parse(c.origin)
	if err != nil || u.Hostname() == "" || c.origin != "https://"+u.Host || len(c.emails) == 0 || !regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`).MatchString(c.team) || !regexp.MustCompile(`^[a-f0-9]{64}$`).MatchString(c.audience) {
		return nil, errors.New("invalid company sign-in configuration")
	}
	c.issuer = "https://" + c.team + ".cloudflareaccess.com"
	c.realm = hash(strings.Join([]string{c.team, c.audience, c.origin}, "\x00"))
	return c, nil
}

var offline = errors.New("verification unavailable")

func (c *company) key(ctx context.Context, kid string) (*rsa.PublicKey, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if time.Now().Before(c.retry) {
		return nil, offline
	}
	age := time.Since(c.refreshed)
	if age >= 5*time.Minute || c.keys[kid] == nil && age >= 30*time.Second {
		if err := c.refresh(ctx); err != nil {
			c.retry = time.Now().Add(5 * time.Second)
			return nil, offline
		}
	}
	if c.keys[kid] == nil {
		return nil, invalid
	}
	return c.keys[kid], nil
}

func (c *company) refresh(ctx context.Context) error {
	req, err := http.NewRequestWithContext(ctx, "GET", c.issuer+"/cdn-cgi/access/certs", nil)
	if err != nil {
		return err
	}
	client := http.Client{Timeout: 5 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return offline
	}
	return c.decodeKeys(resp.Body)
}

func (c *company) decodeKeys(body io.Reader) error {
	var set struct {
		Keys []struct{ Kid, Kty, Use, Alg, N, E string }
	}
	if err := json.NewDecoder(io.LimitReader(body, 1<<20)).Decode(&set); err != nil {
		return err
	}
	keys := map[string]*rsa.PublicKey{}
	for _, k := range set.Keys {
		if k.Kty != "RSA" || k.Use != "" && k.Use != "sig" || k.Alg != "" && k.Alg != "RS256" {
			continue
		}
		n, e1 := base64.RawURLEncoding.DecodeString(k.N)
		e, e2 := base64.RawURLEncoding.DecodeString(k.E)
		if e1 != nil || e2 != nil || len(n) < 256 || len(e) > 4 {
			continue
		}
		keys[k.Kid] = &rsa.PublicKey{N: new(big.Int).SetBytes(n), E: int(new(big.Int).SetBytes(e).Int64())}
	}
	c.keys = keys
	c.refreshed = time.Now()
	return nil
}

var roleDenied = &denial{403, "Ask a workspace administrator for access."}
var badJWT = &denial{401, "Company sign-in is not valid. Sign in again."}

func (c *company) authenticate(r *http.Request, db *database.DB, ws workspace) (principal, *denial) {
	h := r.Header
	raw := h.Get("Cf-Access-Jwt-Assertion")
	if raw == "" {
		return principal{}, required
	}
	if len(raw) > 16384 || len(h.Values("Cf-Access-Jwt-Assertion")) != 1 {
		return principal{}, badJWT
	}
	claims := jwt.MapClaims{}
	_, err := jwt.ParseWithClaims(raw, claims, func(t *jwt.Token) (any, error) {
		kid, _ := t.Header["kid"].(string)
		if len(kid) < 1 || len(kid) > 256 {
			return nil, invalid
		}
		return c.key(r.Context(), kid)
	}, jwt.WithValidMethods([]string{"RS256"}), jwt.WithIssuer(c.issuer), jwt.WithAudience(c.audience), jwt.WithExpirationRequired(), jwt.WithIssuedAt(), jwt.WithJSONNumber())
	if errors.Is(err, offline) {
		return principal{}, &denial{503, "Company sign-in verification is unavailable. Try again shortly."}
	}
	email, ok := claims["email"].(string)
	sub, _ := claims["sub"].(string)
	if err != nil || !ok || sub == "" || claims["type"] != "app" {
		return principal{}, badJWT
	}
	p := principal{method: "cloudflare_access", email: strings.ToLower(email)}
	for _, field := range []string{"iat", "nbf", "exp"} {
		n, _ := claims[field].(json.Number)
		v, err := n.Int64()
		if err != nil {
			return principal{}, badJWT
		}
		if field == "exp" {
			p.expires = v
		}
	}
	origin, site := h.Get("Origin"), h.Get("Sec-Fetch-Site")
	if h.Values("Origin") != nil && origin != c.origin || h.Values("Sec-Fetch-Site") != nil && site != "same-origin" && site != "none" || len(h.Values("Origin")) > 1 {
		return principal{}, &denial{403, "Use Studio from its configured address."}
	}
	write := r.Method != "GET" && r.Method != "HEAD" && r.Method != "OPTIONS"
	if write && (origin != c.origin || h.Get("X-Faraday-CSRF") != "1") {
		return principal{}, &denial{403, "Reload Studio before changing this workspace."}
	}
	if db == nil {
		return principal{}, unavailable
	}
	return c.authorize(r, db, ws, p, write)
}

func (c *company) authorize(r *http.Request, db *database.DB, ws workspace, p principal, write bool) (principal, *denial) {
	ctx := r.Context()
	path := r.URL.Path
	binding := r.Header.Values("X-Faraday-Member")
	var chooser bool
	configured := slices.Contains(c.emails, p.email)
	err := db.Read(ctx, "control", func(q database.Queries) error {
		err := q.QueryRow(ctx, `SELECT role,id FROM workspace_members WHERE realm=$1 AND space=$2 AND email=$3 AND status='active' AND (configured=0 OR $4)`, c.realm, ws.space, p.email, configured).Scan(&p.role, &p.memberID)
		if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		if ws.space == "home" && p.email == c.emails[0] {
			p.role = "admin"
		}
		if ws.space == "home" && binding == nil && (path == "/v1/session" || path == "/v1/workspaces" || strings.HasPrefix(path, "/v1/workspaces/")) {
			return q.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM workspace_members WHERE realm=$1 AND email=$2 AND (configured=0 OR $3) AND (status='active' OR (status='pending' AND expires>extract(epoch from now()))))`, c.realm, p.email, configured).Scan(&chooser)
		}
		return nil
	})
	if err != nil {
		return principal{}, unavailable
	}
	if chooser {
		if path != "/v1/session" {
			return p, nil
		}
		if r.URL.Query().Get("choose") == "1" {
			p.role = "chooser"
			return p, nil
		}
	}
	if p.role != "" {
		if binding != nil {
			return principal{}, &denial{403, "Sign-in changed. Reload Studio."}
		}
		privileged := strings.HasPrefix(path, "/v1/operator/") || strings.HasPrefix(path, "/v1/trace-credentials") || strings.HasPrefix(path, "/v1/inference/credentials")
		if write && (p.role == "viewer" || p.role != "admin" && privileged) {
			return principal{}, roleDenied
		}
		return p, nil
	}
	if ws.space == "home" && !configured {
		key := "member:" + digest(map[string]string{"tenant": ws.tenant, "team": c.team, "audience": c.audience, "origin": c.origin, "email": p.email})
		var grant credential
		err := db.Read(ctx, ws.schema, func(q database.Queries) error {
			var id string
			err := q.QueryRow(ctx, `SELECT min(id) FROM inference_credentials WHERE token_hash=$1 AND revoked_at IS NULL AND expires_at>$2 HAVING count(*)=1`, key, timestamp(time.Now())).Scan(&id)
			if err != nil {
				return err
			}
			grant, err = lookup(ctx, q, ws, true, id, key)
			return err
		})
		if err != nil && !errors.Is(err, pgx.ErrNoRows) && !errors.Is(err, invalid) {
			return principal{}, unavailable
		}
		if err == nil && grant.policy["member_email"] == p.email {
			expiry, _ := time.Parse(time.RFC3339Nano, grant.expires)
			p.expires = min(p.expires, expiry.Unix())
			if path == "/v1/session" && r.Method == "GET" {
				p.role = "member"
				return p, nil
			}
			if !inferenceAllowed(r.Method, path) {
				return principal{}, inferenceDenied
			}
			if r.Method == "POST" && r.Header.Get("X-Faraday-Member") != grant.id {
				return principal{}, &denial{403, "Model access changed. Reload Studio."}
			}
			return principal{method: "inference_credential", credentialID: grant.id, binding: key, expires: p.expires}, nil
		}
	}
	if chooser {
		p.role = "chooser"
		return p, nil
	}
	return principal{}, &denial{403, "This company identity is not allowed to use this workspace."}
}
