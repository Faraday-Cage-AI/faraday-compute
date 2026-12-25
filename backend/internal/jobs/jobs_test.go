package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	neturl "net/url"
	"os"
	"os/exec"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// These tests need a PostgreSQL server (FARADAY_TEST_DATABASE_URL) and python3
// with psycopg, because the schema comes from the Python migrations. The first
// test migrates a template database and every test copies it.

var (
	templateOnce sync.Once
	templateName string
	templateErr  error
	dbCounter    atomic.Int64
)

// TestMain drops the shared template once every test is done. It is set even
// when the migration failed after the database was created.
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

func adminURL(t *testing.T) string {
	t.Helper()
	url := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("set FARADAY_TEST_DATABASE_URL for integration tests")
	}
	return url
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

func newStore(t *testing.T) (*Store, *database.DB, string) {
	t.Helper()
	base := adminURL(t)
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	admin, err := pgx.Connect(ctx, base)
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close(context.Background())
	templateOnce.Do(func() {
		templateName = fmt.Sprintf("faraday_jobs_tmpl_%d", time.Now().UnixNano())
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
	name := fmt.Sprintf("faraday_jobs_%d_%d", time.Now().UnixNano(), dbCounter.Add(1))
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
	url := withDatabase(t, base, name)
	db, err := database.Open(ctx, url, 16)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	return NewStore(db, "home"), db, url
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func enqueue(t *testing.T, s *Store, kind string, max int) Job {
	t.Helper()
	j, created, err := s.Enqueue(t.Context(), NewJob{Kind: kind, MaxAttempts: max, Payload: json.RawMessage(`{"n":1}`)})
	must(t, err)
	if !created {
		t.Fatal("not created")
	}
	return j
}

func claim(t *testing.T, s *Store, worker string, kinds ...string) Claim {
	t.Helper()
	c, err := s.Claim(t.Context(), worker, kinds, time.Minute)
	must(t, err)
	if c == nil {
		t.Fatalf("%s found nothing to claim", worker)
	}
	return *c
}

// expire makes a running job's lease run out, as if its worker had died.
func expire(t *testing.T, db *database.DB, id string) {
	t.Helper()
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		tag, err := q.Exec(t.Context(), `UPDATE jobs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = $1 AND state = 'running'`, id)
		if err == nil && tag.RowsAffected() != 1 {
			err = errors.New("job is not running")
		}
		return err
	}))
}

// effects is where tests publish results, one row per job at most, so a second
// commit is visible both as a duplicate row and as a primary key violation.
func effects(t *testing.T, db *database.DB) {
	t.Helper()
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `CREATE TABLE job_effects (job_id TEXT PRIMARY KEY, worker TEXT NOT NULL, generation BIGINT NOT NULL)`)
		return err
	}))
}

func publish(c Claim) func(context.Context, database.Queries) error {
	return func(ctx context.Context, q database.Queries) error {
		_, err := q.Exec(ctx, `INSERT INTO job_effects VALUES ($1, $2, $3)`, c.JobID, c.Worker, c.Generation)
		return err
	}
}

func published(t *testing.T, db *database.DB, id string) (rows []string) {
	t.Helper()
	must(t, db.Read(t.Context(), "home", func(q database.Queries) error {
		r, err := q.Query(t.Context(), `SELECT worker || '/' || generation FROM job_effects WHERE job_id = $1`, id)
		if err != nil {
			return err
		}
		rows, err = pgx.CollectRows(r, pgx.RowTo[string])
		return err
	}))
	return rows
}

func TestEnqueueDeduplicates(t *testing.T) {
	s, _, _ := newStore(t)
	ctx := t.Context()
	first, created, err := s.Enqueue(ctx, NewJob{Kind: "train", DedupeKey: "run-1"})
	must(t, err)
	again, created2, err := s.Enqueue(ctx, NewJob{Kind: "train", DedupeKey: "run-1", MaxAttempts: 9})
	must(t, err)
	if !created || created2 || again.ID != first.ID || again.MaxAttempts != 3 {
		t.Fatalf("created %v %v, %+v", created, created2, again)
	}
	if _, _, err := s.Enqueue(ctx, NewJob{Kind: ""}); err == nil {
		t.Fatal("accepted a job without a kind")
	}
	if _, _, err := s.Enqueue(ctx, NewJob{Kind: "x", Payload: json.RawMessage(`[1]`)}); err == nil {
		t.Fatal("accepted a payload that is not an object")
	}
	if _, err := s.Get(ctx, "missing"); !errors.Is(err, ErrNotFound) {
		t.Fatal(err)
	}
}

