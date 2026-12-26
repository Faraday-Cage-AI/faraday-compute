package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/evaluation"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
	"github.com/jackc/pgx/v5"
)

// A checkpoint published by the Go controller lives in run_orders and
// run_checkpoints, with its scores in checkpoint_evaluations and its release in
// checkpoint_promotions. It has no row in the Python run journal
// (managed_runs). This file reads it natively, so a finished Go run is a trained
// model that Studio can list, that source consent can be checked on, and that
// can be shared, without copying it into a record format the Go controller
// does not own.

// savedCheckpoint is one published checkpoint as readers need it.
type savedCheckpoint struct {
	id, name, model, method, project, profile, profileDigest string
	// source is the reference the run trained on: {kind, id}.
	source object
	// datasetSHA and baseSHA are the digests the run was bound to.
	datasetSHA, baseSHA string
	phase               runs.Phase
	revision            int64
	createdAt           time.Time
	registeredAt        time.Time
	cleanupComplete     bool
	kind                string
	artifactSHA         string
	adapterSHA          string
	archive             object
	status              evaluation.Status
}

// loadSavedCheckpoint reads one run's checkpoint. A run that has not published
// one, or that belongs to another workspace, is not found.
func loadSavedCheckpoint(ctx context.Context, q database.Queries, tenant, id string) (savedCheckpoint, error) {
	var c savedCheckpoint
	var plan, result []byte
	var phase string
	err := q.QueryRow(ctx, `
		SELECT o.id, o.plan, o.phase, o.revision, o.result, o.created_at,
		       c.artifact_sha256, c.adapter_sha256, c.kind, c.registered_at
		FROM run_orders o JOIN run_checkpoints c ON c.run_id = o.id
		WHERE o.id = $1`, id).
		Scan(&c.id, &plan, &phase, &c.revision, &result, &c.createdAt, &c.artifactSHA, &c.adapterSHA, &c.kind, &c.registeredAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return c, notFound
	}
	if err != nil {
		return c, err
	}
	c.phase = runs.Phase(phase)
	var p struct {
		Profile string          `json:"profile"`
		Binding json.RawMessage `json:"binding"`
	}
	if json.Unmarshal(plan, &p) != nil {
		return c, conflict(runIntegrity)
	}
	binding, ok := strictJSON(string(p.Binding))
	b, isObject := binding.(object)
	if !ok || !isObject || b["tenant"] != tenant {
		// A run of another workspace is never revealed.
		return c, notFound
	}
	c.profile, c.profileDigest = p.Profile, str(b["profile_sha256"])
	c.name, c.model, c.method = str(b["name"]), str(b["model"]), str(b["method"])
	c.source, c.datasetSHA, c.baseSHA = obj(b["source"]), str(b["dataset_sha256"]), str(b["base_model_sha256"])
	if c.source == nil || c.profileDigest == "" || c.name == "" {
		return c, conflict(runIntegrity)
	}
	if parsed, ok := strictJSON(string(result)); ok {
		r := obj(parsed)
		c.cleanupComplete = r["cleanup_complete"] == true
		c.archive = obj(obj(r["artifact"])["archive"])
	}
	if c.status, err = evaluation.StatusOf(ctx, q, id); err != nil {
		return c, err
	}
	return c, nil
}

// releasable says the checkpoint may be served, shared or given a model name:
// its run finished and cleaned up, it is a language model, and its newest
// evaluation passed and is the one it was promoted on. A later failure, or any
// newer evaluation that has not been promoted, withdraws the release.
func (c savedCheckpoint) releasable() bool {
	return c.phase == runs.ArtifactReady && c.cleanupComplete && c.kind == "causal-lm" && c.status.Releasable()
}

