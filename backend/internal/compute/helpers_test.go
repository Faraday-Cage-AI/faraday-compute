package compute

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	neturl "net/url"
	"os"
	"os/exec"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/jackc/pgx/v5"
)

// These tests need PostgreSQL (FARADAY_TEST_DATABASE_URL) and python3 with
// psycopg, because the schema comes from the Python migrations. The first test
// migrates a template database and every test copies it.

var (
	templateOnce sync.Once
	templateName string
	templateErr  error
	dbCounter    atomic.Int64
)

func TestMain(m *testing.M) {
	code := m.Run()
	if err := dropTemplate(); err != nil {
		fmt.Fprintln(os.Stderr, "drop template database:", err)
		code = 1
	}
	os.Exit(code)
}

func dropTemplate() error {
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" || templateName == "" {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	c, err := pgx.Connect(ctx, base)
	if err != nil {
		return err
	}
	defer c.Close(ctx)
	_, err = c.Exec(ctx, "DROP DATABASE IF EXISTS "+pgx.Identifier{templateName}.Sanitize()+" WITH (FORCE)")
	return err
}

func withDatabase(t *testing.T, base, name string) string {
	t.Helper()
	u, err := neturl.Parse(base)
	if err != nil {
		t.Fatal(err)
	}
	u.Path = "/" + name
	q := u.Query()
	q.Del("dbname")
	u.RawQuery = q.Encode()
	return u.String()
}

func newDB(t *testing.T) *database.DB {
	t.Helper()
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" {
		t.Skip("set FARADAY_TEST_DATABASE_URL for integration tests")
	}
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	admin, err := pgx.Connect(ctx, base)
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close(context.Background())
	templateOnce.Do(func() {
		templateName = fmt.Sprintf("faraday_compute_tmpl_%d", time.Now().UnixNano())
		if _, templateErr = admin.Exec(ctx, "CREATE DATABASE "+pgx.Identifier{templateName}.Sanitize()); templateErr != nil {
			return
		}
		cmd := exec.CommandContext(ctx, "python3", "../database/fixture.py", "upgrade")
		cmd.Env = append(os.Environ(), "FIXTURE_DATABASE_URL="+withDatabase(t, base, templateName))
		if out, err := cmd.CombinedOutput(); err != nil {
			templateErr = fmt.Errorf("migrate: %w: %s", err, out)
		}
	})
	if templateErr != nil {
		t.Fatal(templateErr)
	}
	name := fmt.Sprintf("faraday_compute_%d_%d", time.Now().UnixNano(), dbCounter.Add(1))
	quoted := pgx.Identifier{name}.Sanitize()
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+quoted+" TEMPLATE "+pgx.Identifier{templateName}.Sanitize()); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		c, err := pgx.Connect(context.Background(), base)
		if err != nil {
			t.Error(err)
			return
		}
		defer c.Close(context.Background())
		if _, err := c.Exec(context.Background(), "DROP DATABASE "+quoted+" WITH (FORCE)"); err != nil {
			t.Error(err)
		}
	})
	db, err := database.Open(ctx, withDatabase(t, base, name), 16)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	return db
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// rig is a Manager over a fresh database with all three fakes.
type rig struct {
	db   *database.DB
	m    *Manager
	kube *FakeKube
	sm   *FakeSageMaker
	sup  *FakeSupervisor
}

func newRig(t *testing.T) *rig {
	t.Helper()
	db := newDB(t)
	r := &rig{db: db, kube: NewFakeKube(), sm: NewFakeSageMaker(), sup: NewFakeSupervisor()}
	r.m = r.manager()
	return r
}

