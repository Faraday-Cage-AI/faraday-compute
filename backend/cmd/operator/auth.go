package main

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

type api struct {
	db                        *database.DB
	token, tenant, rootSchema string
	company                   *company
	mode                      string
	traceClock                func() time.Time
	retentionMu               sync.Mutex
	retentions                map[string]*retention
	dataDir                   string
	stores                    sync.Map // artifact stores by directory
	// managed is the training controller. Nil means managed compute is not
	// configured, and every route that would start work refuses.
	managed *managedService
}

type workspace struct{ space, schema, tenant string }

type principal struct {
	method, email, role, memberID, credentialID, binding string
	expires                                              int64
	trace                                                *credential
}

type denial struct {
	status int
	detail string
}

func newAPI(db *database.DB) (*api, error) {
	token, file := os.Getenv("FARADAY_API_TOKEN"), os.Getenv("FARADAY_API_TOKEN_FILE")
	if file != "" {
		if token != "" {
			return nil, errors.New("set only one operator token source")
		}
		f, err := os.Open(file)
		if err != nil {
			return nil, err
		}
		defer f.Close()
		b, err := io.ReadAll(io.LimitReader(f, 4096*utf8.UTFMax+1))
		if err != nil {
			return nil, err
		}
		if !utf8.Valid(b) || utf8.RuneCount(b) > 4096 {
			return nil, errors.New("invalid operator token file")
		}
		token = strings.TrimSpace(string(b))
	}
	if (db != nil || token != "" || file != "") && utf8.RuneCountInString(token) < 32 {
		return nil, errors.New("operator token requires at least 32 characters")
	}
	schema := strings.TrimSpace(os.Getenv("FARADAY_DATABASE_SCHEMA"))
	if schema == "" {
		schema = "home"
	}
	if !regexp.MustCompile(`^(home|(ws|tmp)_[0-9a-f]{16})$`).MatchString(schema) {
		return nil, errors.New("invalid workspace database schema")
	}
	tenant := os.Getenv("FARADAY_TENANT")
	if tenant == "" {
		tenant = "demo"
	}
	c, err := loadCompany()
	if err != nil {
		return nil, err
	}
	mode := "plan-only"
	if strings.EqualFold(os.Getenv("FARADAY_APPLY_ENABLED"), "true") {
		mode = "apply-enabled"
	}
	dataDir := os.Getenv("FARADAY_DATA_DIR")
	if dataDir == "" {
		dataDir = ".faraday"
	}
	return &api{db: db, rootSchema: schema, token: token, tenant: tenant, company: c, mode: mode, dataDir: dataDir}, nil
}

func hash(s string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(s))) }

func equal(a, b string) bool { return subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1 }

func respond(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	body, err := json.Marshal(value)
	if err != nil {
		http.Error(w, "Internal Server Error", 500)
		return
	}
	w.Header().Set("Content-Length", strconv.Itoa(len(body)))
	w.WriteHeader(status)
	w.Write(body)
}

func reject(w http.ResponseWriter, status int, detail string) {
	respond(w, status, map[string]string{"detail": detail})
}

var child = regexp.MustCompile(`^/w/(ws-[0-9a-f]{16})(/v1/.*)$`)
var requestPath = regexp.MustCompile(`^/v1/inference/requests/[0-9a-fA-F-]{36}$`)

func inferenceAllowed(method, path string) bool {
	return method == "POST" && path == "/v1/chat/completions" || method == "GET" && (path == "/v1/models" || path == "/v1/inference/credentials/self" || requestPath.MatchString(path))
}

var inferenceDenied = &denial{403, "This credential only calls approved models or reads its own access and requests"}
var required = &denial{401, "Bearer token required"}
var unavailable = &denial{503, "Workspace is unavailable"}

func (a *api) authenticate(r *http.Request, ws workspace) (principal, *denial) {
	values := r.Header.Values("Authorization")
	if len(values) == 0 && a.company != nil {
		return a.company.authenticate(r, a.db, ws)
	}
	if len(values) != 1 {
		return principal{}, required
	}
	scheme, token, _ := strings.Cut(values[0], " ")
	if !strings.EqualFold(scheme, "Bearer") || token == "" {
		return principal{}, required
	}
	if a.token != "" && equal(hash(token), hash(a.token)) {
		return principal{method: "operator_token", role: "admin"}, nil
	}
	return a.scoped(r, ws, token)
}

