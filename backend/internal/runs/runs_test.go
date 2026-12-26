package runs

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
)

func TestPlanChecks(t *testing.T) {
	good := plan(compute.Local, 5, "1.50")
	if micro, err := good.Check(); err != nil || micro != 1_500_000 {
		t.Fatalf("a valid plan holds 1.50 USD: %d, %v", micro, err)
	}
	for name, edit := range map[string]func(*Plan){
		"no project":  func(p *Plan) { p.Project = "" },
		"bad target":  func(p *Plan) { p.Target = "mainframe" },
		"zero money":  func(p *Plan) { p.MaxTrainingUSD = "0" },
		"huge money":  func(p *Plan) { p.MaxTrainingUSD = "1000001" },
		"money text":  func(p *Plan) { p.MaxTrainingUSD = "lots" },
		"negative":    func(p *Plan) { p.MaxTrainingUSD = "-1" },
		"no deadline": func(p *Plan) { p.DeadlineSeconds = 0 },
		"long run":    func(p *Plan) { p.DeadlineSeconds = 8 * 24 * 3600 },
		"no binding":  func(p *Plan) { p.Binding = nil },
		"bad digest": func(p *Plan) {
			p.Binding = []byte(`{"method":"sft","dataset_sha256":"x","base_model_sha256":"y","max_steps":1}`)
		},
		"no steps":     func(p *Plan) { p.Binding = []byte(good.bindingWith("max_steps", "0")) },
		"spec array":   func(p *Plan) { p.Resource.Spec = []byte(`[]`) },
		"no kind":      func(p *Plan) { p.Resource.Kind = "" },
		"control char": func(p *Plan) { p.Profile = "a\nb" },
	} {
		p := good
		edit(&p)
		if _, err := p.Check(); err == nil {
			t.Errorf("%s: the plan was accepted", name)
		}
	}
}

func (p Plan) bindingWith(key, value string) string {
	return `{"method":"sft","dataset_sha256":"` + sha([]byte("dataset")) + `","base_model_sha256":"` + sha([]byte("base")) + `","` + key + `":` + value + `}`
}

func TestAdmitHoldsOnceAndIsRepeatable(t *testing.T) {
	r := newRig(t)
	p := plan(compute.Local, 5, "2.50")

	first, created, err := r.o.Admit(t.Context(), Request{Key: "req-1", Plan: p})
	if err != nil || !created || first.Phase != Queued {
		t.Fatalf("first admit: %+v created=%v err=%v", first, created, err)
	}
	h := r.hold(first.ID)
	if h.Reserved != 2_500_000 || h.Held != 2_500_000 || h.Charge != nil || h.Revision != 0 {
		t.Fatalf("the plan's cap is held in full: %+v", h)
	}
	if n := r.events(first.ID, "submitted"); n != 1 {
		t.Fatalf("one submitted event, got %d", n)
	}

	// The same request again, from a client that lost the reply, is the same run.
	again, created, err := r.o.Admit(t.Context(), Request{Key: "req-1", Plan: p})
	if err != nil || created || again.ID != first.ID {
		t.Fatalf("repeat admit: %+v created=%v err=%v", again, created, err)
	}
	if n := r.count(`SELECT count(*) FROM managed_compute_holds`); n != 1 {
		t.Fatalf("a repeated request holds nothing more: %d holds", n)
	}
	if n := r.count(`SELECT count(*) FROM jobs WHERE kind=$1`, JobDrive); n != 1 {
		t.Fatalf("one driver job, got %d", n)
	}

	// Another plan under the same key is a mistake, not a second run.
	other := plan(compute.Local, 6, "2.50")
	if _, _, err := r.o.Admit(t.Context(), Request{Key: "req-1", Plan: other}); !errors.Is(err, ErrKeyReused) {
		t.Fatalf("a changed plan under a used key must be refused: %v", err)
	}
	if n := r.count(`SELECT count(*) FROM run_orders`); n != 1 {
		t.Fatalf("%d runs", n)
	}
}

