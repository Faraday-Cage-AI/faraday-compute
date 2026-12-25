package main

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
	"github.com/jackc/pgx/v5"
)

// managedService is the training controller of this operator: the providers it
// may use, and one orchestrator and job runner for every workspace that asks.
// An api without one (api.managed == nil) is an unconfigured installation, and
// every managed-run route refuses to start work.
//
// Nothing here spends money or allocates compute by itself. Admission is
// runs.Orchestrator.Admit, which holds the budget and queues the drive job in
// one transaction; the providers are only reached through compute.Manager,
// whose journal makes a second create impossible.
type managedService struct {
	// Registry names the providers and the host placement policy.
	Registry *compute.Registry
	// Profile names the active compute profile when a workspace saved several.
	// A workspace with exactly one saved profile does not need it.
	Profile string
	// Resource builds the provider's own document for a run's training
	// resource from the saved profile and the training binding. It is the only
	// provider-specific part of a plan. Without it a target cannot be quoted.
	Resource func(profile object, binding object) (runs.Resource, error)
	// Output is the folder holding the run folders a worker writes to. The
	// default is the profile's shared root plus "runs", as ManagedFiles does.
	Output func(profile object) (string, error)
	Stager runs.Stager
	// Archiver publishes the verified checkpoint as a private archive before
	// it is registered. A host that serves checkpoints sets it
	// (staging.Archiver); without it the checkpoint is registered unarchived.
	Archiver runs.Archiver
	Progress runs.ProgressSource
	// Secret keys the approvals. It must be kept across restarts so a quote
	// survives one, and be at least 32 bytes.
	Secret []byte
	// ApprovalTTL is how long a reviewed quote may be submitted. Default 15 minutes.
	ApprovalTTL time.Duration
	// Now is the clock approvals use. Default time.Now.
	Now func() time.Time
	// Worker tuning. Zero values take the runner's defaults.
	Poll, Lease, DrainTimeout time.Duration
	CleanupGrace              time.Duration
	Backoff                   func(attempt int) time.Duration
	// JobBackoff is the wait before a failed job is tried again.
	JobBackoff func(attempt int) time.Duration
	// Fault is for tests; see runs.Orchestrator.Fault.
	Fault func(point string) error
	Log   *slog.Logger

	db *database.DB

	mu      sync.Mutex
	ctx     context.Context
	stop    context.CancelFunc
	runners sync.WaitGroup
	spaces  map[string]*runs.Orchestrator
	worker  string
}

// newManagedService checks a service and binds it to a database.
func newManagedService(db *database.DB, s *managedService) (*managedService, error) {
	if db == nil || s == nil || s.Registry == nil {
		return nil, errors.New("managed compute needs a database and providers")
	}
	if len(s.Secret) < 32 {
		return nil, errors.New("managed compute needs an approval secret of at least 32 bytes")
	}
	s.db = db
	s.spaces = map[string]*runs.Orchestrator{}
	s.worker = "go-operator-" + randomID(6)
	return s, nil
}

func (s *managedService) now() time.Time {
	if s.Now != nil {
		return s.Now()
	}
	return time.Now()
}

func (s *managedService) ttl() time.Duration {
	if s.ApprovalTTL > 0 {
		return s.ApprovalTTL
	}
	return 15 * time.Minute
}

func (s *managedService) log() *slog.Logger {
	if s.Log != nil {
		return s.Log
	}
	return slog.Default()
}

// Start lets the service run jobs. Workspaces get their runner the first time
// they are used or recovered. Cancel ctx, or call Close, to drain.
func (s *managedService) Start(ctx context.Context) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ctx == nil {
		s.ctx, s.stop = context.WithCancel(ctx)
	}
}

// Close drains every runner: running steps finish or give their claims back,
// and nothing new is claimed. A later service on the same database continues
// from what is stored.
func (s *managedService) Close() {
	s.mu.Lock()
	stop := s.stop
	s.mu.Unlock()
	if stop != nil {
		stop()
	}
	s.runners.Wait()
}

