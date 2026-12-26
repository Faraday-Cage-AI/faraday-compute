package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"regexp"
	"strings"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
	"github.com/jackc/pgx/v5"
)

// The managed-run lifecycle of the Go operator: the catalog, a connection
// check, a quote (prepare), admission (create) and following a run (detail,
// events, metrics, stop). Admission and execution are internal/runs; providers
// are internal/compute. These handlers decide who may ask and what must be
// true before a run is admitted, and report what the run store holds.
//
// Everything that decides whether work is dispatched is checked on the server:
// the caller's role, the workspace's saved compute profile and its pinned
// digest, the model the profile approves, source consent for the dataset, the
// profile's own spending and concurrency limits, and the workspace budget.

var managedRunRoute = regexp.MustCompile(`^/v1/managed-runs/([^/]+?)(?:/(events|metrics|stop))?$`)

const (
	profilePinHeader  = "X-Faraday-Profile-SHA256"
	approvalHeader    = "X-Faraday-Approval"
	notConfiguredText = "Managed compute is not configured"
	profileChanged    = "Compute settings changed. Refresh Studio and review the run again."
)

var slugName = regexp.MustCompile(`^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$`)

// managedAllowed says who may use the lifecycle routes at all. Credentials for
// tracing or model calls never reach training.
func managedAllowed(p principal) bool {
	return p.method == "operator_token" || p.method == "cloudflare_access"
}

// managedLaunch is the role that may spend compute or stop it.
func managedLaunch(p principal) bool { return budgetAdmin(p) }

// unconfiguredCatalog is what an installation without managed compute reports.
// Saved profiles describe historical runs; nothing here may advertise them as
// launchable.
func unconfiguredCatalog(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	if r.URL.Query().Has("include_workspace_policy") {
		reject(w, 503, "Workspace upload policy unavailable")
		return
	}
	respond(w, 200, object{"available": false, "reason": notConfiguredText, "models": []object{}})
}

// managedLifecycle serves the training lifecycle routes. It reports whether it
// handled the path. Routes it does not own stay with the rest of the operator.
func (a *api) managedLifecycle(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path := r.URL.Path
	var id, sub string
	switch path {
	case "/v1/managed-runs/catalog", "/v1/managed-runs/verify-connection", "/v1/managed-runs/prepare", "/v1/managed-runs":
	default:
		m := managedRunRoute.FindStringSubmatch(path)
		if m == nil || traceUUID(m[1]) == "" {
			return false
		}
		id, sub = strings.ReplaceAll(traceUUID(m[1]), "-", ""), m[2]
	}
	if a.managed == nil {
		// An unconfigured installation refuses safely: nothing is read or
		// started, and the catalog says why.
		if path == "/v1/managed-runs/catalog" {
			unconfiguredCatalog(w, r)
			return true
		}
		if r.Method == "POST" {
			reject(w, 409, notConfiguredText)
			return true
		}
		return false
	}
	if !managedAllowed(p) {
		reject(w, 403, forbidden.message)
		return true
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return true
	}
	switch {
	case path == "/v1/managed-runs/catalog":
		a.catalog(w, r, ws, p)
	case path == "/v1/managed-runs/verify-connection":
		a.verifyConnection(w, r, ws, p)
	case path == "/v1/managed-runs/prepare":
		a.prepareRun(w, r, ws, p)
	case path == "/v1/managed-runs":
		if r.Method != "POST" {
			methodNotAllowed(w, "POST")
			return true
		}
		a.createRun(w, r, ws, p)
	case sub == "stop":
		if r.Method != "POST" {
			methodNotAllowed(w, "POST")
			return true
		}
		a.stopRun(w, r, ws, p, id)
	default:
		if r.Method != "GET" {
			methodNotAllowed(w, "GET")
			return true
		}
		a.readRun(w, r, ws, id, sub)
	}
	return true
}