func TestAdmissionHoldsCountAgainstTheProjectCap(t *testing.T) {
	r := newRig(t)
	r.setPolicy("100", "10")

	a := r.admit("a", plan(compute.Local, 3, "6"))
	_, _, err := r.o.Admit(t.Context(), Request{Key: "b", Plan: plan(compute.Local, 3, "6")})
	var exceeded *budget.BudgetExceeded
	if !errors.As(err, &exceeded) {
		t.Fatalf("a second 6 USD hold under a 10 USD project cap must be refused: %v", err)
	}
	if n := r.count(`SELECT count(*) FROM run_orders`); n != 1 {
		t.Fatalf("a refused request leaves nothing behind: %d runs", n)
	}
	if n := r.count(`SELECT count(*) FROM managed_compute_holds`); n != 1 {
		t.Fatalf("a refused request holds nothing: %d holds", n)
	}

	// The first run finishes at no cost, which frees its hold for the next.
	r.runner("w1")
	r.waitFor(a.ID, ArtifactReady)
	if _, _, err := r.o.Admit(t.Context(), Request{Key: "c", Plan: plan(compute.Local, 3, "6")}); err != nil {
		t.Fatalf("the cap is free again: %v", err)
	}
}

func TestCPURunPublishesACheckpoint(t *testing.T) {
	r := newRig(t)
	r.runner("w1")
	ord := r.admit("run-1", plan(compute.Local, 25, "1"))
	done := r.waitFor(ord.ID, ArtifactReady)

	if r.w.startCount(ord.ID) != 1 {
		t.Fatalf("one worker was started, got %d", r.w.startCount(ord.ID))
	}
	var artifact, adapter, kind string
	var files []byte
	err := r.db.Read(t.Context(), "home", func(q database.Queries) error {
		return q.QueryRow(t.Context(), `SELECT artifact_sha256, adapter_sha256, kind, files FROM run_checkpoints WHERE run_id=$1`, ord.ID).
			Scan(&artifact, &adapter, &kind, &files)
	})
	if err != nil {
		t.Fatal(err)
	}
	got, err := FolderVerifier{Root: r.w.root}.Verify(t.Context(), done)
	if err != nil || got.SHA256 != artifact || got.AdapterSHA256 != adapter || kind != "causal-lm" {
		t.Fatalf("the registered checkpoint is the verified artifact: %+v vs %s %s %s (%v)", got, artifact, adapter, kind, err)
	}
	if got.Files[adapterWeights].Bytes == 0 || got.Files[adapterConfig].SHA256 == "" {
		t.Fatalf("the adapter files are listed with their digests: %+v", got.Files)
	}

	// The worker's CPU time cost nothing, so the hold became a zero charge, once.
	h := r.hold(ord.ID)
	if h.Held != 0 || h.Charge == nil || *h.Charge != 0 || h.Revision != 1 {
		t.Fatalf("the hold is settled exactly once: %+v", h)
	}
	if n := r.events(ord.ID, "charge_reconciled"); n != 1 {
		t.Fatalf("one charge event, got %d", n)
	}
	if n := r.events(ord.ID, "checkpoint_registered"); n != 1 {
		t.Fatalf("one checkpoint event, got %d", n)
	}
	if n := r.count(`SELECT count(*) FROM compute_operations WHERE run_id=$1 AND state<>'removed'`, ord.ID); n != 0 {
		t.Fatalf("every provider resource is confirmed gone, %d remain", n)
	}
	if done.Progress == nil || done.Progress.Total != 25 {
		t.Fatalf("progress was recorded while training: %+v", done.Progress)
	}
	if n := r.count(`SELECT count(*) FROM jobs WHERE kind=$1 AND state='succeeded'`, JobDrive); n != 1 {
		t.Fatalf("the drive job finished, got %d", n)
	}
}

