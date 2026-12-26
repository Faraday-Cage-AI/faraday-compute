package evaluation

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/pyexec"
)

func TestBenchmarkLifecycle(t *testing.T) {
	ctx := t.Context()
	db := newDB(t)
	run, artifact := seedCheckpoint(t, db, 1)
	data := []byte(`{"id":"1","input":"question","expected":"yes"}`)
	b := Benchmark{RunID: run, ArtifactSHA256: artifact, BaselineSHA256: hexDigest(2), Rules: Rules{fmt.Sprintf("%x", sha256.Sum256(data)), ExactMatch, 0}, HarborDatasetSHA256: testSHA,
		Harbor: pyexec.Spec{V: pyexec.Version, Kind: pyexec.HarborCheck, Inputs: json.RawMessage(`{"split":"test","task_ids":["foo"]}`), Artifacts: []pyexec.ArtifactRef{{Kind: "environments", ID: hexDigest(3), Files: map[string]string{"test.tasks.jsonl": testSHA}}}}}
	kind, err := b.Kind()
	if err != nil {
		t.Fatal(err)
	}
	if _, err = b.Cases([]byte("changed")); err == nil {
		t.Fatal("accepted changed dataset")
	}
	store := jobs.NewStore(db, schema)
	start := func(resume string) jobs.Job {
		var j jobs.Job
		if err := write(t, db, func(q database.Queries) error { var e error; j, e = b.Start(ctx, q, resume); return e }); err != nil {
			t.Fatal(err)
		}
		return j
	}
	release := func(plan Benchmark) error {
		return write(t, db, func(q database.Queries) error { return plan.RequireRelease(ctx, q) })
	}
	promoteLatest := func() error { return write(t, db, func(q database.Queries) error { return b.Promote(ctx, q, "test") }) }
	if release(b) == nil || promoteLatest() == nil {
		t.Fatal("missing evidence")
	}
	j := start("")
	if stopped, err := store.Cancel(ctx, j.ID); err != nil || stopped.State != jobs.Canceled {
		t.Fatal(stopped, err)
	}
	j = start(j.ID)
	claim := func(worker string) *jobs.Claim {
		c, err := store.Claim(ctx, worker, []string{kind}, time.Minute)
		if err != nil || c == nil || c.JobID != j.ID {
			t.Fatal(c, err)
		}
		return c
	}
	lost := claim("lost")
	if err := write(t, db, func(q database.Queries) error {
		_, err := q.Exec(ctx, "UPDATE jobs SET lease_expires_at=now()-interval '1 second' WHERE id=$1", j.ID)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	replacement := claim("replacement")
	if replacement.Generation <= lost.Generation {
		t.Fatal("no recovery")
	}
	check := func(_ context.Context, c jobs.Claim) (jobs.Outcome, error) {
		if c.Kind != "python.harbor_check" {
			t.Fatal(c.Kind)
		}
		return jobs.Outcome{Result: fmt.Appendf(nil, `{"environment_id":%q,"dataset_sha256":%q,"harbor_version":"fixture","split":"test","task_ids":["foo"],"checked":1,"model_requests":0,"trials":[{"task_id":"foo","passed":true,"error":false}],"passed":true}`, hexDigest(3), testSHA)}, nil
	}
	answer := "no"
	calls := 0
	handler, err := b.Handler(data, check, func(_ context.Context, g []Request) ([][]byte, error) {
		want := b.BaselineSHA256
		a := "yes"
		if calls%2 == 1 {
			want = artifact
			a = answer
		}
		calls++
		if g[0].Model != want || g[0].Messages[0].Content != "question" {
			t.Fatal(g)
		}
		return [][]byte{fmt.Appendf(nil, reply, a)}, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	finish := func(c *jobs.Claim) error {
		out, err := handler(ctx, *c)
		if err != nil {
			t.Fatal(err)
		}
		return store.Complete(ctx, *c, out.Result, out.Commit)
	}
	if err := finish(lost); !errors.Is(err, jobs.ErrStaleClaim) {
		t.Fatal(err)
	}
	if err := finish(replacement); err != nil {
		t.Fatal(err)
	}
	if promoteLatest() == nil || release(b) == nil {
		t.Fatal("regression passed despite baseline")
	}
	answer = "yes"
	j = start("")
	if err := finish(claim("next")); err != nil {
		t.Fatal(err)
	}
	if err := promoteLatest(); err != nil {
		t.Fatal(err)
	}
	if err := release(b); err != nil {
		t.Fatal(err)
	}
	other := b
	other.BaselineSHA256 = hexDigest(9)
	if release(other) == nil {
		t.Fatal("changed baseline released")
	}
	other = b
	other.ArtifactSHA256 = hexDigest(10)
	if release(other) == nil {
		t.Fatal("changed checkpoint released")
	}
	j = start("")
	if release(b) == nil || promoteLatest() == nil || status(t, db, run).Releasable() {
		t.Fatal("stale promotion")
	}
	if _, err := store.Cancel(ctx, j.ID); err != nil {
		t.Fatal(err)
	}
	if release(b) == nil {
		t.Fatal("canceled job restored old evidence")
	}
}