func TestClaimOrderKindsAndDelay(t *testing.T) {
	s, _, _ := newStore(t)
	ctx := t.Context()
	first := enqueue(t, s, "a", 3)
	second := enqueue(t, s, "a", 3)
	_, _, err := s.Enqueue(ctx, NewJob{Kind: "a", Delay: time.Hour})
	must(t, err)
	other := enqueue(t, s, "b", 3)

	if c, err := s.Claim(ctx, "w", nil, time.Minute); err != nil || c != nil {
		t.Fatalf("claimed with no kinds: %v %v", c, err)
	}
	c1 := claim(t, s, "w1", "a")
	c2 := claim(t, s, "w2", "a")
	if c1.JobID != first.ID || c2.JobID != second.ID {
		t.Fatalf("claimed %s then %s, want oldest first", c1.JobID, c2.JobID)
	}
	if c1.Generation != 1 || c1.Attempt != 1 || c1.MaxAttempts != 3 || string(c1.Payload) != `{"n": 1}` {
		t.Fatalf("%+v", c1)
	}
	if c, err := s.Claim(ctx, "w3", []string{"a"}, time.Minute); err != nil || c != nil {
		t.Fatalf("claimed a delayed or running job: %v %v", c, err)
	}
	if c := claim(t, s, "w3", "b"); c.JobID != other.ID {
		t.Fatal("kind filter ignored")
	}
}

// The scenario the whole package exists for: a worker dies, the job is retried
// by another worker, and the dead worker's late result must not land.
func TestWorkerDeathAndStaleCompletion(t *testing.T) {
	s, db, _ := newStore(t)
	ctx := t.Context()
	effects(t, db)
	job := enqueue(t, s, "train", 3)

	a := claim(t, s, "worker-a", "train")
	expire(t, db, job.ID) // worker-a dies without a heartbeat.
	if got, _ := s.Get(ctx, job.ID); got.State != Running || got.ClaimedBy == nil || *got.ClaimedBy != "worker-a" {
		t.Fatalf("an expired lease alone must not change the job: %+v", got)
	}

	b := claim(t, s, "worker-b", "train")
	if b.JobID != job.ID || b.Generation != 2 || b.Attempt != 2 {
		t.Fatalf("retry claim %+v", b)
	}

	// worker-a wakes up and tries everything it could.
	if err := s.Complete(ctx, a, json.RawMessage(`{"by":"a"}`), publish(a)); !errors.Is(err, ErrStaleClaim) {
		t.Fatalf("stale Complete: %v", err)
	}
	if _, err := s.Heartbeat(ctx, a, time.Minute); !errors.Is(err, ErrStaleClaim) {
		t.Fatalf("stale Heartbeat: %v", err)
	}
	if _, err := s.Fail(ctx, a, "late", true, 0); !errors.Is(err, ErrStaleClaim) {
		t.Fatalf("stale Fail: %v", err)
	}
	if _, err := s.Release(ctx, a); !errors.Is(err, ErrStaleClaim) {
		t.Fatalf("stale Release: %v", err)
	}
	if rows := published(t, db, job.ID); len(rows) != 0 {
		t.Fatalf("stale worker published %v", rows)
	}
	if got, _ := s.Get(ctx, job.ID); got.State != Running || got.Generation != 2 || *got.ClaimedBy != "worker-b" {
		t.Fatalf("stale calls changed the job: %+v", got)
	}

	must(t, s.Complete(ctx, b, json.RawMessage(`{"by":"b"}`), publish(b)))

	// Even after the job finished, neither worker can commit again.
	for _, c := range []Claim{a, b} {
		if err := s.Complete(ctx, c, json.RawMessage(`{"by":"late"}`), publish(c)); !errors.Is(err, ErrStaleClaim) {
			t.Fatalf("Complete after finish for %s: %v", c, err)
		}
	}
	got, err := s.Get(ctx, job.ID)
	must(t, err)
	if got.State != Succeeded || string(got.Result) != `{"by": "b"}` || got.ClaimedBy != nil || got.FinishedAt == nil {
		t.Fatalf("%+v", got)
	}
	if rows := published(t, db, job.ID); len(rows) != 1 || rows[0] != "worker-b/2" {
		t.Fatalf("published %v, want only worker-b/2", rows)
	}
}