// consent re-reads the data approval the run trained under, as
// ManagedRuns.artifact_access does for a journal run: the reviewed data version
// must still be the one the run was bound to, usable, and approved for this
// workspace's project. It returns the run's saved profile and the source.
func (a *api) checkpointConsent(ctx context.Context, q database.Queries, ws workspace, c savedCheckpoint) (profile, source object, err error) {
	if profile, err = loadProfile(ctx, q, ws.tenant, object{"profile": c.profile, "profile_digest": c.profileDigest}); err != nil {
		return nil, nil, err
	}
	reference := object{"request": object{"source": c.source, "recipe": object{"method": c.method}}}
	if source, err = approvedSource(ctx, q, ws, a.sources(ws), reference, false); err != nil {
		return nil, nil, err
	}
	if source["sha256"] != c.datasetSHA {
		return nil, nil, conflict(sourceChanged)
	}
	for _, policy := range source["policies"].([]any) {
		if policy.(object)["project"] != profile["project"] {
			return nil, nil, conflict(sourceChanged)
		}
	}
	return profile, source, nil
}

const sourceChanged = "Source permissions or the approved data version changed"

// evaluationSummary is the part of a score the inventory shows.
func evaluationSummary(c savedCheckpoint) any {
	latest := c.status.Latest
	if latest == nil {
		return nil
	}
	r := latest.Report
	return object{
		"score": r.Score, "total": jsonInt(int64(r.Total)), "passed": jsonInt(int64(r.Passed)),
		"errors": jsonInt(int64(r.Errors)), "min_score": r.MinScore, "gate_passed": r.Passing(),
		"metric": r.Metric, "test_sha256": r.DatasetSHA256,
	}
}

// describe is ModelInventory.describe for a checkpoint the Go controller
// published. Nothing here starts or probes a provider, and the model files are
// verified when they are opened, not on every read.
func (a *api) describeCheckpoint(ctx context.Context, q database.Queries, ws workspace, c savedCheckpoint) object {
	access := object{"allowed": false, "state": "blocked", "detail": "Source approval or saved storage configuration changed."}
	var project, evidence any
	if profile, source, err := a.checkpointConsent(ctx, q, ws, c); err == nil {
		access = object{"allowed": true, "state": "approved", "detail": "Source approval checked. Model files are verified when opened."}
		project, evidence = profile["project"], source["evidence_kind"]
	} else if !errors.Is(err, pgx.ErrNoRows) && !isConflict(err) {
		access = object{"allowed": false, "state": "unavailable", "detail": "Source approval could not be checked."}
	}
	item := object{
		"id": c.id, "name": c.name, "created_at": timestamp(c.createdAt), "updated_at": timestamp(c.registeredAt),
		"revision": jsonInt(c.revision), "phase": string(c.phase), "base_model": c.model, "base_sha256": c.baseSHA,
		"method": c.method, "kind": c.kind, "artifact_sha256": c.artifactSHA, "adapter_sha256": c.adapterSHA,
		"source": object{"id": c.source["id"], "kind": c.source["kind"]}, "access": access,
		"evaluation": evaluationSummary(c), "released": c.releasable(),
		"serving":       object{"model": nil, "available": false, "state": "not_serving", "expires_at": nil},
		"manifest_path": "/v1/managed-runs/" + c.id + "/artifact", "files_verified_now": false,
	}
	if access["allowed"] == true {
		item["metadata"] = object{"project": project, "owner": "unknown", "lora_rank": nil, "evidence_kind": evidence, "starting_point": "base"}
		if size, ok := c.archive["bytes"]; ok {
			item["storage"] = object{"project": project, "archive_bytes": size}
		}
	}
	return item
}

func isConflict(err error) bool {
	var e apiError
	return errors.As(err, &e) && e.code == 409
}

// inventoryFilters are the exact constraints the model inventory takes.
type inventoryFilters struct {
	datasetID, baseModel, kind, method, evaluation, project, owner, evidence, starting string
	loraRank                                                                           int64
	query                                                                              string
}

var inventoryParameters = []string{"dataset_id", "base_model", "kind", "method", "evaluation", "project", "owner", "lora_rank", "evidence_kind", "starting_point", "before", "limit", "query"}

