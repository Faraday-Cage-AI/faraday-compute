package main

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"fmt"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/golang-jwt/jwt/v5"
	"github.com/jackc/pgx/v5"
)

func TestStudioAdministration(t *testing.T) {
	raw := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if raw == "" {
		t.Skip("requires disposable Postgres")
	}
	ctx := t.Context()
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	admin, err := pgx.Connect(ctx, raw)
	must(err)
	defer admin.Close(context.Background())
	name := "far67_" + randomID(8)
	_, err = admin.Exec(ctx, "CREATE DATABASE "+name)
	must(err)
	defer func() {
		_, err := admin.Exec(context.Background(), "DROP DATABASE "+name+" WITH (FORCE)")
		if err != nil {
			t.Error(err)
		}
	}()
	u, err := url.Parse(raw)
	must(err)
	u.Path = "/" + name
	query := u.Query()
	query.Del("dbname")
	u.RawQuery = query.Encode()
	cmd := exec.CommandContext(ctx, "python3", "../../internal/database/fixture.py", "upgrade")
	cmd.Env = append(os.Environ(), "FIXTURE_DATABASE_URL="+u.String())
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("migrate: %v %s", err, out)
	}
	db, err := database.Open(ctx, u.String(), 3)
	must(err)
	defer db.Close()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	must(err)
	const owner = "admin@example.org"
	const guest = "guest@example.org"
	c := &company{team: "test", audience: strings.Repeat("a", 64), origin: "https://studio.example.org", issuer: "https://test.cloudflareaccess.com", emails: []string{owner}, keys: map[string]*rsa.PublicKey{"test": &key.PublicKey}, refreshed: time.Now()}
	c.realm = hash(strings.Join([]string{c.team, c.audience, c.origin}, "\x00"))
	a := &api{db: db, rootSchema: "home", tenant: "demo", token: randomID(32), company: c}
	must(a.bootstrap(ctx))
	must(a.bootstrap(ctx))
	session := func(email string) string {
		now := time.Now().Unix()
		token := jwt.NewWithClaims(jwt.SigningMethodRS256, jwt.MapClaims{"email": email, "type": "app", "sub": email, "iat": now - 1, "nbf": now - 1, "exp": now + 600, "iss": c.issuer, "aud": c.audience})
		token.Header["kid"] = "test"
		s, err := token.SignedString(key)
		must(err)
		return s
	}
	root, user := session(owner), session(guest)
	call := func(who, method, path, body string, status int) object {
		t.Helper()
		r := httptest.NewRequest(method, path, strings.NewReader(body))
		if who == root || who == user {
			r.Header.Set("Cf-Access-Jwt-Assertion", who)
			r.Header.Set("Origin", c.origin)
			r.Header.Set("X-Faraday-CSRF", "1")
		} else {
			r.Header.Set("Authorization", "Bearer "+who)
		}
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		if w.Code != status {
			t.Fatalf("%s %s got %d want %d: %s", method, path, w.Code, status, w.Body.String())
		}
		var v any
		must(json.Unmarshal(w.Body.Bytes(), &v))
		if list, ok := v.([]any); ok {
			return object{"items": list}
		}
		return obj(v)
	}
	const base = "/v1/workspaces"
	space := str(call(root, "POST", base, `{"name":"  Straße  Lab  "}`, 201)["id"])
	call(root, "POST", base, `{"name":"STRASSE LAB"}`, 409)
	path := base + "/" + space
	invite := `{"email":"Guest@example.org","role":"admin"}`
	id := str(call(root, "POST", path+"/invitations", invite, 201)["id"])
	call(root, "POST", path+"/invitations", invite, 409)
	accept := path + "/invitations/" + id + "/accept"
	call(root, "POST", accept, "", 403)
	pending := call(user, "GET", base, "", 200)
	spaces := pending["workspaces"].([]any)
	if len(spaces) != 1 || obj(spaces[0])["invitation"] != id || pending["can_create"] != false {
		t.Fatal("unexpected invitation listing")
	}
	call(root, "PATCH", path+"/members/"+id, `{"role":"viewer"}`, 409)
	call(user, "POST", accept, "", 200)
	call(user, "POST", accept, "", 403)
	memberPath := path + "/members/" + id
	call(user, "DELETE", memberPath, "", 409)
	call(user, "GET", path+"/members", "", 200)
	trace := "/w/" + space + "/v1/trace-credentials"
	traceBody := `{"request_id":"00112233-4455-6677-8899-aabbccddeeff","name":"capture","capture":{"project":"demo","workflow":"demo","source_ref":"fixture","evidence_kind":"synthetic"}}`
	call(user, "POST", trace, strings.Replace(traceBody, "fixture", "Bearer sensitive", 1), 422)
	// Switching the tenant on the same schema must not expose or mutate the original records.
	{
		const home = "/v1/trace-credentials"
		record := call(root, "POST", home, traceBody, 201)
		detail := home + "/" + str(record["id"])
		secret := str(record["token"])
		original := a.tenant
		a.tenant = "different"
		call(root, "GET", home, "", 409)
		call(root, "GET", detail, "", 409)
		call(root, "POST", home, strings.Replace(traceBody, "00112233", "12345678", 1), 409)
		call(root, "POST", detail+"/revoke", "", 409)
		call(secret, "GET", home+"/self", "", 401)
		a.tenant = original
		call(secret, "GET", home+"/self", "", 200)
		if got := call(root, "GET", detail, "", 200); got["tenant"] != original || len(got["events"].([]any)) != 1 {
			t.Fatal("tenant change modified original credential")
		}
	}
	issued := call(user, "POST", trace, traceBody, 201)
	token := str(issued["token"])
	call(token, "GET", trace+"/self", "", 200)
	call(token, "GET", "/v1/trace-credentials/self", "", 401)
	call(user, "POST", trace, traceBody, 409)
	call(root, "PATCH", memberPath, `{"role":"viewer"}`, 200)
	call(user, "GET", path+"/members", "", 403)
	revoke := trace + "/" + str(issued["id"]) + "/revoke"
	call(user, "POST", revoke, "", 403)
	call(root, "POST", revoke, "", 200)
	call(root, "POST", revoke, "", 200)
	call(token, "GET", trace+"/self", "", 401)
	detail := call(root, "GET", trace+"/"+str(issued["id"]), "", 200)
	if len(detail["events"].([]any)) != 2 || detail["token"] != nil || detail["token_hash"] != nil {
		t.Fatal("credential history or secret disclosure")
	}
	call(root, "DELETE", memberPath, "", 200)
	call(root, "DELETE", memberPath, "", 404)
	call(user, "GET", trace, "", 403)
	next := call(root, "POST", path+"/invitations", invite, 201)
	if next["id"] == id {
		t.Fatal("reused membership")
	}
	call(user, "POST", accept, "", 403)
	endpoint := object{"name": "model", "model": "example", "model_revision": "1", "base_url": "https://example.org", "data_policy_ref": "policy"}
	budget := object{"name": "funds", "project": "demo", "max_usd": "10", "reserve_per_request_usd": "0.25", "max_concurrency": 4}
	must(db.Write(ctx, "home", func(q database.Queries) error {
		for table, config := range map[string]object{"inference_endpoints": endpoint, "inference_budgets": budget} {
			raw, err := json.Marshal(object{"config": config, "digest": digest(config)})
			if err != nil {
				return err
			}
			if _, err = q.Exec(ctx, "INSERT INTO "+table+" VALUES($1,1,$2)", config["name"], string(raw)); err != nil {
				return err
			}
		}
		_, err := q.Exec(ctx, "INSERT INTO inference_budget_bindings VALUES('model','funds')")
		return err
	}))
	const models = "/v1/inference/credentials"
	body := fmt.Sprintf(`{"request_id":"00112233-4455-6677-8899-aabbccddeeff","name":"app","project":"demo","models":[{"endpoint":"model","digest":"%s","budget_digest":"%s"}],"max_usd":"0.50","approval_ref":"review"}`, digest(endpoint), digest(budget))
	call(root, "POST", models, strings.Replace(body, digest(budget), strings.Repeat("0", 64), 1), 403)
	call(root, "POST", models, strings.Replace(body, "0.50", "0.01", 1), 422)
	app := call(root, "POST", models, body, 201)
	call(root, "POST", models, body, 409)
	call(str(app["token"]), "GET", models+"/self", "", 200)
	call(root, "POST", models+"/"+str(app["id"])+"/revoke", "", 200)
	call(str(app["token"]), "GET", models+"/self", "", 401)
	grantBody := strings.Replace(body, "00112233", "10112233", 1)
	grantBody = strings.Replace(grantBody, "{", `{"member_email":"guest@example.org",`, 1)
	grant := call(root, "POST", models+"/members", grantBody, 201)
	if grant["token"] != nil {
		t.Fatal("member grant returned a secret")
	}
	call(root, "POST", models+"/members", grantBody, 409)
	call(user, "GET", models+"/self", "", 200)
	call(root, "POST", models+"/"+str(grant["id"])+"/revoke", "", 200)
	call(user, "GET", models+"/self", "", 403)
}