// manager builds another Manager over the same journal and providers, like a
// second operator process or a restart.
func (r *rig) manager() *Manager {
	return &Manager{
		Journal: NewJournal(r.db, "home"),
		Providers: map[Target]Provider{
			Kubernetes: &KubernetesProvider{
				API: r.kube, Policy: Policy{},
				Config: KubeConfig{Tenant: "home", Namespace: "tenant-ns", VolumeClaim: "shared", WritesEnabled: true, NetworkPolicyVerified: true},
			},
			SageMaker: &SageMakerProvider{
				API: r.sm,
				Config: SageMakerConfig{
					AccountID: "123456789012", Region: "us-east-1", Bucket: "artifacts",
					WorkloadRoleARN: "arn:aws:iam::123456789012:role/faraday-worker",
					InstanceTypes:   []string{"ml.g6.xlarge"}, WritesEnabled: true,
					CleanupRoleARN: "arn:aws:iam::123456789012:role/faraday-cleanup", CleanupSeconds: 3600,
				},
			},
			Local: &LocalProvider{Supervisor: r.sup, Enabled: true},
		},
		Backoff: func(int) time.Duration { return 0 },
		Log:     slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
}

func rawJSON(t *testing.T, v any) json.RawMessage {
	t.Helper()
	b, err := json.Marshal(v)
	must(t, err)
	return b
}

// kubeContract is a Kubernetes contract for a simple manifest of the given kind.
func kubeContract(t *testing.T, run string, role Role, kind, name string, deadline time.Time) Contract {
	t.Helper()
	manifest := map[string]any{
		"apiVersion": "v1", "kind": kind, "metadata": map[string]any{"name": name},
	}
	if kind == "Job" {
		manifest["spec"] = map[string]any{"template": map[string]any{"spec": map[string]any{
			"containers": []any{map[string]any{"name": "w", "resources": map[string]any{"limits": map[string]any{"memory": "1Gi", "cpu": "500m"}}}},
		}}}
	}
	return Contract{Target: Kubernetes, RunID: run, Role: role, Kind: kind, Name: name, Deadline: deadline, Spec: rawJSON(t, manifest)}
}

func smContract(t *testing.T, run string, role Role, kind, name string, deadline time.Time) Contract {
	t.Helper()
	req := map[string]any{"ResourceConfig": map[string]any{"InstanceType": "ml.g6.xlarge", "InstanceCount": 1}}
	if kind == TrainingJob {
		req["StoppingCondition"] = map[string]any{"MaxRuntimeInSeconds": 1800, "MaxPendingTimeInSeconds": 600}
	}
	return Contract{Target: SageMaker, RunID: run, Role: role, Kind: kind, Name: name, Deadline: deadline, Spec: rawJSON(t, req)}
}

func openOps(t *testing.T, m *Manager, run string) []Op {
	t.Helper()
	ops, err := m.Journal.Open(t.Context(), run)
	must(t, err)
	return ops
}

func jobStore(r *rig) *jobs.Store { return jobs.NewStore(r.db, "home") }

func execSQL(t *testing.T, db *database.DB, sql string, args ...any) {
	t.Helper()
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), sql, args...)
		return err
	}))
}

// opOfKind is the open operation of one kind, so a test of a paid resource is
// not confused by the guard that was recorded beside it.
func opOfKind(t *testing.T, m *Manager, run, kind string) Op {
	t.Helper()
	for _, op := range openOps(t, m, run) {
		if op.Contract.Kind == kind {
			return op
		}
	}
	t.Fatalf("run %s has no open %s operation", run, kind)
	return Op{}
}

// shutdownUntilDone repeats Shutdown the way the cleanup job does, until the
// provider confirms everything gone. A guard is only deleted after what it
// protects is confirmed gone, and its own deletion is confirmed by a later read.
func shutdownUntilDone(t *testing.T, m *Manager, run string) int {
	t.Helper()
	for pass := 1; pass <= 6; pass++ {
		done, err := m.Shutdown(t.Context(), run)
		must(t, err)
		if done {
			return pass
		}
	}
	t.Fatalf("run %s was not confirmed clean after 6 passes", run)
	return 0
}