// inventoryPage reads and checks the query of a model listing the way the
// FastAPI model does: one error names the first field that failed.
func inventoryPage(w http.ResponseWriter, r *http.Request) (limit int, before int64, f inventoryFilters, ok bool) {
	q := r.URL.Query()
	for name := range q {
		if !slices.Contains(inventoryParameters, name) {
			validation(w, name, "extra_forbidden", "Remove the unsupported field.")
			return
		}
	}
	limit = 50
	if raw := q.Get("limit"); q.Has("limit") {
		n, err := strconv.Atoi(strings.TrimSpace(raw))
		switch {
		case err != nil:
			validation(w, "limit", "int_parsing", "Enter a whole number.")
			return
		case n < 1:
			validation(w, "limit", "greater_than_equal", "Increase this value to the allowed range.")
			return
		case n > 100:
			validation(w, "limit", "less_than_equal", "Reduce this value to the allowed range.")
			return
		}
		limit = n
	}
	if before, ok = beforeCursor(w, r.URL.RawQuery); !ok {
		return
	}
	if before == maxCursor {
		before = 0
	}
	choose := func(name string, allowed ...string) string {
		v := q.Get(name)
		if v != "" && len(allowed) > 0 && !slices.Contains(allowed, v) {
			validation(w, name, "literal_error", "Choose one of the supported options.")
			ok = false
		}
		return v
	}
	f.datasetID, f.baseModel, f.method, f.project = q.Get("dataset_id"), q.Get("base_model"), q.Get("method"), q.Get("project")
	f.kind = choose("kind", "causal-lm", "reward-model")
	f.evaluation = choose("evaluation", "passed", "failed", "unscored")
	f.owner = choose("owner", "mine", "operator", "unknown")
	f.evidence = choose("evidence_kind", "synthetic", "customer")
	f.starting = choose("starting_point", "base", "checkpoint")
	if !ok {
		return
	}
	if raw := q.Get("lora_rank"); q.Has("lora_rank") {
		n, err := strconv.ParseInt(strings.TrimSpace(raw), 10, 64)
		if err != nil || n < 1 || n > 128 {
			validation(w, "lora_rank", "int_parsing", "Enter a whole number.")
			ok = false
			return
		}
		f.loraRank = n
	}
	if f.query = strings.TrimSpace(q.Get("query")); len([]rune(f.query)) > 120 {
		validation(w, "query", "string_too_long", "Shorten this value.")
		ok = false
	}
	return
}

// matches applies the filters that need the described item: the ones Python
// keeps in the checkpoint's metadata. A run that is blocked has none, so it
// never matches a scoped filter.
func (f inventoryFilters) matches(item object) bool {
	if f.owner == "" && f.project == "" && f.loraRank == 0 && f.evidence == "" && f.starting == "" {
		return true
	}
	meta := obj(item["metadata"])
	if meta == nil {
		return false
	}
	return (f.owner == "" || f.owner == "unknown") && (f.project == "" || meta["project"] == f.project) &&
		f.loraRank == 0 && (f.evidence == "" || meta["evidence_kind"] == f.evidence) &&
		(f.starting == "" || meta["starting_point"] == f.starting)
}