func (a *api) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	ws := workspace{"home", a.rootSchema, a.tenant}
	if strings.HasPrefix(r.URL.Path, "/w/") {
		w.Header().Set("Cache-Control", "no-store")
		m := child.FindStringSubmatch(r.URL.Path)
		var found bool
		if m != nil && a.db != nil {
			err := a.db.Read(r.Context(), "control", func(q database.Queries) error {
				return q.QueryRow(r.Context(), "SELECT EXISTS(SELECT 1 FROM workspaces WHERE id=$1)", m[1]).Scan(&found)
			})
			if err != nil {
				reject(w, 503, unavailable.detail)
				return
			}
		}
		if !found {
			reject(w, 404, "Workspace not found")
			return
		}
		ws = workspace{m[1], strings.Replace(m[1], "-", "_", 1), m[1]}
		r.URL.Path = m[2]
		r.URL.RawPath = ""
	}
	path := r.URL.Path
	probe := (r.Method == "GET" || r.Method == "HEAD") && (path == "/livez" || path == "/healthz")
	if !strings.HasPrefix(path, "/v1/") && !probe {
		http.NotFound(w, r)
		return
	}
	if strings.HasPrefix(path, "/v1/") {
		w.Header().Set("Cache-Control", "no-store")
	}
	p, d := a.authenticate(r, ws)
	if d != nil {
		if d == required || d.status == 401 && len(r.Header.Values("Authorization")) > 0 {
			w.Header().Set("WWW-Authenticate", "Bearer")
		}
		if d == roleDenied {
			w.Header().Set("X-Faraday-Permission", "role")
		} else if a.company != nil {
			w.Header().Set("X-Faraday-Authentication", "company")
		}
		reject(w, d.status, d.detail)
		return
	}
	if (path == "/v1/traces" || strings.HasPrefix(path, "/v1/traces/")) && a.traces(w, r, ws, p) {
		return
	}
	if path == "/v1/data/workspace" || path == "/v1/environments" {
		a.inventory(w, r, ws, p)
		return
	}
	if strings.HasPrefix(path, "/v1/data/") && a.data(w, r, ws, p) {
		return
	}
	if (path == "/v1/trained-models" || strings.HasPrefix(path, "/v1/trained-models/")) && a.trainedModels(w, r, ws, p) {
		return
	}
	if (strings.HasPrefix(path, "/v1/managed-runs/") || strings.HasPrefix(path, "/v1/checkpoint-grants/")) && a.checkpointShares(w, r, ws, p) {
		return
	}
	if strings.HasPrefix(path, "/v1/managed-runs/") && a.managedReads(w, r, ws, p) {
		return
	}
	if (path == "/v1/managed-runs" || strings.HasPrefix(path, "/v1/managed-runs/")) && a.managedLifecycle(w, r, ws, p) {
		return
	}
	if (strings.HasPrefix(path, "/v1/inference/budgets") || strings.HasPrefix(path, "/v1/inference/requests/") || strings.HasPrefix(path, "/v1/workspace-budget")) && a.budgets(w, r, ws, p) {
		return
	}
	if path == "/v1/inference/aliases" || strings.HasPrefix(path, "/v1/inference/aliases/") {
		a.aliasAPI(w, r, ws, p)
		return
	}
	if (path == "/v1/chat/completions" || path == "/v1/inference/endpoints" || strings.HasPrefix(path, "/v1/inference/endpoints/") || path == "/v1/inference/requests" || strings.HasPrefix(path, "/v1/inference/requests/")) && a.inference(w, r, ws, p) {
		return
	}
	switch {
	case path == "/v1/managed-runs/catalog":
		unconfiguredCatalog(w, r)
		return
	case strings.HasPrefix(path, "/v1/learning/") || strings.HasPrefix(path, "/v1/decisions/"):
		a.learningRoutes(w, r, ws)
	case r.Method == "POST" && path == "/v1/traces":
		a.captureTrace(w, r, ws, p)
	case r.Method == "POST" && path == "/v1/trace-outcomes":
		a.recordOutcome(w, r, ws, p)
	case path == "/healthz":
		respond(w, 200, map[string]string{"status": "ok", "mode": a.mode})
	case path == "/livez":
		respond(w, 200, map[string]string{"status": "ok"})
	case path == "/v1/session" && r.Method == "GET":
		role := "operator"
		if p.role == "member" || p.role == "chooser" {
			role = p.role
		}
		var email, expires any
		if p.email != "" {
			email = p.email
			expires = p.expires
		}
		respond(w, 200, map[string]any{"role": role, "method": p.method, "email": email, "expires_at": expires, "tenant": ws.tenant})
	case ws.space != "home" && path == "/v1/inference/credentials/members":
		reject(w, 403, "Chat-only sign-in is available in the home workspace")
	case ws.space == "home" && (path == "/v1/workspaces" || strings.HasPrefix(path, "/v1/workspaces/")):
		a.workspaceRoutes(w, r, p)
	case r.Method == "POST" && revokeRoute.MatchString(path):
		a.revoke(w, r, ws, p)
	case r.Method == "GET" && path == "/v1/trace-credentials/self":
		a.traceStatus(w, p)
	case r.Method == "GET" && path == "/v1/inference/credentials/self":
		a.inferenceStatus(w, r, ws, p)
	case credentialPath.MatchString(path):
		a.manageCredentials(w, r, ws, p)
	default:
		reject(w, 404, "Not Found")
	}
}