// managedFail maps what the lifecycle returns to the responses Python gives.
func managedFail(w http.ResponseWriter, err error) {
	var conflicted *budget.Conflict
	switch {
	case errors.As(err, &conflicted):
		reject(w, 409, conflicted.Message)
	case errors.Is(err, runs.ErrNotFound), errors.Is(err, pgx.ErrNoRows):
		reject(w, notFound.code, notFound.message)
	case errors.Is(err, runs.ErrKeyReused):
		reject(w, 409, "This run ID was already used for a different run. Review the run again.")
	case errors.Is(err, runs.ErrChanged):
		reject(w, 409, "The run changed. Read it again.")
	case errors.Is(err, errNoProfile):
		reject(w, 409, notConfiguredText)
	case errors.Is(err, errManyProfiles):
		reject(w, 409, "Choose one active compute profile for this workspace.")
	case errors.Is(err, compute.ErrBusy):
		reject(w, 409, "A connection check is already running. Try again shortly.")
	case errors.Is(err, compute.ErrNoTarget):
		reject(w, 409, "Connect the customer operator and refresh the workspace.")
	default:
		managedError(w, err)
	}
}

// profileFor loads the workspace's profile and checks the digest the caller
// reviewed, when there is one.
func (a *api) profileFor(ctx context.Context, ws workspace, pin string) (savedProfile, error) {
	var profile savedProfile
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) (err error) {
		profile, err = a.managed.activeProfile(ctx, q, ws)
		return err
	})
	if err != nil {
		return savedProfile{}, err
	}
	if pin != "" && pin != profile.digest {
		return savedProfile{}, conflict(profileChanged)
	}
	return profile, nil
}

// pinned reads the reviewed profile digest. A header that is present must be one digest.
func pinned(r *http.Request, required bool) (string, error) {
	values := r.Header.Values(profilePinHeader)
	if len(values) == 0 && !required {
		return "", nil
	}
	if len(values) != 1 || !hexDigest.MatchString(values[0]) {
		return "", conflict(profileChanged)
	}
	return values[0], nil
}

type profileUsage struct {
	active    int
	committed int64
}

// Count each active run once but every stage it holds or has been charged.
// Recheck the same totals under the admission lock, including Python runs
// that started or finished after the quote was issued.
func readProfileUsage(ctx context.Context, q database.Queries, tenant, profile string) (profileUsage, error) {
	var usage profileUsage
	err := q.QueryRow(ctx, `
		WITH history AS (
			SELECT id, phase FROM run_orders
			WHERE plan->>'profile'=$1 AND COALESCE(plan->'binding'->>'tenant', $2)=$2
			UNION ALL
			SELECT id, phase FROM managed_runs WHERE profile=$1 AND tenant=$2
		)
		SELECT count(DISTINCT r.id) FILTER (WHERE r.phase NOT IN
			('stopped','failed','artifact_ready','evaluation_failed')),
			COALESCE(SUM(h.held_micro + COALESCE(h.charge_micro, 0)), 0)::bigint
		FROM history r LEFT JOIN managed_compute_holds h ON h.run_id=r.id`,
		profile, tenant).Scan(&usage.active, &usage.committed)
	return usage, err
}

func (usage profileUsage) allowance(profile savedProfile, hold int64) error {
	limit, _ := budget.CeilMicro(profile.maxReserved)
	if hold > limit-usage.committed {
		return conflict("Compute budget has insufficient uncommitted funds. Available USD " + budget.Dollars(max(0, limit-usage.committed)) + ", requested USD " + budget.Dollars(hold))
	}
	return nil
}

// ---- Catalog ----