// trainedModels serves the model inventory for checkpoints the Go controller
// published. It reports whether it took the path.
func (a *api) trainedModels(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path := strings.TrimPrefix(r.URL.Path, "/v1/trained-models")
	if path != "" && !strings.HasPrefix(path, "/") {
		return false
	}
	parts := strings.Split(strings.TrimPrefix(path, "/"), "/")
	if path == "" {
		parts = nil
	}
	if len(parts) > 1 {
		if !(len(parts) == 2 && parts[1] == "comparisons" || len(parts) == 3 && parts[1] == "compare" || len(parts) == 4 && parts[1] == "compare" && parts[3] == "matched") {
			return false
		}
		if !managedAllowed(p) {
			reject(w, 403, forbidden.message)
			return true
		}
		return a.comparisonRoutes(w, r, ws, parts[0], parts[1:])
	}
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return true
	}
	if !managedAllowed(p) {
		reject(w, 403, forbidden.message)
		return true
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return true
	}
	ctx := r.Context()
	if path != "" {
		id := strings.ReplaceAll(traceUUID(path[1:]), "-", "")
		if id == "" {
			validation(w, "identifier", "invalid", "Check this value and its related fields.")
			return true
		}
		var out object
		err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
			c, err := loadSavedCheckpoint(ctx, q, ws.tenant, id)
			if err != nil {
				return err
			}
			out = a.describeCheckpoint(ctx, q, ws, c)
			out["checked_at"] = timestamp(time.Now())
			return nil
		})
		if err != nil {
			managedError(w, err)
			return true
		}
		respond(w, 200, out)
		return true
	}
	limit, before, f, ok := inventoryPage(w, r)
	if !ok {
		return true
	}
	if f.owner == "mine" {
		reject(w, 409, "Sign in to Studio to find your own checkpoints.")
		return true
	}
	var out object
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		items, issues := []any{}, []any{}
		var next any
		var last, lastIncluded int64
		for {
			// Filter before pagination, so newer unrelated models cannot hide older matches.
			rows, err := q.Query(ctx, `
				SELECT c.run_id, (extract(epoch from c.registered_at) * 1000000)::bigint
				FROM run_checkpoints c JOIN run_orders o ON o.id = c.run_id
				WHERE ($1::bigint = 0 OR c.registered_at < to_timestamp($1::bigint / 1000000.0))
				  AND ($3 = '' OR o.plan->'binding'->>'model' = $3)
				  AND ($4 = '' OR c.kind = $4)
				  AND ($5 = '' OR o.plan->'binding'->>'method' = $5)
				  AND ($6 = '' OR (o.plan->'binding'->'source'->>'kind' = 'datasets' AND o.plan->'binding'->'source'->>'id' = $6))
				  AND ($7 = '' OR strpos(lower(o.id || ' ' || coalesce(o.plan->'binding'->>'name','') || ' ' || coalesce(o.plan->'binding'->>'model','') || ' ' ||
				       coalesce(o.plan->'binding'->'source'->>'id','') || ' ' || c.artifact_sha256), lower($7)) > 0)
				  AND ($8 = '' OR o.project = $8)
				  AND ($9 = '' OR $9 = (SELECT CASE WHEN e.gate_passed THEN 'passed' ELSE 'failed' END FROM checkpoint_evaluations e
				                         WHERE e.run_id = c.run_id ORDER BY e.seq DESC LIMIT 1)
				       OR ($9 = 'unscored' AND NOT EXISTS (SELECT 1 FROM checkpoint_evaluations e WHERE e.run_id = c.run_id)))
				ORDER BY c.registered_at DESC, c.run_id DESC LIMIT $2`,
				cursorOf(before, last), limit+1, f.baseModel, f.kind, f.method, f.datasetID, f.query, f.project, f.evaluation)
			if err != nil {
				return err
			}
			type entry struct {
				id     string
				cursor int64
			}
			var found []entry
			for rows.Next() {
				var e entry
				if err := rows.Scan(&e.id, &e.cursor); err != nil {
					rows.Close()
					return err
				}
				found = append(found, e)
			}
			rows.Close()
			if err := rows.Err(); err != nil {
				return err
			}
			for _, e := range found {
				last = e.cursor
				c, err := loadSavedCheckpoint(ctx, q, ws.tenant, e.id)
				var item object
				switch {
				case errors.Is(err, notFound):
					continue
				case err != nil:
					if f.scoped() {
						continue
					}
				default:
					item = a.describeCheckpoint(ctx, q, ws, c)
					if !f.matches(item) {
						continue
					}
				}
				if len(items)+len(issues) == limit {
					next = lastIncluded
					return finish(&out, items, issues, next)
				}
				lastIncluded = e.cursor
				if item != nil {
					items = append(items, item)
				} else {
					issues = append(issues, object{"id": e.id, "detail": "Model record failed its integrity or availability check."})
				}
			}
			if len(found) <= limit {
				return finish(&out, items, issues, nil)
			}
		}
	})
	if err != nil {
		reject(w, 503, "Model inventory is unavailable. Retry when storage is ready.")
		return true
	}
	respond(w, 200, out)
	return true
}

func (f inventoryFilters) scoped() bool {
	return f.owner != "" || f.project != "" || f.loraRank != 0 || f.evidence != "" || f.starting != "" || f.datasetID != ""
}

// cursorOf is where the next page starts: the page cursor on the first read,
// then the last row seen while filling a page that had gaps.
func cursorOf(before, last int64) int64 {
	if last != 0 {
		return last
	}
	return before
}

func finish(out *object, items, issues []any, next any) error {
	*out = object{"items": items, "errors": issues, "next_cursor": next, "checked_at": timestamp(time.Now())}
	return nil
}