// space returns the orchestrator of a workspace and, once the service has
// started, makes sure its job runner is working.
func (s *managedService) space(ws workspace) *runs.Orchestrator {
	s.mu.Lock()
	defer s.mu.Unlock()
	if o, ok := s.spaces[ws.schema]; ok {
		return o
	}
	manager := &compute.Manager{
		Journal: compute.NewJournal(s.db, ws.schema), Providers: s.Registry.Providers,
		CleanupGrace: s.CleanupGrace, Backoff: s.Backoff, Log: s.Log,
	}
	o := &runs.Orchestrator{
		DB: s.db, Schema: ws.schema, Compute: manager, Budget: budget.Monthly{},
		Verifier: profileVerifier{s, ws}, Stager: s.Stager, Archiver: s.Archiver, Progress: s.Progress,
		Poll: s.Poll, Fault: s.Fault, Log: s.Log,
	}
	s.spaces[ws.schema] = o
	if s.ctx == nil {
		return o
	}
	store := jobs.NewStore(s.db, ws.schema)
	handlers := o.Handlers()
	for kind, h := range compute.Handlers(manager, store) {
		handlers[kind] = h
	}
	runner := &jobs.Runner{
		Store: store, Worker: s.worker + "-" + ws.schema, Handlers: handlers, Lease: s.Lease,
		Poll: s.Poll, Concurrency: 4, DrainTimeout: s.DrainTimeout, Backoff: s.JobBackoff, Log: s.Log,
	}
	s.runners.Add(1)
	ctx := s.ctx
	go func() {
		defer s.runners.Done()
		if err := runner.Run(ctx); err != nil && ctx.Err() == nil {
			s.log().Error("managed job runner stopped", "workspace", ws.space, "error", err)
		}
	}()
	return o
}

// recover gives every unfinished run of a workspace a driver. Runs are never
// lost by a restart: their state is in the database, and the drive job resumes
// from the journal, so nothing is submitted twice.
func (s *managedService) recover(ctx context.Context, ws workspace) {
	n, err := s.space(ws).Resume(ctx)
	switch {
	case err != nil && ctx.Err() == nil:
		s.log().Error("could not resume managed runs", "workspace", ws.space, "error", err)
	case n > 0:
		s.log().Info("resumed managed runs", "workspace", ws.space, "runs", n)
	}
}

// startManaged runs recovery for every workspace now and for new ones later.
// It does nothing on an installation without managed compute.
func (a *api) startManaged(ctx context.Context) {
	if a.managed == nil || a.db == nil {
		return
	}
	a.managed.Start(ctx)
	go func() {
		for {
			spaces := []workspace{{"home", a.rootSchema, a.tenant}}
			var ids []string
			err := a.db.Read(ctx, "control", func(q database.Queries) error {
				rows, err := q.Query(ctx, "SELECT id FROM workspaces ORDER BY id")
				if err != nil {
					return err
				}
				ids, err = pgx.CollectRows(rows, pgx.RowTo[string])
				return err
			})
			if err == nil {
				for _, id := range ids {
					spaces = append(spaces, workspace{id, strings.Replace(id, "-", "_", 1), id})
				}
			}
			for _, ws := range spaces {
				a.managed.recover(ctx, ws)
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(30 * time.Second):
			}
		}
	}()
}

// ---- Saved profile ----

var (
	errNoProfile    = errors.New("no compute profile is saved for this workspace")
	errManyProfiles = errors.New("choose one active compute profile")
)

// savedProfile is a stored compute profile whose digest was checked.
type savedProfile struct {
	name, project, backend, sharedRoot, digest string
	target                                     compute.Target
	maxReserved                                string
	maxActive                                  int
	// What one second of the training stage may cost: the reviewed full hourly
	// rate, the fixed overhead per run and the cleanup time funded on the stage.
	hourlyMicro, overheadMicro int64
	cleanupSeconds             int
	models                     []object
	body                       object
}

func backendTarget(backend string) (compute.Target, bool) {
	switch backend {
	case "local-qualification":
		return compute.Local, true
	case "kubernetes":
		return compute.Kubernetes, true
	case "aws-sagemaker":
		return compute.SageMaker, true
	}
	return "", false
}

func profileDecimal(v any) string {
	switch t := v.(type) {
	case string:
		return t
	case json.Number:
		return t.String()
	}
	return ""
}