func (a *api) catalog(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	ctx := r.Context()
	var profile savedProfile
	var usage profileUsage
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) (err error) {
		if profile, err = a.managed.activeProfile(ctx, q, ws); err != nil {
			return err
		}
		usage, err = readProfileUsage(ctx, q, ws.tenant, profile.name)
		return err
	})
	if errors.Is(err, errNoProfile) {
		unconfiguredCatalog(w, r)
		return
	}
	if err != nil && !errors.Is(err, errManyProfiles) {
		managedFail(w, err)
		return
	}
	if err != nil {
		respond(w, 200, object{"available": false, "reason": "Choose one active compute profile for this workspace.", "models": []object{}})
		return
	}
	entries := a.managed.Registry.Catalog()
	out := object{"available": false, "models": []object{}, "profile": profile.name, "project": profile.project, "execution": profile.backend}
	var entry *compute.Entry
	for i := range entries.Targets {
		if entries.Targets[i].Target == profile.target {
			entry = &entries.Targets[i]
		}
	}
	reason := ""
	switch {
	case entry == nil || !entry.Available:
		reason = notConfiguredText
		if entry != nil && entry.Reason != "" {
			reason = entry.Reason
		}
	case a.managed.Resource == nil:
		reason = notConfiguredText
	case usage.active >= profile.maxActive:
		reason = "The compute profile is already running its maximum number of runs."
	default:
		out["available"] = true
	}
	if reason != "" {
		out["reason"] = reason
	}
	models, options := []object{}, map[string][]any{}
	for _, m := range profile.models {
		item := object{"name": m["name"], "sha256": m["sha256"], "kind": m["kind"], "methods": m["methods"], "license_ref": m["license_ref"]}
		models = append(models, item)
		methods, _ := m["methods"].([]any)
		for _, method := range methods {
			options[str(method)] = append(options[str(method)], m["name"])
		}
	}
	training := []object{}
	for _, method := range []string{"sft", "dpo", "reward", "grpo", "sft_env", "grpo_env"} {
		if names := options[method]; len(names) > 0 {
			training = append(training, object{"method": method, "training_file": trainingFiles[method], "models": names})
		}
	}
	out["models"], out["training_options"] = models, training
	out["compute"] = object{"profile_sha256": profile.digest, "target": string(profile.target)}
	out["targets"] = entries.Targets
	out["max_reserved_usd"], out["max_active_runs"], out["active_runs"] = profile.maxReserved, profile.maxActive, usage.active
	if r.URL.Query().Has("include_workspace_policy") {
		w.Header().Set("Cache-Control", "no-store")
		role := p.role
		if p.method == "operator_token" {
			role = "admin"
		}
		out["workspace_policy"] = object{"tenant": ws.tenant, "workspace_role": role, "synthetic_only": profile.target == compute.Local, "eval_suites": false}
	}
	respond(w, 200, out)
}

// ---- Connection check ----

type connectionBody struct {
	Model     *string `json:"model"`
	GPUQuotas bool    `json:"gpu_quotas"`
}

