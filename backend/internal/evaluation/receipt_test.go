package evaluation

import (
	"errors"
	"strings"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

func TestRecordRejectsAStaleReceipt(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	original, err := ParseReport([]byte(harborReport))
	if err != nil {
		t.Fatal(err)
	}
	for name, edit := range map[string]func(*Report){
		"different score, both passing": func(r *Report) {
			r.Passed, r.Score = 18, 0.9
		},
		"failure with an old passing receipt": func(r *Report) {
			r.Passed, r.Score, r.GatePassed = 10, 0.5, false
		},
		"different model":    func(r *Report) { r.Model = "other" },
		"different usage":    func(r *Report) { r.Tokens.Completion++ },
		"unreadable receipt": func(r *Report) { r.Raw = []byte("{}") },
	} {
		t.Run(name, func(t *testing.T) {
			r := original
			edit(&r)
			if _, created, err := record(t, db, run, name, r); created || !errors.Is(err, ErrRules) {
				t.Errorf("contradictory report: created=%v err=%v", created, err)
			}
		})
	}
	if s := status(t, db, run); s.Evaluated != 0 {
		t.Fatalf("recorded %d invalid evaluations", s.Evaluated)
	}
	// A valid Harbor document can carry unmodeled fields. Preserve those fields
	// and keep the original bytes as the idempotency input.
	e, created, err := record(t, db, run, "harbor", original)
	if err != nil || !created || !strings.Contains(string(e.Report.Raw), "execution_contract") {
		t.Fatalf("Harbor receipt: created=%v err=%v", created, err)
	}
	if again, created, err := record(t, db, run, "harbor", original); err != nil || created || again.ID != e.ID {
		t.Fatalf("retry: created=%v err=%v", created, err)
	}
	typed := withoutRaw(pass(t))
	typed.FailureCounts = map[string]int{}
	if _, created, err := record(t, db, run, "typed", typed); err != nil || !created {
		t.Fatalf("typed report: created=%v err=%v", created, err)
	}
}

func TestStoredReceiptMustMatchTheReleaseEvidence(t *testing.T) {
	db := newDB(t)
	run, artifact := seedCheckpoint(t, db, 1)
	// Both scores pass, but the columns say 18/20 while the document says 19/20.
	const id = "000000000000000000000000000000ab"
	err := write(t, db, func(q database.Queries) error {
		_, err := q.Exec(t.Context(), `INSERT INTO checkpoint_evaluations
            (id, run_id, artifact_sha256, request_key, test_sha256, metric, total, passed, errors,
             min_score, gate_passed, report, report_digest, recorded_by)
            VALUES ($1, $2, $3, 'old', $4, 'exact_match', 20, 18, 0, 0.9, true, $5::jsonb, $6, 'import')`,
			id, run, artifact, testSHA, harborReport, hexDigest(1))
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, created, err := promote(t, db, run, id); created || !errors.Is(err, ErrRules) {
		t.Errorf("inconsistent promotion: created=%v err=%v", created, err)
	}
	err = db.Read(t.Context(), schema, func(q database.Queries) error {
		s, err := StatusOf(t.Context(), q, run)
		if s.Releasable() {
			t.Error("contradictory evidence allowed release")
		}
		return err
	})
	if !errors.Is(err, ErrRules) {
		t.Fatalf("inconsistent release evidence: %v", err)
	}
}

// A retry retrieves the original evaluation. A new request is new evidence,
// even if it produces the same score. It cannot inherit the old promotion.
func TestOnlyAReceiptRetryPreservesThePromotedEvaluation(t *testing.T) {
	db := newDB(t)
	run, _ := seedCheckpoint(t, db, 1)
	rep := pass(t)
	first, _, err := record(t, db, run, "first", rep)
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := promote(t, db, run, first.ID); err != nil {
		t.Fatal(err)
	}
	if _, created, err := record(t, db, run, "first", rep); err != nil || created || !status(t, db, run).Releasable() {
		t.Fatalf("same request must keep the promotion: created=%v err=%v", created, err)
	}
	second, created, err := record(t, db, run, "second", rep)
	if err != nil || !created || second.ID == first.ID || status(t, db, run).Releasable() {
		t.Fatalf("new request must supersede the promotion: created=%v err=%v", created, err)
	}
	if _, _, err := promote(t, db, run, second.ID); !errors.Is(err, ErrAlreadyPromoted) {
		t.Fatalf("a second promotion is forbidden: %v", err)
	}
}