// profileMicro reads an optional USD amount of a stored profile, rounding up.
func profileMicro(v any) (int64, error) {
	text := profileDecimal(v)
	if text == "" {
		return 0, nil
	}
	return budget.CeilMicro(text)
}

// trainingCost is the most the training stage can cost when it runs to its
// deadline: its window and the cleanup time at the reviewed rate, plus the
// overhead, each rounded up as stage_amounts does. A reservation below this
// would let the provider keep training after the money is gone.
func (p savedProfile) trainingCost(deadlineSeconds int) int64 {
	window := int64(deadlineSeconds + p.cleanupSeconds)
	return (window*p.hourlyMicro+3599)/3600 + p.overheadMicro
}

// parseProfile checks the stored row the way ManagedStore.saved_profile does and
// reads the fields the controller needs. Anything it cannot trust is the same
// integrity refusal the download routes give.
func parseProfile(tenant, digestColumn, text string) (savedProfile, error) {
	parsed, ok := strictJSON(text)
	body, isObject := parsed.(object)
	if !ok || !isObject {
		return savedProfile{}, conflict(profileIntegrity)
	}
	encoded, err := encode(body)
	if err != nil || sha(encoded) != digestColumn {
		return savedProfile{}, conflict(profileIntegrity)
	}
	if body["tenant"] != tenant {
		return savedProfile{}, conflict("Saved model storage belongs to another workspace")
	}
	compute_ := obj(body["compute"])
	p := savedProfile{
		name: str(body["name"]), project: str(body["project"]), backend: str(compute_["backend"]),
		sharedRoot: str(compute_["shared_root"]), digest: digestColumn, maxReserved: profileDecimal(body["max_reserved_usd"]),
		maxActive: 1, body: body,
	}
	if n, ok := body["max_active_runs"].(json.Number); ok {
		if v, err := n.Int64(); err == nil && v >= 1 && v <= 8 {
			p.maxActive = int(v)
		}
	}
	p.target, ok = backendTarget(p.backend)
	var rateErr error
	if p.hourlyMicro, rateErr = profileMicro(compute_["full_hourly_usd"]); rateErr != nil || ok && p.target != compute.Local && p.hourlyMicro < 1 {
		return savedProfile{}, conflict(profileIntegrity)
	}
	if p.overheadMicro, rateErr = profileMicro(compute_["per_run_overhead_usd"]); rateErr != nil {
		return savedProfile{}, conflict(profileIntegrity)
	}
	if p.target == compute.SageMaker {
		// SageMakerCompute.cleanup_seconds defaults to 30 minutes.
		p.cleanupSeconds = 1800
		if n, ok := obj(compute_["aws"])["cleanup_seconds"].(json.Number); ok {
			if v, err := n.Int64(); err == nil && v >= 1800 && v <= 3600 {
				p.cleanupSeconds = int(v)
			}
		}
	}
	models, _ := body["models"].([]any)
	for _, m := range models {
		if model, ok := m.(object); ok && validText(model["name"], 128) {
			p.models = append(p.models, model)
		}
	}
	if !ok || !validText(p.name, 128) || !validText(p.project, 63) || !validText(p.sharedRoot, 4096) ||
		len(p.models) == 0 || len(p.models) != len(models) {
		return savedProfile{}, conflict(profileIntegrity)
	}
	if micro, err := budget.CeilMicro(p.maxReserved); err != nil || micro < 1 {
		return savedProfile{}, conflict(profileIntegrity)
	}
	return p, nil
}

// activeProfile is the workspace's compute profile: the one the service names,
// or the only one saved. The tenant filter keeps another workspace's profile out.
func (s *managedService) activeProfile(ctx context.Context, q database.Queries, ws workspace) (savedProfile, error) {
	rows, err := q.Query(ctx, "SELECT name, digest, body FROM managed_profiles WHERE tenant=$1 ORDER BY name", ws.tenant)
	if err != nil {
		return savedProfile{}, err
	}
	type row struct{ name, digest, body string }
	found, err := pgx.CollectRows(rows, func(r pgx.CollectableRow) (row, error) {
		var v row
		return v, r.Scan(&v.name, &v.digest, &v.body)
	})
	if err != nil {
		return savedProfile{}, err
	}
	var chosen *row
	for i := range found {
		if s.Profile != "" && found[i].name == s.Profile {
			chosen = &found[i]
		}
	}
	switch {
	case chosen != nil:
	case s.Profile == "" && len(found) == 1:
		chosen = &found[0]
	case len(found) == 0 || s.Profile != "":
		return savedProfile{}, errNoProfile
	default:
		return savedProfile{}, errManyProfiles
	}
	return parseProfile(ws.tenant, chosen.digest, chosen.body)
}