func (a *api) verifyConnection(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "POST" {
		methodNotAllowed(w, "POST")
		return
	}
	if !managedLaunch(p) {
		reject(w, 403, "Ask a workspace admin to check the compute connection.")
		return
	}
	pin, err := pinned(r, true)
	if err != nil {
		managedFail(w, err)
		return
	}
	var body connectionBody
	if r.ContentLength != 0 {
		if err := decodeBody(w, r, &body); err != nil {
			managedFail(w, err)
			return
		}
	}
	ctx := r.Context()
	profile, err := a.profileFor(ctx, ws, pin)
	if err != nil {
		managedFail(w, err)
		return
	}
	// The check reads the customer's account and storage. It allocates nothing,
	// reserves nothing and submits nothing.
	report, err := a.managed.Registry.Verify(ctx, profile.target)
	if err != nil {
		managedFail(w, err)
		return
	}
	// The profile may have changed while the provider was being read.
	if _, err := a.profileFor(ctx, ws, pin); err != nil {
		managedFail(w, err)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	respond(w, 200, report)
}

// ---- Quote and admission ----

type runRecipe struct {
	Method   string `json:"method"`
	MaxSteps *int   `json:"max_steps"`
}

type runSource struct {
	Kind string `json:"kind"`
	ID   string `json:"id"`
}

// runRequest is what a caller may choose: data, model, method and budget.
// Targets, images, credentials and paths are the host's configuration.
type runRequest struct {
	ID                     string    `json:"id"`
	Name                   string    `json:"name"`
	Source                 runSource `json:"source"`
	Model                  string    `json:"model"`
	Recipe                 runRecipe `json:"recipe"`
	MaxTrainingUSD         string    `json:"max_training_usd"`
	TrainingTimeoutSeconds *int      `json:"training_timeout_seconds"`
}

// readRunRequest decodes and checks a request body. generate lets a quote assign
// the run ID the reviewer will then submit.
func readRunRequest(w http.ResponseWriter, r *http.Request, generate bool) (runRequest, error) {
	var req runRequest
	if err := decodeBody(w, r, &req); err != nil {
		return req, err
	}
	if req.ID == "" && generate {
		req.ID = randomID(16)
	}
	id := strings.ReplaceAll(traceUUID(req.ID), "-", "")
	if id == "" && len(req.ID) == 32 && hexDigest.MatchString(req.ID+req.ID) {
		id = req.ID
	}
	if id == "" {
		return req, apiError{422, "Use the run ID from the reviewed quote"}
	}
	req.ID = id
	switch {
	case !slugName.MatchString(req.Name):
		return req, apiError{422, "Use a lowercase name of letters, digits and hyphens"}
	case req.Source.Kind != "datasets" && req.Source.Kind != "environments" || !hexDigest.MatchString(req.Source.ID):
		return req, apiError{422, "Choose reviewed data by its kind and identifier"}
	case !validText(req.Model, 128):
		return req, apiError{422, "Choose a model"}
	case req.Recipe.Method == "":
		return req, apiError{422, "Choose a training method"}
	case req.Recipe.MaxSteps == nil || *req.Recipe.MaxSteps < 1 || *req.Recipe.MaxSteps > 10000:
		return req, apiError{422, "Set between 1 and 10000 training steps"}
	case req.TrainingTimeoutSeconds != nil && (*req.TrainingTimeoutSeconds < 1 || *req.TrainingTimeoutSeconds > 86400):
		return req, apiError{422, "Set a training time limit between 1 second and 24 hours"}
	}
	if _, known := trainingFiles[req.Recipe.Method]; !known {
		return req, apiError{422, "Choose a supported training method"}
	}
	return req, nil
}

func (req runRequest) timeout() int {
	if req.TrainingTimeoutSeconds != nil {
		return *req.TrainingTimeoutSeconds
	}
	return 7200
}

// buildPlan turns a request into the sealed plan, checking everything that must
// be true before compute is spent: the model the profile approves for the
// method, the profile's reserve limit, source consent for the dataset and that
// the data belongs to the profile's project. verify re-hashes the data files;
// admission does that once outside the lock and the lock re-reads consent only.
func (a *api) buildPlan(ctx context.Context, q database.Queries, ws workspace, profile savedProfile, req runRequest, verify bool) (runs.Plan, object, error) {
	if profile.target == "" || a.managed.Resource == nil || a.managed.Registry.Providers[profile.target] == nil {
		return runs.Plan{}, nil, conflict(notConfiguredText)
	}
	var model object
	for _, m := range profile.models {
		if m["name"] == req.Model {
			model = m
		}
	}
	methods, _ := model["methods"].([]any)
	approved := false
	for _, method := range methods {
		approved = approved || method == req.Recipe.Method
	}
	if model == nil || !approved {
		return runs.Plan{}, nil, apiError{422, "Choose a model that the compute profile approves for this method"}
	}
	limit, _ := budget.CeilMicro(profile.maxReserved)
	if want, err := budget.CeilMicro(req.MaxTrainingUSD); err != nil || want < 1 {
		return runs.Plan{}, nil, apiError{422, "Set a positive training spending limit in dollars"}
	} else if want > limit {
		return runs.Plan{}, nil, conflict("The spending limit is above what the compute profile may reserve")
	} else if cost := profile.trainingCost(req.timeout()); cost > want {
		// Python's training_pricing refuses the same request: the hold must pay
		// for the whole time limit, or training could outlast its money.
		return runs.Plan{}, nil, apiError{422, "The training time limit costs up to USD " + budget.Dollars(cost) + ", more than the spending limit. Raise the limit or shorten the time limit"}
	}
	reference := object{"kind": req.Source.Kind, "id": req.Source.ID}
	source, err := approvedSource(ctx, q, ws, a.sources(ws), object{"request": object{"source": reference, "recipe": object{"method": req.Recipe.Method}}}, verify)
	if errors.Is(err, os.ErrNotExist) {
		return runs.Plan{}, nil, notFound
	}
	if err != nil {
		return runs.Plan{}, nil, err
	}
	for _, policy := range source["policies"].([]any) {
		if policy.(object)["project"] != profile.project {
			return runs.Plan{}, nil, conflict("Source permissions or the approved data version changed")
		}
	}
	// The binding is what the finished artifact must prove it trained on. The
	// request fields ride along so a run can be shown as it was reviewed.
	binding := object{
		"method": req.Recipe.Method, "dataset_sha256": source["sha256"], "base_model_sha256": model["sha256"],
		"max_steps": jsonInt(int64(*req.Recipe.MaxSteps)), "tenant": ws.tenant,
		"name": req.Name, "model": req.Model, "source": reference, "profile_sha256": profile.digest,
	}
	resource, err := a.managed.Resource(profile.body, binding)
	if err != nil {
		return runs.Plan{}, nil, conflict("This compute target cannot take this run")
	}
	raw, err := json.Marshal(binding)
	if err != nil {
		return runs.Plan{}, nil, err
	}
	archiveBytes := runs.ArchiveLimit(a.managed.Archiver)
	if archiveBytes < 0 || archiveBytes > 64<<30 {
		return runs.Plan{}, nil, conflict("Check the checkpoint storage limit before training")
	}
	archiveReserve, err := (budget.Monthly{}).ArchiveAllowance(ctx, q, archiveBytes)
	if err != nil {
		return runs.Plan{}, nil, err
	}
	return runs.Plan{
		ArchiveBytes: archiveBytes, ArchiveReserveMicro: archiveReserve,
		Project: profile.project, Profile: profile.name, Target: profile.target, MaxTrainingUSD: req.MaxTrainingUSD,
		DeadlineSeconds: req.timeout(), Binding: raw, Resource: resource,
	}, source, nil
}

func (a *api) prepareRun(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "POST" {
		methodNotAllowed(w, "POST")
		return
	}
	if !managedLaunch(p) && p.role != "member" {
		reject(w, 403, "Ask a workspace admin to review a run.")
		return
	}
	pin, err := pinned(r, false)
	if err != nil {
		managedFail(w, err)
		return
	}
	req, err := readRunRequest(w, r, true)
	if err != nil {
		managedFail(w, err)
		return
	}
	ctx := r.Context()
	var profile savedProfile
	var plan runs.Plan
	var source object
	var blocks []error
	err = a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var err error
		if profile, err = a.managed.activeProfile(ctx, q, ws); err != nil {
			return err
		}
		if pin != "" && pin != profile.digest {
			return conflict(profileChanged)
		}
		if plan, source, err = a.buildPlan(ctx, q, ws, profile, req, true); err != nil {
			return err
		}
		hold, err := plan.Check()
		if err != nil {
			return apiError{422, err.Error()}
		}
		if blocks, err = (budget.Monthly{}).FundingBlocks(ctx, q, map[string]int64{plan.Project: hold}, plan.ArchiveBytes); err != nil {
			return err
		}
		usage, err := readProfileUsage(ctx, q, ws.tenant, profile.name)
		if err != nil {
			return err
		}
		if usage.active >= profile.maxActive {
			blocks = append(blocks, conflict("The compute profile is already running its maximum number of runs"))
		}
		if blocked := usage.allowance(profile, hold); blocked != nil {
			blocks = append(blocks, blocked)
		}
		return nil
	})
	if err != nil {
		managedFail(w, err)
		return
	}
	reasons := []string{}
	for _, block := range blocks {
		reasons = append(reasons, block.Error())
	}
	digest, err := plan.Digest()
	if err != nil {
		managedFail(w, err)
		return
	}
	quote := object{
		"id": req.ID, "name": req.Name, "profile": profile.name, "profile_sha256": profile.digest,
		"project": plan.Project, "target": string(plan.Target), "model": req.Model, "recipe": object{"method": req.Recipe.Method, "max_steps": jsonInt(int64(*req.Recipe.MaxSteps))},
		"source":           object{"kind": req.Source.Kind, "id": req.Source.ID, "dataset_sha256": source["sha256"], "counts": source["counts"]},
		"max_training_usd": req.MaxTrainingUSD, "hold_usd": req.MaxTrainingUSD, "training_timeout_seconds": plan.DeadlineSeconds,
		"quote_sha256": digest, "blocked": len(reasons) > 0, "blocks": reasons,
	}
	if plan.ArchiveBytes > 0 {
		quote["archive_bytes"] = jsonInt(plan.ArchiveBytes)
		quote["archive_reserve_usd"] = budget.Dollars(plan.ArchiveReserveMicro)
	}
	if len(reasons) > 0 {
		// A blocked quote can be read for planning but cannot be approved.
		if r.URL.Query().Get("include_blocked") != "true" {
			reject(w, 409, reasons[0])
			return
		}
		respond(w, 200, quote)
		return
	}
	expires := a.managed.now().Add(a.managed.ttl())
	quote["approval"] = object{"token": a.managed.approval(ws, actorOf(p), req.ID, digest, expires), "expires_at": timestamp(expires), "header": approvalHeader}
	w.Header().Set("Cache-Control", "no-store")
	respond(w, 200, quote)
}