// The scenario of the issue: the operator dies right after the provider
// accepted the job. Another worker finishes the run. Nothing is submitted or
// charged a second time, and the dead worker cannot change anything when it
// comes back.
func TestCrashAfterSubmissionDoesNotResubmitOrChargeTwice(t *testing.T) {
	for _, target := range []compute.Target{compute.Local, compute.SageMaker} {
		for _, crashAt := range []string{"after_submit", "before_finalize"} {
			t.Run(string(target)+"/"+crashAt, func(t *testing.T) {
				r := newRig(t)
				r.w.usage = &compute.Usage{Instance: "ml.c5.xlarge", Seconds: 12}
				ctx := t.Context()
				ord := r.admit("crash", plan(target, 15, "3"))

				crash := errors.New("operator killed")
				r.o.Fault = func(point string) error {
					if point == crashAt {
						return crash
					}
					return nil
				}
				a, err := r.jobs.Claim(ctx, "A", []string{JobDrive}, time.Minute)
				if err != nil || a == nil {
					t.Fatalf("claim: %v %v", a, err)
				}
				if _, err := r.o.drive(ctx, *a); !errors.Is(err, crash) {
					t.Fatalf("worker A should die at %s: %v", crashAt, err)
				}
				if r.w.startCount(ord.ID) != 1 {
					t.Fatalf("the provider accepted the job once: %d", r.w.startCount(ord.ID))
				}
				// A is gone; nobody told the job. Its lease runs out.
				expire(t, r, a.JobID)

				r.o.Fault = nil
				b, err := r.jobs.Claim(ctx, "B", []string{JobDrive}, time.Minute)
				if err != nil || b == nil || b.Generation <= a.Generation {
					t.Fatalf("B takes the job over: %+v %v", b, err)
				}
				out, err := r.o.drive(ctx, *b)
				if err != nil {
					t.Fatal(err)
				}
				if err := r.jobs.Complete(ctx, *b, out.Result, out.Commit); err != nil {
					t.Fatal(err)
				}

				done := r.waitFor(ord.ID, ArtifactReady)
				if n := r.w.startCount(ord.ID); n != 1 {
					t.Fatalf("the job was submitted %d times; it must be once", n)
				}
				if n := r.count(`SELECT count(*) FROM managed_compute_holds WHERE run_id=$1`, ord.ID); n != 1 {
					t.Fatalf("%d holds", n)
				}
				if n := r.events(ord.ID, "submitted"); n != 1 {
					t.Fatalf("%d submitted events", n)
				}
				h := r.hold(ord.ID)
				if target == compute.Local {
					if h.Held != 0 || h.Charge == nil || *h.Charge != 0 || h.Revision != 1 || r.events(ord.ID, "charge_reconciled") != 1 {
						t.Fatalf("a local run is charged once, at nothing: %+v", h)
					}
				} else if h.Held != 3_000_000 || h.Charge != nil || h.Revision != 0 || r.events(ord.ID, "charge_reconciled") != 0 {
					t.Fatalf("a cloud run keeps its hold until there is billing evidence: %+v", h)
				}
				if r.count(`SELECT count(*) FROM run_checkpoints WHERE run_id=$1`, ord.ID) != 1 {
					t.Fatal("one checkpoint")
				}

				// A wakes up. Every way it has to write is refused.
				if _, err := r.o.transition(ctx, *a, done, Failed, nil, ""); !errors.Is(err, jobs.ErrStaleClaim) {
					t.Fatalf("a stale worker's transition: %v", err)
				}
				if err := r.jobs.Complete(ctx, *a, nil, func(ctx context.Context, q database.Queries) error {
					return publish(ctx, q, done, Artifact{SHA256: sha([]byte("x")), AdapterSHA256: sha([]byte("y")), Kind: "causal-lm"}, 0)
				}); !errors.Is(err, jobs.ErrStaleClaim) {
					t.Fatalf("a stale worker's commit: %v", err)
				}
				if n := r.events(ord.ID, "charge_reconciled"); n > 1 {
					t.Fatalf("%d charges", n)
				}
				if r.w.startCount(ord.ID) != 1 || r.count(`SELECT count(*) FROM run_checkpoints WHERE run_id=$1`, ord.ID) != 1 {
					t.Fatal("the late worker changed something")
				}
			})
		}
	}
}