// A worker that merely paused past its lease may still finish while nobody has
// recovered the job. That is still a single commit.
func TestPausedWorkerFinishesBeforeRecovery(t *testing.T) {
	s, db, _ := newStore(t)
	effects(t, db)
	job := enqueue(t, s, "train", 3)
	a := claim(t, s, "worker-a", "train")
	expire(t, db, job.ID)
	must(t, s.Complete(t.Context(), a, nil, publish(a)))
	if got, _ := s.Get(t.Context(), job.ID); got.State != Succeeded || got.Result != nil {
		t.Fatalf("%+v", got)
	}
	if c, err := s.Claim(t.Context(), "worker-b", []string{"train"}, time.Minute); err != nil || c != nil {
		t.Fatalf("finished job claimed again: %v %v", c, err)
	}
}

// Both claimants of a retried job try to commit at the same moment, many
// times over. The database must let exactly one through.
func TestRetriedClaimCannotCommitSecondResult(t *testing.T) {
	s, db, _ := newStore(t)
	effects(t, db)
	for round := 0; round < 25; round++ {
		job := enqueue(t, s, "train", 3)
		a := claim(t, s, "worker-a", "train")
		expire(t, db, job.ID)
		b := claim(t, s, "worker-b", "train")

		var wins atomic.Int32
		var wg sync.WaitGroup
		start := make(chan struct{})
		for _, c := range []Claim{a, b} {
			wg.Add(1)
			go func() {
				defer wg.Done()
				<-start
				switch err := s.Complete(t.Context(), c, json.RawMessage(fmt.Sprintf(`{"by":%q}`, c.Worker)), publish(c)); {
				case err == nil:
					wins.Add(1)
				case errors.Is(err, ErrStaleClaim):
				default:
					t.Errorf("round %d %s: %v", round, c, err)
				}
			}()
		}
		close(start)
		wg.Wait()
		if wins.Load() != 1 {
			t.Fatalf("round %d: %d commits", round, wins.Load())
		}
		rows := published(t, db, job.ID)
		got, err := s.Get(t.Context(), job.ID)
		must(t, err)
		// Only the current generation can win, whatever the timing.
		if len(rows) != 1 || rows[0] != "worker-b/2" || got.State != Succeeded || string(got.Result) != `{"by": "worker-b"}` {
			t.Fatalf("round %d: rows %v, job %+v", round, rows, got)
		}
	}
}

func TestFinishedJobsAreFinalInTheDatabase(t *testing.T) {
	s, db, _ := newStore(t)
	job := enqueue(t, s, "train", 3)
	c := claim(t, s, "w", "train")
	must(t, s.Complete(t.Context(), c, json.RawMessage(`{}`), nil))
	err := db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `UPDATE jobs SET state = 'running', claimed_by = 'x', lease_expires_at = now(), finished_at = NULL, result = NULL WHERE id = $1`, job.ID)
		return err
	})
	if err == nil {
		t.Fatal("a finished job was reopened")
	}
	err = db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `UPDATE jobs SET result = '{"forged":true}' WHERE id = $1`, job.ID)
		return err
	})
	if err == nil {
		t.Fatal("a finished job's result was rewritten")
	}
}

func TestCompleteCommitFailureWritesNothing(t *testing.T) {
	s, db, _ := newStore(t)
	effects(t, db)
	job := enqueue(t, s, "train", 3)
	c := claim(t, s, "w", "train")
	boom := errors.New("boom")
	err := s.Complete(t.Context(), c, nil, func(ctx context.Context, q database.Queries) error {
		if err := publish(c)(ctx, q); err != nil {
			return err
		}
		return boom
	})
	if !errors.Is(err, boom) {
		t.Fatal(err)
	}
	if rows := published(t, db, job.ID); len(rows) != 0 {
		t.Fatalf("partial commit %v", rows)
	}
	if got, _ := s.Get(t.Context(), job.ID); got.State != Running {
		t.Fatalf("%+v", got)
	}
	must(t, s.Complete(t.Context(), c, nil, publish(c)))
}