func (a *api) createRun(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if !managedLaunch(p) {
		reject(w, 403, "Ask a workspace admin to start a run.")
		return
	}
	// The profile pin is required: a run must be started against the exact
	// compute settings a person reviewed.
	pin, err := pinned(r, true)
	if err != nil {
		managedFail(w, err)
		return
	}
	req, err := readRunRequest(w, r, false)
	if err != nil {
		managedFail(w, err)
		return
	}
	ctx, svc := r.Context(), a.managed
	orch := svc.space(ws)
	who := actorOf(p)
	// An exact retry of a request that already made its run reads that run. It
	// needs neither a fresh approval nor a reachable provider, and it never holds
	// or queues anything again.
	if existing, found, err := orch.Lookup(ctx, req.ID); err != nil {
		managedFail(w, err)
		return
	} else if found {
		a.repeatRun(w, existing, req, pin)
		return
	}
	profile, err := a.profileFor(ctx, ws, pin)
	if err != nil {
		managedFail(w, err)
		return
	}
	var plan runs.Plan
	err = a.db.Read(ctx, ws.schema, func(q database.Queries) (err error) {
		plan, _, err = a.buildPlan(ctx, q, ws, profile, req, true)
		return err
	})
	if err != nil {
		managedFail(w, err)
		return
	}
	digest, err := plan.Digest()
	if err != nil {
		managedFail(w, err)
		return
	}
	if err := svc.checkApproval(r.Header.Get(approvalHeader), ws, who, req.ID, digest); err != nil {
		managedFail(w, err)
		return
	}
	order, _, err := orch.Admit(ctx, runs.Request{
		Key: req.ID, ID: req.ID, Plan: plan, By: who,
		// Under the workspace write lock, before money is held: the profile and
		// the data's consent are read again, and the profile's concurrency
		// limit is counted among the runs that exist right now.
		Guard: func(ctx context.Context, q database.Queries) error {
			current, err := svc.activeProfile(ctx, q, ws)
			if err != nil {
				return err
			}
			if current.digest != profile.digest {
				return conflict(profileChanged)
			}
			if _, _, err := a.buildPlan(ctx, q, ws, current, req, false); err != nil {
				return err
			}
			usage, err := readProfileUsage(ctx, q, ws.tenant, current.name)
			if err != nil {
				return err
			}
			if usage.active >= current.maxActive {
				return conflict("The compute profile is already running its maximum number of runs")
			}
			hold, err := plan.Check()
			if err != nil {
				return apiError{422, err.Error()}
			}
			return usage.allowance(current, hold)
		},
	})
	if err != nil {
		managedFail(w, err)
		return
	}
	respond(w, 202, publicRun(order))
}