func expire(t *testing.T, r *rig, jobID string) {
	t.Helper()
	err := r.db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `UPDATE jobs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id=$1`, jobID)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
}

// A create whose reply is lost is the case the journal exists for. The run
// must still finish on the one worker that was started.
func TestLostCreateReplyIsNotRepeated(t *testing.T) {
	r := newRig(t)
	r.w.loseReply = true
	r.runner("w1")
	ord := r.admit("lost-reply", plan(compute.Local, 10, "1"))
	r.waitFor(ord.ID, ArtifactReady)
	if n := r.w.startCount(ord.ID); n != 1 {
		t.Fatalf("started %d workers after one lost reply", n)
	}
}

func TestCancelBeforeSubmissionReleasesTheHoldWithoutTouchingTheProvider(t *testing.T) {
	for _, target := range []compute.Target{compute.Local, compute.SageMaker} {
		t.Run(string(target), func(t *testing.T) {
			r := newRig(t)
			ord := r.admit("early-cancel", plan(target, 10, "4"))
			canceled, err := r.o.Cancel(t.Context(), ord.ID, "No longer needed", "oscar")
			if err != nil || canceled.StopRequestedAt == nil {
				t.Fatalf("cancel: %+v %v", canceled, err)
			}
			// Asking again changes nothing.
			again, err := r.o.Cancel(t.Context(), ord.ID, "Different words", "oscar")
			if err != nil || again.Revision != canceled.Revision || again.StopReason != "No longer needed" {
				t.Fatalf("a second cancel: %+v %v", again, err)
			}
			r.runner("w1")
			done := r.waitFor(ord.ID, Stopped)
			if r.w.startCount(ord.ID) != 0 {
				t.Fatal("a run canceled before submission must never reach a provider")
			}
			h := r.hold(ord.ID)
			if h.Held != 0 || h.Charge == nil || *h.Charge != 0 || h.Revision != 1 {
				t.Fatalf("nothing was allocated, so nothing is owed: %+v", h)
			}
			if done.StopReason != "No longer needed" {
				t.Fatalf("reason: %q", done.StopReason)
			}
			if r.count(`SELECT count(*) FROM run_checkpoints`) != 0 {
				t.Fatal("a canceled run publishes no checkpoint")
			}
		})
	}
}

func TestCancelDuringTrainingStopsTheWorker(t *testing.T) {
	r := newRig(t)
	r.w.gate = make(chan struct{}) // training never gets to proceed on its own
	r.runner("w1")
	ord := r.admit("mid-cancel", plan(compute.Local, 50, "1"))
	r.waitFor(ord.ID, Training)

	if _, err := r.o.Cancel(t.Context(), ord.ID, "Wrong dataset", "oscar"); err != nil {
		t.Fatal(err)
	}
	done := r.waitFor(ord.ID, Stopped)
	if r.w.phase(ord.ID) == compute.PhaseRunning {
		t.Fatal("the worker was left running")
	}
	if r.count(`SELECT count(*) FROM compute_operations WHERE run_id=$1 AND state<>'removed'`, ord.ID) != 0 {
		t.Fatal("cleanup was not confirmed")
	}
	if h := r.hold(ord.ID); h.Held != 0 || h.Charge == nil || h.Revision != 1 {
		t.Fatalf("a local worker is stopped at no cost, once: %+v", h)
	}
	if r.count(`SELECT count(*) FROM run_checkpoints`) != 0 {
		t.Fatal("a canceled run publishes no checkpoint")
	}
	if done.StopFinal != Stopped {
		t.Fatalf("final phase %s", done.StopFinal)
	}
}

