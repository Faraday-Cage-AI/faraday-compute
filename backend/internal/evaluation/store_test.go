package evaluation

import (
	"context"
	"errors"
	"fmt"
	"reflect"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5/pgconn"
)

const (
	schema  = "home"
	testSHA = "7e57000000000000000000000000000000000000000000000000000000000000"
)

var rules = Rules{TestSHA256: testSHA, Metric: ExactMatch, MinScore: 0.9}

func hexDigest(n int) string { return fmt.Sprintf("%064x", n) }

func write(t *testing.T, db *database.DB, fn func(q database.Queries) error) error {
	t.Helper()
	return db.Write(t.Context(), schema, fn)
}

// seedCheckpoint registers a finished run with a checkpoint, as the training
// driver leaves it.
func seedCheckpoint(t *testing.T, db *database.DB, n int) (runID, artifact string) {
	t.Helper()
	runID, artifact = fmt.Sprintf("%032x", n), hexDigest(1000+n)
	err := write(t, db, func(q database.Queries) error {
		if _, err := q.Exec(t.Context(), `
			INSERT INTO run_orders (id, request_key, plan_digest, plan, project, phase, deadline, finished_at)
			VALUES ($1, $2, $3, '{}', 'p', 'artifact_ready', now() + interval '1 hour', now())`,
			runID, "key-"+runID, hexDigest(n)); err != nil {
			return err
		}
		_, err := q.Exec(t.Context(), `
			INSERT INTO run_checkpoints (run_id, artifact_sha256, adapter_sha256, kind, files)
			VALUES ($1, $2, $3, 'lora', '{}')`, runID, artifact, hexDigest(2000+n))
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	return runID, artifact
}

const reply = `{"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"%s"}}],"usage":{"prompt_tokens":5,"completion_tokens":3}}`

// scored runs the real evaluation loop over total cases: the first right are
// answered correctly, the next wrong are answered wrongly and the last failed
// get no answer.
func scored(t *testing.T, bar float64, right, wrong, failed int) Report {
	t.Helper()
	total := right + wrong + failed
	cases := make([]Case, total)
	for i := range cases {
		cases[i] = Case{ID: fmt.Sprint("c", i), Input: fmt.Sprint("prompt ", i), Expected: "yes"}
	}
	complete := func(_ context.Context, group []Request) ([][]byte, error) {
		out := make([][]byte, len(group))
		for i, r := range group {
			var n int
			fmt.Sscanf(r.Messages[0].Content, "prompt %d", &n)
			switch {
			case n < right:
				out[i] = fmt.Appendf(nil, reply, "yes")
			case n < right+wrong:
				out[i] = fmt.Appendf(nil, reply, "no")
			default:
				return nil, context.DeadlineExceeded
			}
		}
		return out, nil
	}
	p := Params{Model: "m", Metric: ExactMatch, MinScore: bar, MaxSamples: 100, MaxTokens: 256, RequestTimeoutSeconds: 60, BatchSize: 1}
	rep, err := Evaluate(t.Context(), p, cases, testSHA, complete)
	if err != nil {
		t.Fatal(err)
	}
	return rep
}

func pass(t *testing.T) Report { return scored(t, rules.MinScore, 10, 0, 0) }
func fail(t *testing.T) Report { return scored(t, rules.MinScore, 5, 5, 0) }

func record(t *testing.T, db *database.DB, run, key string, rep Report) (e Evaluation, created bool, err error) {
	t.Helper()
	err = write(t, db, func(q database.Queries) (err error) {
		e, created, err = Record(t.Context(), q, run, key, rules, rep, "tester")
		return err
	})
	return
}

func promote(t *testing.T, db *database.DB, run, evaluation string) (p Promotion, created bool, err error) {
	t.Helper()
	err = write(t, db, func(q database.Queries) (err error) {
		p, created, err = Promote(t.Context(), q, run, evaluation, rules, "tester")
		return err
	})
	return
}

func status(t *testing.T, db *database.DB, run string) Status {
	t.Helper()
	var s Status
	err := db.Read(t.Context(), schema, func(q database.Queries) (err error) {
		s, err = StatusOf(t.Context(), q, run)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	return s
}

// code is the SQLSTATE of a database error.
func code(err error) string {
	var e *pgconn.PgError
	if errors.As(err, &e) {
		return e.Code
	}
	return ""
}

// refused requires a statement to fail with an integrity error (class 23).
func refused(t *testing.T, db *database.DB, what, sql string, args ...any) {
	t.Helper()
	err := write(t, db, func(q database.Queries) error {
		_, err := q.Exec(t.Context(), sql, args...)
		return err
	})
	if err == nil {
		t.Fatalf("%s: the database accepted it", what)
	}
	if c := code(err); !strings.HasPrefix(c, "23") {
		t.Fatalf("%s: error %v (code %q) is not an integrity error", what, err, c)
	}
}

func TestPassingEvaluationPromotesTheCheckpoint(t *testing.T) {
	db := newDB(t)
	run, artifact := seedCheckpoint(t, db, 1)
	if s := status(t, db, run); s.Latest != nil || s.Promotion != nil || s.Evaluated != 0 || s.Releasable() {
		t.Fatalf("a fresh checkpoint must not be releasable: %+v", s)
	}
	rep := pass(t)
	e, created, err := record(t, db, run, "k1", rep)
	if err != nil || !created {
		t.Fatalf("record: created=%v err=%v", created, err)
	}
	if e.ArtifactSHA256 != artifact || !e.Report.GatePassed {
		t.Fatalf("recorded %+v", e)
	}
	// What was recorded reads back whole: usage and runtime are not lost on
	// the way in or out of the database.
	if rep.Tokens.Prompt != 50 || rep.Tokens.Completion != 30 {
		t.Fatalf("the evaluation counted %+v tokens", rep.Tokens)
	}
	if got, want := withoutRaw(e.Report), withoutRaw(rep); !reflect.DeepEqual(got, want) {
		t.Fatalf("recorded report %+v, evaluated %+v", got, want)
	}
	if s := status(t, db, run); s.Latest == nil || !reflect.DeepEqual(withoutRaw(s.Latest.Report), withoutRaw(rep)) {
		t.Fatalf("looked-up report %+v, evaluated %+v", s.Latest, rep)
	}
	// The same key and report is the same evaluation.
	again, created, err := record(t, db, run, "k1", rep)
	if err != nil || created || again.ID != e.ID || again.Seq != e.Seq {
		t.Fatalf("retry: %+v created=%v err=%v", again, created, err)
	}
	if s := status(t, db, run); s.Evaluated != 1 || s.Releasable() {
		t.Fatalf("recorded but not promoted must not be releasable: %+v", s)
	}
	p, created, err := promote(t, db, run, e.ID)
	if err != nil || !created || p.EvaluationID != e.ID || p.ArtifactSHA256 != artifact {
		t.Fatalf("promote: %+v created=%v err=%v", p, created, err)
	}
	p2, created, err := promote(t, db, run, e.ID)
	if err != nil || created || p2.PromotedAt != p.PromotedAt {
		t.Fatalf("promote again: %+v created=%v err=%v", p2, created, err)
	}
	if s := status(t, db, run); !s.Releasable() || s.Promotion == nil || s.Latest.ID != e.ID {
		t.Fatalf("status %+v", s)
	}
}

func TestFailedEvaluationCannotPromote(t *testing.T) {
	for name, rep := range map[string]func(*testing.T) Report{
		"below the bar":              fail,
		"one wrong answer is enough": func(t *testing.T) Report { return scored(t, 1, 9, 1, 0) },
		// A high score does not excuse a request that never got an answer.
		"an unanswered case": func(t *testing.T) Report { return scored(t, 0.5, 9, 0, 1) },
	} {
		t.Run(name, func(t *testing.T) {
			db := newDB(t)
			run, _ := seedCheckpoint(t, db, 1)
			r := rep(t)
			if r.GatePassed {
				t.Fatal("test setup: the report must fail its gate")
			}
			r2 := Rules{TestSHA256: testSHA, Metric: ExactMatch, MinScore: r.MinScore}
			var e Evaluation
			err := write(t, db, func(q database.Queries) (err error) {
				e, _, err = Record(t.Context(), q, run, "k", r2, r, "tester")
				return err
			})
			if err != nil {
				t.Fatalf("a failing report is evidence and must be recorded: %v", err)
			}
			err = write(t, db, func(q database.Queries) error {
				_, _, err := Promote(t.Context(), q, run, e.ID, r2, "tester")
				return err
			})
			if !errors.Is(err, ErrFailedEvaluation) {
				t.Fatalf("promote = %v, want ErrFailedEvaluation", err)
			}
			s := status(t, db, run)
			if s.Promotion != nil || s.Releasable() || s.Latest == nil || s.Latest.Report.GatePassed {
				t.Fatalf("status %+v", s)
			}
			// Bypassing Go does not help: the database has no way to cite it.
			refused(t, db, "promotion citing a failed evaluation",
				`INSERT INTO checkpoint_promotions (run_id, artifact_sha256, evaluation_id, promoted_by)
				 SELECT run_id, artifact_sha256, id, 'script' FROM checkpoint_evaluations WHERE id = $1`, e.ID)
			refused(t, db, "promotion that claims the gate passed on a failed evaluation",
				`INSERT INTO checkpoint_promotions (run_id, artifact_sha256, evaluation_id, gate_passed, promoted_by)
				 SELECT run_id, artifact_sha256, id, false, 'script' FROM checkpoint_evaluations WHERE id = $1`, e.ID)
		})
	}
}

func TestPromotionNeedsAnEvaluationOfThatCheckpoint(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	other, _ := seedCheckpoint(t, db, 2)
	e, _, err := record(t, db, other, "k", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := promote(t, db, run, e.ID); !errors.Is(err, ErrNoEvaluation) {
		t.Fatalf("another checkpoint's evaluation: %v", err)
	}
	if _, _, err := promote(t, db, run, hexDigest(99)[:32]); !errors.Is(err, ErrNoEvaluation) {
		t.Fatalf("unknown evaluation: %v", err)
	}
	if _, _, err := promote(t, db, "00000000000000000000000000000099", e.ID); !errors.Is(err, ErrNoCheckpoint) {
		t.Fatalf("unknown checkpoint: %v", err)
	}
	refused(t, db, "promotion of one checkpoint on another's evaluation",
		`INSERT INTO checkpoint_promotions (run_id, artifact_sha256, evaluation_id, promoted_by)
		 SELECT $1, artifact_sha256, $2, 'script' FROM run_checkpoints WHERE run_id = $1`, run, e.ID)
	if s := status(t, db, run); s.Promotion != nil {
		t.Fatalf("status %+v", s)
	}
}

func TestOnlyTheNewestEvaluationPromotes(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	first, _, err := record(t, db, run, "k1", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	second, _, err := record(t, db, run, "k2", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	if second.Seq <= first.Seq {
		t.Fatalf("admission order: %d then %d", first.Seq, second.Seq)
	}
	if _, _, err := promote(t, db, run, first.ID); !errors.Is(err, ErrSuperseded) {
		t.Fatalf("an older pass: %v", err)
	}
	refused(t, db, "promotion on a superseded evaluation",
		`INSERT INTO checkpoint_promotions (run_id, artifact_sha256, evaluation_id, promoted_by)
		 SELECT run_id, artifact_sha256, id, 'script' FROM checkpoint_evaluations WHERE id = $1`, first.ID)
	if _, _, err := promote(t, db, run, second.ID); err != nil {
		t.Fatal(err)
	}
}

func TestALaterFailureWithdrawsAPromotion(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	good, _, err := record(t, db, run, "k1", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := promote(t, db, run, good.ID); err != nil {
		t.Fatal(err)
	}
	if !status(t, db, run).Releasable() {
		t.Fatal("promoted checkpoint must be releasable")
	}
	bad, _, err := record(t, db, run, "k2", fail(t))
	if err != nil {
		t.Fatal(err)
	}
	s := status(t, db, run)
	if s.Releasable() || s.Latest.ID != bad.ID || s.Promotion == nil {
		t.Fatalf("a failure after the promotion must make it unreleasable: %+v", s)
	}
	// A later pass does not quietly restore it, and nothing re-promotes it.
	later, _, err := record(t, db, run, "k3", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := promote(t, db, run, later.ID); !errors.Is(err, ErrAlreadyPromoted) {
		t.Fatalf("re-promotion: %v", err)
	}
	if status(t, db, run).Releasable() {
		t.Fatal("a withdrawn promotion stays withdrawn")
	}
}

func TestEvaluationsFollowTheFrozenRules(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	other := func(f func(*Report)) Report {
		r := pass(t)
		f(&r)
		return r
	}
	for name, rep := range map[string]Report{
		"another test file": other(func(r *Report) { r.DatasetSHA256 = hexDigest(5) }),
		"another metric":    other(func(r *Report) { r.Metric = Contains }),
		"a lower bar": func() Report {
			return scored(t, 0.1, 5, 5, 0) // passes a bar of 0.1, not the frozen 0.9
		}(),
		"a verdict the counts do not give": other(func(r *Report) {
			r.Passed, r.Score, r.GatePassed = 5, 0.5, true
		}),
		"a verdict forged over a failure": other(func(r *Report) { r.Errors, r.GatePassed = 1, true }),
	} {
		if _, _, err := record(t, db, run, "k-"+name, rep); !errors.Is(err, ErrRules) {
			t.Fatalf("%s: %v", name, err)
		}
	}
	if s := status(t, db, run); s.Evaluated != 0 {
		t.Fatalf("nothing should have been recorded: %+v", s)
	}
	// A recorded pass is promoted only under the same rules.
	e, _, err := record(t, db, run, "k", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	stricter := rules
	stricter.MinScore = 0.95
	err = write(t, db, func(q database.Queries) error {
		_, _, err := Promote(t.Context(), q, run, e.ID, stricter, "tester")
		return err
	})
	if !errors.Is(err, ErrRules) {
		t.Fatalf("promote under other rules: %v", err)
	}
}

func TestARequestKeyNamesOneReport(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	if _, _, err := record(t, db, run, "k", pass(t)); err != nil {
		t.Fatal(err)
	}
	if _, _, err := record(t, db, run, "k", fail(t)); !errors.Is(err, ErrKeyReused) {
		t.Fatalf("same key, different report: %v", err)
	}
	if _, _, err := record(t, db, run, "", pass(t)); err == nil {
		t.Fatal("an empty key must be refused")
	}
	if _, _, err := record(t, db, "00000000000000000000000000000099", "k", pass(t)); !errors.Is(err, ErrNoCheckpoint) {
		t.Fatalf("unknown checkpoint: %v", err)
	}
	if _, err := func() (Status, error) {
		var s Status
		err := db.Read(t.Context(), schema, func(q database.Queries) (err error) {
			s, err = StatusOf(t.Context(), q, "00000000000000000000000000000099")
			return err
		})
		return s, err
	}(); !errors.Is(err, ErrNoCheckpoint) {
		t.Fatalf("status of an unknown checkpoint: %v", err)
	}
}

func TestTheDatabaseRefusesEvaluationsThatContradictThemselves(t *testing.T) {
	db := newDB(t)
	run, artifact := seedCheckpoint(t, db, 1)
	insert := `INSERT INTO checkpoint_evaluations
		(id, run_id, artifact_sha256, request_key, test_sha256, metric, total, passed, errors, min_score, gate_passed, report, report_digest, recorded_by)
		VALUES ($1, $2, $3, $4, $5, 'exact_match', 10, $6, $7, 0.9, $8, '{}', $9, 'script')`
	id := func(n int) string { return fmt.Sprintf("%032x", n) }
	refused(t, db, "a pass under the bar", insert, id(1), run, artifact, "a", testSHA, 5, 0, true, hexDigest(1))
	refused(t, db, "a pass with an error", insert, id(2), run, artifact, "b", testSHA, 9, 1, true, hexDigest(2))
	refused(t, db, "a failure over the bar", insert, id(3), run, artifact, "c", testSHA, 10, 0, false, hexDigest(3))
	refused(t, db, "another artifact", insert, id(4), run, hexDigest(7), "d", testSHA, 10, 0, true, hexDigest(4))
	refused(t, db, "no checkpoint", insert, id(5), id(77), artifact, "e", testSHA, 10, 0, true, hexDigest(5))
	// The honest row is accepted, so the refusals above were about the rows.
	err := write(t, db, func(q database.Queries) error {
		_, err := q.Exec(t.Context(), insert, id(6), run, artifact, "f", testSHA, 10, 0, true, hexDigest(6))
		return err
	})
	if err != nil {
		t.Fatalf("a consistent row: %v", err)
	}
}

func TestReleaseRecordsAreFinal(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	e, _, err := record(t, db, run, "k", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := promote(t, db, run, e.ID); err != nil {
		t.Fatal(err)
	}
	refused(t, db, "editing an evaluation", `UPDATE checkpoint_evaluations SET gate_passed = gate_passed`)
	refused(t, db, "deleting an evaluation", `DELETE FROM checkpoint_evaluations`)
	refused(t, db, "editing a promotion", `UPDATE checkpoint_promotions SET promoted_by = 'x'`)
	refused(t, db, "withdrawing a promotion in place", `DELETE FROM checkpoint_promotions`)
	refused(t, db, "editing the checkpoint", `UPDATE run_checkpoints SET artifact_sha256 = $1`, hexDigest(9))
}

func TestConcurrentPromotionsMakeOnePromotion(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	e, _, err := record(t, db, run, "k", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	var created atomic.Int32
	var wg sync.WaitGroup
	errs := make(chan error, 8)
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			err := db.Write(context.Background(), schema, func(q database.Queries) error {
				_, c, err := Promote(context.Background(), q, run, e.ID, rules, "tester")
				if c {
					created.Add(1)
				}
				return err
			})
			errs <- err
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
	if created.Load() != 1 {
		t.Fatalf("%d promotions created, want 1", created.Load())
	}
}

// A failing evaluation recorded at the same moment as a promotion cannot leave
// a releasable checkpoint whose newest evaluation failed.
func TestAFailureRacingAPromotionNeverLeavesAReleaseOnAFailure(t *testing.T) {
	for i := range 6 {
		db := newDB(t)
		run, _ := seedCheckpoint(t, db, 1)
		good, _, err := record(t, db, run, "k1", pass(t))
		if err != nil {
			t.Fatal(err)
		}
		bad := fail(t)
		var wg sync.WaitGroup
		wg.Add(2)
		go func() {
			defer wg.Done()
			db.Write(context.Background(), schema, func(q database.Queries) error {
				_, _, err := Promote(context.Background(), q, run, good.ID, rules, "tester")
				return err
			})
		}()
		go func() {
			defer wg.Done()
			db.Write(context.Background(), schema, func(q database.Queries) error {
				_, _, err := Record(context.Background(), q, run, "k2", rules, bad, "tester")
				return err
			})
		}()
		wg.Wait()
		s := status(t, db, run)
		if s.Releasable() {
			t.Fatalf("round %d: releasable with newest evaluation %+v", i, s.Latest)
		}
		if s.Latest == nil || s.Latest.Report.GatePassed {
			t.Fatalf("round %d: the failure must be the newest evaluation: %+v", i, s)
		}
	}
}

func withoutRaw(r Report) Report {
	r.Raw = nil
	return r
}

func TestOriginalIsThePromotedEvaluationOtherwiseTheFirst(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	original := func() *Evaluation {
		t.Helper()
		var e *Evaluation
		if err := write(t, db, func(q database.Queries) (err error) { e, err = Original(t.Context(), q, run); return }); err != nil {
			t.Fatal(err)
		}
		return e
	}
	if original() != nil {
		t.Fatal("an unscored checkpoint has no original evaluation")
	}
	first, _, err := record(t, db, run, "a", fail(t))
	if err != nil {
		t.Fatal(err)
	}
	second, _, err := record(t, db, run, "b", pass(t))
	if err != nil {
		t.Fatal(err)
	}
	if got := original(); got == nil || got.ID != first.ID {
		t.Fatalf("before promotion the first evaluation is the original, got %+v", got)
	}
	if _, _, err := promote(t, db, run, second.ID); err != nil {
		t.Fatal(err)
	}
	if got := original(); got == nil || got.ID != second.ID {
		t.Fatalf("the promoted evaluation is the original, got %+v", got)
	}
	if _, _, err := record(t, db, run, "c", fail(t)); err != nil {
		t.Fatal(err)
	}
	if got := original(); got == nil || got.ID != second.ID {
		t.Fatalf("a newer evaluation must not replace the original, got %+v", got)
	}
}