func TestRetriesBackoffAndExhaustion(t *testing.T) {
	s, db, _ := newStore(t)
	ctx := t.Context()
	job := enqueue(t, s, "train", 3)

	c := claim(t, s, "w", "train")
	state, err := s.Fail(ctx, c, "transient", true, time.Hour)
	must(t, err)
	if state != Queued {
		t.Fatal(state)
	}
	if c, err := s.Claim(ctx, "w", []string{"train"}, time.Minute); err != nil || c != nil {
		t.Fatalf("claimed during backoff: %v %v", c, err)
	}
	must(t, db.Write(ctx, "home", func(q database.Queries) error {
		_, err := q.Exec(ctx, `UPDATE jobs SET run_after = clock_timestamp() WHERE id = $1`, job.ID)
		return err
	}))
	c = claim(t, s, "w", "train")
	if c.Generation != 2 || c.Attempt != 2 {
		t.Fatalf("%+v", c)
	}
	if _, err := s.Fail(ctx, c, "transient", true, 0); err != nil {
		t.Fatal(err)
	}
	c = claim(t, s, "w", "train")
	if c.Attempt != 3 {
		t.Fatalf("%+v", c)
	}
	state, err = s.Fail(ctx, c, "transient again", true, 0)
	must(t, err)
	got, _ := s.Get(ctx, job.ID)
	if state != Failed || got.State != Failed || got.LastError == nil || *got.LastError != "transient again" || got.FinishedAt == nil {
		t.Fatalf("out of attempts: %s %+v", state, got)
	}

	permanent := enqueue(t, s, "train", 5)
	c = claim(t, s, "w", "train")
	if state, err := s.Fail(ctx, c, "bad input", false, 0); err != nil || state != Failed {
		t.Fatalf("%s %v", state, err)
	}
	if got, _ := s.Get(ctx, permanent.ID); got.Attempts != 1 {
		t.Fatalf("%+v", got)
	}
}

func TestLeaseExpiryExhaustsAttempts(t *testing.T) {
	s, db, _ := newStore(t)
	ctx := t.Context()
	job := enqueue(t, s, "train", 2)
	for i := 1; i <= 2; i++ {
		c := claim(t, s, "w", "train")
		if c.Attempt != i {
			t.Fatalf("%+v", c)
		}
		expire(t, db, job.ID)
	}
	if c, err := s.Claim(ctx, "w", []string{"train"}, time.Minute); err != nil || c != nil {
		t.Fatalf("a job with no attempts left was claimed: %v %v", c, err)
	}
	got, _ := s.Get(ctx, job.ID)
	if got.State != Failed || got.Attempts != 2 || got.Generation != 2 || got.LastError == nil || *got.LastError != "worker lease expired" {
		t.Fatalf("%+v", got)
	}
}

func TestRecoverWithoutClaiming(t *testing.T) {
	s, db, _ := newStore(t)
	job := enqueue(t, s, "train", 3)
	claim(t, s, "w", "train")
	if n, err := s.Recover(t.Context()); err != nil || n != 0 {
		t.Fatalf("recovered a live lease: %d %v", n, err)
	}
	expire(t, db, job.ID)
	if n, err := s.Recover(t.Context()); err != nil || n != 1 {
		t.Fatalf("%d %v", n, err)
	}
	if got, _ := s.Get(t.Context(), job.ID); got.State != Queued || got.ClaimedBy != nil || got.LeaseExpiresAt != nil {
		t.Fatalf("%+v", got)
	}
}

func TestHeartbeatExtendsLease(t *testing.T) {
	s, _, _ := newStore(t)
	job := enqueue(t, s, "train", 3)
	c, err := s.Claim(t.Context(), "w", []string{"train"}, time.Second)
	must(t, err)
	l, err := s.Heartbeat(t.Context(), *c, time.Hour)
	must(t, err)
	if !l.ExpiresAt.After(c.LeaseExpiresAt.Add(50*time.Minute)) || l.CancelRequested {
		t.Fatalf("%+v %+v", c, l)
	}
	if got, _ := s.Get(t.Context(), job.ID); got.LeaseExpiresAt == nil || !got.LeaseExpiresAt.Equal(l.ExpiresAt) {
		t.Fatalf("%+v", got)
	}
	if _, err := s.Heartbeat(t.Context(), *c, 0); err == nil {
		t.Fatal("accepted a zero lease")
	}
}