// A cloud run that ran keeps its hold until an invoice settles it, and that
// settlement happens once.
func TestCloudRunKeepsItsHoldUntilReconciled(t *testing.T) {
	r := newRig(t)
	r.w.usage = &compute.Usage{Instance: "ml.g5.xlarge", Seconds: 90}
	r.runner("w1")
	ord := r.admit("cloud", plan(compute.SageMaker, 12, "5"))
	r.waitFor(ord.ID, ArtifactReady)

	h := r.hold(ord.ID)
	if h.Held != 5_000_000 || h.Charge != nil {
		t.Fatalf("usage is not an invoice; the hold stays: %+v", h)
	}
	done, _ := r.o.Get(t.Context(), ord.ID)
	if string(done.Result) == "" || !contains(string(done.Result), pendingBilling) || !contains(string(done.Result), "ml.g5.xlarge") {
		t.Fatalf("the run records that a charge is pending and what the provider reported: %s", done.Result)
	}

	if err := r.o.Reconcile(t.Context(), ord.ID, 1_250_000, "invoice INV-77", "billing"); err != nil {
		t.Fatal(err)
	}
	h = r.hold(ord.ID)
	if h.Held != 0 || h.Charge == nil || *h.Charge != 1_250_000 || h.Revision != 1 {
		t.Fatalf("settled at the invoice: %+v", h)
	}
	if err := r.o.Reconcile(t.Context(), ord.ID, 1_250_000, "invoice INV-77", "billing"); !errors.Is(err, ErrSettled) {
		t.Fatalf("a second settlement must be refused: %v", err)
	}
	if err := r.o.Reconcile(t.Context(), ord.ID, 9, "another invoice", "billing"); !errors.Is(err, ErrSettled) {
		t.Fatalf("a different amount cannot settle it again: %v", err)
	}
	if n := r.events(ord.ID, "charge_reconciled"); n != 1 {
		t.Fatalf("%d charge events", n)
	}
}

func contains(s, sub string) bool {
	return len(sub) == 0 || (len(s) >= len(sub) && indexOf(s, sub) >= 0)
}

func indexOf(s, sub string) int {
	for i := 0; i+len(sub) <= len(s); i++ {
		if s[i:i+len(sub)] == sub {
			return i
		}
	}
	return -1
}

func TestReconcileNeedsAFinishedRun(t *testing.T) {
	r := newRig(t)
	ord := r.admit("unfinished", plan(compute.SageMaker, 5, "2"))
	if err := r.o.Reconcile(t.Context(), ord.ID, 100, "invoice", "billing"); !errors.Is(err, ErrNotSettleable) {
		t.Fatalf("a run that has not ended cannot be charged: %v", err)
	}
	if err := r.o.Reconcile(t.Context(), "00000000000000000000000000000000", 1, "invoice", "billing"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("unknown run: %v", err)
	}
	if h := r.hold(ord.ID); h.Held != 2_000_000 || h.Charge != nil {
		t.Fatalf("%+v", h)
	}
}

func TestTrainingThatFailsPublishesNothing(t *testing.T) {
	r := newRig(t)
	r.w.fail = true
	r.runner("w1")
	ord := r.admit("fails", plan(compute.Local, 6, "1"))
	done := r.waitFor(ord.ID, Failed)
	if done.StopReason != "Training ended without a successful job receipt" {
		t.Fatalf("reason: %q", done.StopReason)
	}
	if r.count(`SELECT count(*) FROM run_checkpoints`) != 0 {
		t.Fatal("a failed run must not appear as a checkpoint")
	}
	if h := r.hold(ord.ID); h.Held != 0 || h.Charge == nil {
		t.Fatalf("%+v", h)
	}
}

func TestTamperedArtifactIsNeverRegistered(t *testing.T) {
	r := newRig(t)
	r.w.tamper = true
	r.runner("w1")
	ord := r.admit("tamper", plan(compute.Local, 6, "1"))
	done := r.waitFor(ord.ID, Failed)
	if done.StopReason != "Exported adapter files changed" {
		t.Fatalf("reason: %q", done.StopReason)
	}
	if r.count(`SELECT count(*) FROM run_checkpoints`) != 0 {
		t.Fatal("a checkpoint was registered for files that do not match their receipt")
	}
}