// repeatRun answers a request whose run exists. The same plan returns the run;
// a different one is refused. It writes nothing.
func (a *api) repeatRun(w http.ResponseWriter, existing runs.Order, req runRequest, pin string) {
	var binding object
	if raw, ok := strictJSON(string(existing.Plan.Binding)); ok {
		binding = obj(raw)
	}
	if pin != "" && pin != binding["profile_sha256"] {
		managedFail(w, conflict(profileChanged))
		return
	}
	if binding["name"] != req.Name || binding["model"] != req.Model || binding["method"] != req.Recipe.Method ||
		!sameValue(binding["source"], object{"kind": req.Source.Kind, "id": req.Source.ID}) ||
		!sameValue(binding["max_steps"], jsonInt(int64(*req.Recipe.MaxSteps))) ||
		existing.Plan.MaxTrainingUSD != req.MaxTrainingUSD || existing.Plan.DeadlineSeconds != req.timeout() {
		managedFail(w, runs.ErrKeyReused)
		return
	}
	respond(w, 202, publicRun(existing))
}

// ---- Reading and stopping ----

func (a *api) readRun(w http.ResponseWriter, r *http.Request, ws workspace, id, sub string) {
	ctx := r.Context()
	orch := a.managed.space(ws)
	order, err := orch.Get(ctx, id)
	if err != nil {
		managedFail(w, err)
		return
	}
	switch sub {
	case "":
		respond(w, 200, publicRun(order))
	case "metrics":
		out := object{"run_id": order.ID, "run_revision": jsonInt(order.Revision), "phase": string(order.Phase), "state": "not_reported"}
		if pr := order.Progress; pr != nil {
			out["state"], out["stage"] = "reported", pr.Stage
			out["completed"], out["total"] = jsonInt(int64(pr.Completed)), jsonInt(int64(pr.Total))
		}
		respond(w, 200, out)
	default:
		events := []object{}
		err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
			rows, err := q.Query(ctx, "SELECT seq, at, action, actor FROM managed_events WHERE run_id=$1 ORDER BY seq", order.ID)
			if err != nil {
				return err
			}
			defer rows.Close()
			for rows.Next() {
				var seq int64
				var at, action, actor string
				if err := rows.Scan(&seq, &at, &action, &actor); err != nil {
					return err
				}
				events = append(events, object{"seq": jsonInt(seq), "at": at, "action": action, "actor": actor})
			}
			return rows.Err()
		})
		if err != nil {
			managedFail(w, err)
			return
		}
		respond(w, 200, events)
	}
}