func TestCancel(t *testing.T) {
	s, db, _ := newStore(t)
	ctx := t.Context()
	effects(t, db)

	queued := enqueue(t, s, "train", 3)
	got, err := s.Cancel(ctx, queued.ID)
	must(t, err)
	if got.State != Canceled || got.FinishedAt == nil {
		t.Fatalf("%+v", got)
	}
	if c, err := s.Claim(ctx, "w", []string{"train"}, time.Minute); err != nil || c != nil {
		t.Fatalf("claimed a canceled job: %v %v", c, err)
	}

	// A live worker is told at its next heartbeat and ends the job itself.
	running := enqueue(t, s, "train", 3)
	c := claim(t, s, "w", "train")
	got, err = s.Cancel(ctx, running.ID)
	must(t, err)
	if got.State != Running || got.CancelRequestedAt == nil {
		t.Fatalf("%+v", got)
	}
	l, err := s.Heartbeat(ctx, c, time.Minute)
	must(t, err)
	if !l.CancelRequested {
		t.Fatal("worker was not told")
	}
	state, err := s.Fail(ctx, c, "stopped", true, 0)
	must(t, err)
	if state != Canceled {
		t.Fatalf("a canceled job must not retry: %s", state)
	}
	again, err := s.Cancel(ctx, running.ID)
	must(t, err)
	if again.State != Canceled || again.FinishedAt == nil {
		t.Fatalf("%+v", again)
	}

	// A worker that is already dead cannot acknowledge, so cancel is immediate.
	dead := enqueue(t, s, "train", 3)
	d := claim(t, s, "dead", "train")
	expire(t, db, dead.ID)
	got, err = s.Cancel(ctx, dead.ID)
	must(t, err)
	if got.State != Canceled || got.ClaimedBy != nil {
		t.Fatalf("%+v", got)
	}
	if err := s.Complete(ctx, d, nil, publish(d)); !errors.Is(err, ErrStaleClaim) {
		t.Fatalf("a canceled job took a late result: %v", err)
	}
	if rows := published(t, db, dead.ID); len(rows) != 0 {
		t.Fatal(rows)
	}

	// A result that was already produced is kept when cancel comes too late.
	late := enqueue(t, s, "train", 3)
	l2 := claim(t, s, "w", "train")
	_, err = s.Cancel(ctx, late.ID)
	must(t, err)
	must(t, s.Complete(ctx, l2, json.RawMessage(`{"done":true}`), nil))
	if got, _ := s.Get(ctx, late.ID); got.State != Succeeded {
		t.Fatalf("%+v", got)
	}

	if _, err := s.Cancel(ctx, "missing"); !errors.Is(err, ErrNotFound) {
		t.Fatal(err)
	}
}

func TestReleaseDoesNotCountTheAttempt(t *testing.T) {
	s, _, _ := newStore(t)
	ctx := t.Context()
	job := enqueue(t, s, "train", 1)
	c := claim(t, s, "w", "train")
	state, err := s.Release(ctx, c)
	must(t, err)
	if state != Queued {
		t.Fatal(state)
	}
	if got, _ := s.Get(ctx, job.ID); got.Attempts != 0 || got.State != Queued || got.Generation != 1 {
		t.Fatalf("%+v", got)
	}
	next := claim(t, s, "w2", "train")
	if next.Generation != 2 || next.Attempt != 1 {
		t.Fatalf("%+v", next)
	}
	if _, err := s.Release(ctx, c); !errors.Is(err, ErrStaleClaim) {
		t.Fatal(err)
	}
}

func TestConcurrentClaimsNeverShareAJob(t *testing.T) {
	s, _, _ := newStore(t)
	const jobs, workers = 12, 24
	for range jobs {
		enqueue(t, s, "train", 3)
	}
	var mu sync.Mutex
	seen := map[string]string{}
	var wg sync.WaitGroup
	for w := range workers {
		wg.Add(1)
		go func() {
			defer wg.Done()
			c, err := s.Claim(t.Context(), fmt.Sprintf("w%d", w), []string{"train"}, time.Minute)
			if err != nil {
				t.Error(err)
				return
			}
			if c == nil {
				return
			}
			mu.Lock()
			defer mu.Unlock()
			if prev, dup := seen[c.JobID]; dup {
				t.Errorf("job %s claimed by %s and %s", c.JobID, prev, c.Worker)
			}
			seen[c.JobID] = c.Worker
		}()
	}
	wg.Wait()
	if len(seen) != jobs {
		t.Fatalf("%d of %d jobs claimed", len(seen), jobs)
	}
}