// namedProfile reads a run's profile by name for the verifier.
func namedProfile(ctx context.Context, q database.Queries, tenant, name string) (savedProfile, error) {
	var digest, text string
	err := q.QueryRow(ctx, "SELECT digest, body FROM managed_profiles WHERE name=$1 AND tenant=$2", name, tenant).Scan(&digest, &text)
	if errors.Is(err, pgx.ErrNoRows) {
		return savedProfile{}, conflict("The saved model's storage configuration is unavailable")
	}
	if err != nil {
		return savedProfile{}, err
	}
	return parseProfile(tenant, digest, text)
}

// profileVerifier checks a finished run's files in the run's own profile's
// shared root, so a profile saved later or changed cannot redirect the check.
type profileVerifier struct {
	s  *managedService
	ws workspace
}

func (v profileVerifier) Verify(ctx context.Context, o runs.Order) (runs.Artifact, error) {
	var p savedProfile
	err := v.s.db.Read(ctx, v.ws.schema, func(q database.Queries) (err error) {
		p, err = namedProfile(ctx, q, v.ws.tenant, o.Plan.Profile)
		return err
	})
	if err != nil {
		return runs.Artifact{}, fmt.Errorf("%w: %v", runs.ErrTransient, err)
	}
	if p.target != o.Plan.Target {
		return runs.Artifact{}, errors.New("the saved profile no longer matches the run's compute target")
	}
	root, err := v.s.output(p.body)
	if err != nil {
		return runs.Artifact{}, fmt.Errorf("%w: %v", runs.ErrTransient, err)
	}
	return runs.FolderVerifier{Root: root}.Verify(ctx, o)
}

func (s *managedService) output(profile object) (string, error) {
	if s.Output != nil {
		return s.Output(profile)
	}
	root, err := plainPath(str(obj(profile["compute"])["shared_root"]))
	if err != nil {
		return "", err
	}
	return filepath.Join(root, "runs"), nil
}

// ---- Approvals ----

const approvalVersion = "v1"

var errApproval = conflict("The reviewed quote is not valid for this run. Review the run again.")
var errApprovalExpired = conflict("The reviewed quote expired. Review the run again.")

// approval is the proof that a person reviewed one exact plan for one run: a
// keyed digest of the workspace, the reviewer, the run ID, the plan digest and
// the expiry. It changes nothing in storage. What makes it usable once is the
// run ID: the run row and its hold are created in one transaction under that
// ID, so a second use returns the run that exists instead of making another.
func (s *managedService) approval(ws workspace, who, id, digest string, expires time.Time) string {
	unix := strconv.FormatInt(expires.Unix(), 10)
	return approvalVersion + "." + unix + "." + s.mac(ws, who, id, digest, unix)
}

func (s *managedService) mac(ws workspace, who, id, digest, unix string) string {
	h := hmac.New(sha256.New, s.Secret)
	for _, part := range []string{approvalVersion, ws.space, ws.tenant, who, id, digest, unix} {
		h.Write([]byte(part))
		h.Write([]byte{0})
	}
	return hex.EncodeToString(h.Sum(nil))
}

// checkApproval verifies a token against the plan being submitted. A valid
// token past its expiry is errApprovalExpired, so a caller can tell a stale
// review from a forged one.
func (s *managedService) checkApproval(token string, ws workspace, who, id, digest string) error {
	parts := strings.Split(token, ".")
	if len(parts) != 3 || parts[0] != approvalVersion {
		return errApproval
	}
	unix, err := strconv.ParseInt(parts[1], 10, 64)
	if err != nil {
		return errApproval
	}
	if !hmac.Equal([]byte(parts[2]), []byte(s.mac(ws, who, id, digest, parts[1]))) {
		return errApproval
	}
	if !s.now().Before(time.Unix(unix, 0)) {
		return errApprovalExpired
	}
	return nil
}