func (a *api) stopRun(w http.ResponseWriter, r *http.Request, ws workspace, p principal, id string) {
	if !managedLaunch(p) {
		reject(w, 403, "Ask a workspace admin to stop a run.")
		return
	}
	order, err := a.managed.space(ws).Cancel(r.Context(), id, "", actorOf(p))
	if err != nil {
		managedFail(w, err)
		return
	}
	respond(w, 200, publicRun(order))
}

// publicRun is the customer's view of a run. Host paths, provider resource
// documents and contracts stay in the operator.
func publicRun(o runs.Order) object {
	var binding object
	if raw, ok := strictJSON(string(o.Plan.Binding)); ok {
		binding = obj(raw)
	}
	request := object{
		"id": o.ID, "name": binding["name"], "model": binding["model"], "source": binding["source"],
		"recipe":           object{"method": binding["method"], "max_steps": binding["max_steps"]},
		"max_training_usd": o.Plan.MaxTrainingUSD, "training_timeout_seconds": jsonInt(int64(o.Plan.DeadlineSeconds)),
	}
	progress := object{}
	var result object
	if len(o.Result) > 0 {
		if v, ok := strictJSON(string(o.Result)); ok {
			result = obj(v)
		}
	}
	for _, key := range []string{"artifact", "reason", "attention", "charge", "cleanup_complete"} {
		if v, ok := result[key]; ok {
			progress[key] = v
		}
	}
	if usage, ok := result["training_usage"]; ok {
		progress["training"] = object{"usage": usage}
	}
	if pr := o.Progress; pr != nil {
		training, _ := progress["training"].(object)
		if training == nil {
			training = object{}
		}
		training["stage"], training["completed"], training["total"] = pr.Stage, jsonInt(int64(pr.Completed)), jsonInt(int64(pr.Total))
		progress["training"] = training
	}
	return object{
		"id": o.ID, "tenant": binding["tenant"], "created_at": timestamp(o.CreatedAt), "phase": string(o.Phase),
		"revision": jsonInt(o.Revision), "request": request, "stop_requested": o.StopRequestedAt != nil,
		"compute":  object{"target": string(o.Plan.Target), "profile": o.Plan.Profile, "project": o.Plan.Project, "deadline": timestamp(o.Deadline)},
		"progress": progress,
	}
}