func TestReceiptForAnotherPlanIsRefused(t *testing.T) {
	r := newRig(t)
	ord := r.admit("binding", plan(compute.Local, 8, "1"))
	// A worker wrote a valid receipt, for a different step limit than authorized.
	other := plan(compute.Local, 9, "1")
	var spec trainSpec
	if err := json.Unmarshal(other.Resource.Spec, &spec); err != nil {
		t.Fatal(err)
	}
	if err := writeOutput(r.w.root, ord.ID, spec, 1, 1, 0.1, false); err != nil {
		t.Fatal(err)
	}
	if _, err := (FolderVerifier{Root: r.w.root}).Verify(t.Context(), ord); err == nil || err.Error() != "Training artifact does not match the authorized run" {
		t.Fatalf("a receipt bound to another plan must not verify: %v", err)
	}
}

func TestVerifierRefusesUnsafeOutput(t *testing.T) {
	r := newRig(t)
	ord := r.admit("unsafe", plan(compute.Local, 4, "1"))
	var spec trainSpec
	if err := json.Unmarshal(ord.Plan.Resource.Spec, &spec); err != nil {
		t.Fatal(err)
	}
	out := filepath.Join(r.w.root, ord.ID, "output")
	verifier := FolderVerifier{Root: r.w.root}
	refuses := func(want string) {
		t.Helper()
		if _, err := verifier.Verify(t.Context(), ord); err == nil || err.Error() != want {
			t.Fatalf("want %q, got %v", want, err)
		}
	}

	var no refused
	if _, err := verifier.Verify(t.Context(), ord); !errors.As(err, &no) {
		t.Fatalf("missing output is a refusal: %v", err)
	}
	if err := writeOutput(r.w.root, ord.ID, spec, 1, 2, 0.5, false); err != nil {
		t.Fatal(err)
	}
	if _, err := verifier.Verify(t.Context(), ord); err != nil {
		t.Fatalf("a good artifact verifies: %v", err)
	}

	extra := filepath.Join(out, "adapter", "notes.txt")
	if err := os.WriteFile(extra, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	refuses("Use one complete LoRA adapter with safetensors weights")
	_ = os.Remove(extra)

	weights := filepath.Join(out, "adapter", adapterWeights)
	if err := os.Rename(weights, weights+".real"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(weights+".real", weights); err != nil {
		t.Fatal(err)
	}
	if _, err := verifier.Verify(t.Context(), ord); err == nil {
		t.Fatal("a linked weights file must be refused")
	}
	_ = os.Remove(weights)
	_ = os.Rename(weights+".real", weights)

	receipt := filepath.Join(out, receiptFile)
	raw, _ := os.ReadFile(receipt)
	if err := os.WriteFile(receipt, append([]byte(" "), raw...), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := verifier.Verify(t.Context(), ord); err != nil {
		t.Fatalf("whitespace does not change a receipt's identity: %v", err)
	}
	if err := os.WriteFile(receipt, []byte(`{"schema_version":1}`), 0o644); err != nil {
		t.Fatal(err)
	}
	refuses("Invalid training artifact manifest")
}

func TestDeadlineStopsARunThatNeverFinishes(t *testing.T) {
	r := newRig(t)
	r.w.gate = make(chan struct{})
	r.runner("w1")
	p := plan(compute.Local, 50, "1")
	p.DeadlineSeconds = 1
	ord := r.admit("slow", p)
	done := r.waitFor(ord.ID, Failed)
	if done.StopReason != "Training deadline reached" {
		t.Fatalf("reason: %q", done.StopReason)
	}
	if r.w.phase(ord.ID) == compute.PhaseRunning {
		t.Fatal("the worker was left running past its deadline")
	}
}

func TestProviderRefusalFailsTheRunAndReleasesTheHold(t *testing.T) {
	r := newRig(t)
	r.w.refuse = true
	r.runner("w1")
	ord := r.admit("refused", plan(compute.SageMaker, 5, "2"))
	done := r.waitFor(ord.ID, Failed)
	if done.StopReason != compute.ErrInvalid.Error() {
		t.Fatalf("the reason is fixed text, never provider output: %q", done.StopReason)
	}
	h := r.hold(ord.ID)
	if h.Held != 0 || h.Charge == nil || *h.Charge != 0 {
		t.Fatalf("a create the provider refused cost nothing: %+v", h)
	}
}

func TestResumeGivesALostRunANewDriver(t *testing.T) {
	r := newRig(t)
	ord := r.admit("lost-driver", plan(compute.Local, 5, "1"))
	// The only job that would have worked on the run ends without finishing it.
	err := r.db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `UPDATE jobs SET state='failed', finished_at=clock_timestamp(), last_error='attempts spent' WHERE kind=$1`, JobDrive)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	// Admitting again with the same key also revives it, which is what a client's retry does.
	n, err := r.o.Resume(t.Context())
	if err != nil || n != 1 {
		t.Fatalf("resume: %d %v", n, err)
	}
	if n, err := r.o.Resume(t.Context()); err != nil || n != 0 {
		t.Fatalf("a run with a live driver is left alone: %d %v", n, err)
	}
	r.runner("w1")
	r.waitFor(ord.ID, ArtifactReady)
	if r.w.startCount(ord.ID) != 1 {
		t.Fatal("resumed run was submitted more than once")
	}
}

// scripted answers progress with one report after another.
type scripted struct {
	mu      sync.Mutex
	reports []*Progress
}

func (s *scripted) Progress(context.Context, Order) (*Progress, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p := s.reports[0]
	s.reports = s.reports[1:]
	return p, nil
}

func TestProgressOnlyMovesForward(t *testing.T) {
	r := newRig(t)
	ctx := t.Context()
	ord := r.admit("progress", plan(compute.Local, 40, "1"))
	c, err := r.jobs.Claim(ctx, "A", []string{JobDrive}, time.Minute)
	if err != nil || c == nil {
		t.Fatalf("claim: %v %v", c, err)
	}
	// Put the run in training without a worker, to drive recordProgress alone.
	if _, err := r.o.transition(ctx, *c, ord, Staging, nil, ""); err != nil {
		t.Fatal(err)
	}
	ord, _ = r.o.Get(ctx, ord.ID)
	ord, err = r.o.transition(ctx, *c, ord, Training, nil, "")
	if err != nil {
		t.Fatal(err)
	}
	src := &scripted{reports: []*Progress{
		{Stage: "train", Completed: 5, Total: 10},
		{Stage: "train", Completed: 3, Total: 10},  // goes back: ignored
		{Stage: "train", Completed: 12, Total: 10}, // more than the total: ignored
		{Stage: "train", Completed: 0, Total: 0},   // no total: ignored
		nil,                                        // nothing to say
		{Stage: "train", Completed: 7, Total: 10, Message: "step 7"},
	}}
	r.o.Progress = src
	saved := func() *Progress {
		o, err := r.o.Get(ctx, ord.ID)
		if err != nil {
			t.Fatal(err)
		}
		return o.Progress
	}
	stale := ord // what a slow reader still holds: it never sees newer progress
	for i, want := range []int{5, 5, 5, 5, 5, 7} {
		r.o.recordProgress(ctx, *c, stale)
		if got := saved(); got == nil || got.Completed != want {
			t.Fatalf("report %d: saved %+v, want %d", i, got, want)
		}
	}
	// Progress never touches the revision, so it cannot make a transition fail.
	if now, _ := r.o.Get(ctx, ord.ID); now.Revision != ord.Revision {
		t.Fatalf("revision moved from %d to %d", ord.Revision, now.Revision)
	}
	// A worker that lost its claim saves nothing.
	expire(t, r, c.JobID)
	if _, err := r.jobs.Claim(ctx, "B", []string{JobDrive}, time.Minute); err != nil {
		t.Fatal(err)
	}
	r.o.Progress = &scripted{reports: []*Progress{{Stage: "train", Completed: 9, Total: 10}}}
	r.o.recordProgress(ctx, *c, stale)
	if got := saved(); got.Completed != 7 {
		t.Fatalf("a stale claim saved progress: %+v", got)
	}
}

func TestAttentionAndDriverFinishTogether(t *testing.T) {
	r := newRig(t)
	r.w.gate = make(chan struct{})
	ctx := t.Context()
	ord := r.admit("cleanup", plan(compute.SageMaker, 20, "2"))
	c, err := r.jobs.Claim(ctx, "first", []string{JobDrive}, time.Minute)
	if err != nil || c == nil {
		t.Fatalf("claim: %v %v", c, err)
	}
	for _, phase := range []Phase{Staging, Training} {
		if out, err := r.o.step(ctx, *c, ord); err != nil || out != nil {
			t.Fatalf("step to %s: %v %v", phase, out, err)
		}
		ord = r.waitFor(ord.ID, phase)
	}
	r.cloud.set(foreign{cloud{r.w}})
	if _, err := r.o.Cancel(ctx, ord.ID, "Stop", "operator"); err != nil {
		t.Fatal(err)
	}
	out, err := r.o.drive(ctx, *c)
	if err != nil {
		t.Fatal(err)
	}
	// Pause after the provider refused cleanup but before the job completes.
	// Publishing Attention here lets a retry find a driver that is about to exit.
	if current, err := r.o.Get(ctx, ord.ID); err != nil || current.Phase != Stopping {
		t.Fatalf("phase before driver completion: %s, %v", current.Phase, err)
	}
	if err := r.jobs.Complete(ctx, *c, out.Result, out.Commit); err != nil {
		t.Fatal(err)
	}
	r.waitFor(ord.ID, Attention)
	r.cloud.set(cloud{r.w})
	if _, err := r.o.Cancel(ctx, ord.ID, "Stop", "operator"); err != nil {
		t.Fatal(err)
	}
	r.runner("cleanup")
	done := r.waitFor(ord.ID, Stopped)
	if done.DriveEpoch != ord.DriveEpoch+1 || r.w.startCount(ord.ID) != 1 {
		t.Fatalf("expected one replacement driver with no second allocation, epoch %d", done.DriveEpoch)
	}
	if h := r.hold(ord.ID); h.Held != 2_000_000 || h.Charge != nil {
		t.Fatalf("keep the hold pending billing evidence: %+v", h)
	}
}

func TestAttentionWhenAResourceIsNotOurs(t *testing.T) {
	r := newRig(t)
	r.w.gate = make(chan struct{})
	r.runner("w1")
	ord := r.admit("foreign", plan(compute.SageMaker, 20, "2"))
	r.waitFor(ord.ID, Training)
	// Someone replaces the provider resource's identity behind our back.
	r.cloud.set(foreign{cloud{r.w}})
	if _, err := r.o.Cancel(t.Context(), ord.ID, "Stop", "oscar"); err != nil {
		t.Fatal(err)
	}
	r.waitFor(ord.ID, Attention)
	if h := r.hold(ord.ID); h.Held == 0 || h.Charge != nil {
		t.Fatalf("a run that needs a person keeps its hold: %+v", h)
	}

	// A person fixes it and asks again: the run goes back to cleanup.
	r.cloud.set(cloud{r.w})
	if _, err := r.o.Cancel(t.Context(), ord.ID, "Stop", "oscar"); err != nil {
		t.Fatal(err)
	}
	r.waitFor(ord.ID, Stopped)
}

// foreign reports every resource as owned by someone else.
type foreign struct{ cloud }

func (foreign) Remove(context.Context, compute.Contract, compute.Receipt) (bool, error) {
	return false, compute.ErrOwnership
}
