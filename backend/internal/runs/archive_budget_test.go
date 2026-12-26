package runs

import (
	"context"
	"errors"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

func (r *rig) priceArchives(limit, project string) {
	r.t.Helper()
	rate := "0.25"
	err := r.db.Write(r.t.Context(), "home", func(q database.Queries) error {
		_, err := r.budget.Save(r.t.Context(), q, budget.Change{Policy: budget.Policy{
			LimitUSD: budget.MustUSD(limit), ResetDay: 1, StorageReserveUSD: budget.MustUSD("0"),
			Projects:    []budget.ProjectLimit{{Project: "alpha", LimitUSD: budget.MustUSD(project)}},
			ArchiveRate: &rate,
		}, ArchiveRateGiven: true}, "test", nil, nil)
		return err
	})
	if err != nil {
		r.t.Fatal(err)
	}
	r.o.Budget = r.budget
}

func TestPricedWorkspaceAcceptsTwoRunsWithoutAnArchive(t *testing.T) {
	r := newRig(t)
	r.priceArchives("5", "5")
	for _, key := range []string{"first", "second"} {
		r.admit(key, plan(compute.Local, 5, "2.50"))
	}
	if r.count("SELECT count(*) FROM managed_archive_holds WHERE project='alpha' AND bytes=0 AND verified=0") != 2 {
		t.Fatal("a non-archiving job must account for zero bytes")
	}
}

type testArchiver int64

func (a testArchiver) MaxStoredBytes() int64 { return int64(a) }
func (a testArchiver) ArchiveWithGuard(context.Context, Order, Artifact, func() error) (Archive, error) {
	return Archive{}, errors.New("unexpected upload")
}

func TestPricedWorkspaceChecksArchiveBeforeDispatch(t *testing.T) {
	for _, tc := range []struct{ scope, workspace, project string }{
		{"workspace", "2.74", "2.74"}, {"project", "5", "2.74"},
	} {
		t.Run(tc.scope, func(t *testing.T) {
			r := newRig(t)
			r.priceArchives(tc.workspace, tc.project)
			r.o.Archiver = testArchiver(1 << 30)
			p := plan(compute.Local, 5, "2.50")
			p.ArchiveBytes, p.ArchiveReserveMicro = 1<<30, 250000
			_, _, err := r.o.Admit(t.Context(), Request{Key: "too-large", Plan: p})
			var blocked *budget.BudgetExceeded
			if !errors.As(err, &blocked) || blocked.Scope != tc.scope || blocked.Required != 2750000 {
				t.Fatalf("expected $2.75 against %s, got %v", tc.scope, err)
			}
			for _, table := range []string{"run_orders", "jobs", "managed_compute_holds", "managed_archive_holds"} {
				if r.count("SELECT count(*) FROM "+table) != 0 {
					t.Fatalf("blocked work left a row in %s", table)
				}
			}
		})
	}
}

func TestPricedWorkspaceRequiresCurrentQuoteAndReleasesUnusedSpace(t *testing.T) {
	r := newRig(t)
	r.priceArchives("2.75", "2.75")
	r.o.Archiver = testArchiver(1 << 30)
	p := plan(compute.Local, 5, "2.50")
	for _, pair := range [][2]int64{{0, 0}, {1 << 30, 249999}, {2 << 30, 500000}} {
		p.ArchiveBytes, p.ArchiveReserveMicro = pair[0], pair[1]
		if _, _, err := r.o.Admit(t.Context(), Request{Key: "first", Plan: p}); !errors.Is(err, ErrChanged) {
			t.Fatalf("stale storage approval %+v: %v", pair, err)
		}
	}
	p.ArchiveBytes, p.ArchiveReserveMicro = 1<<30, 250000
	ord := r.admit("first", p)
	if again := r.admit("first", p); again.ID != ord.ID || r.count("SELECT count(*) FROM managed_archive_holds WHERE project='alpha' AND bytes=$1 AND verified=0", p.ArchiveBytes) != 1 {
		t.Fatal("an exact retry must reuse one reservation")
	}
	if _, err := r.o.Cancel(t.Context(), ord.ID, "cancel before dispatch", "test"); err != nil {
		t.Fatal(err)
	}
	r.runner("worker")
	r.waitFor(ord.ID, Stopped)
	if r.count("SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND bytes=0 AND verified=0", ord.ID) != 1 {
		t.Fatal("cancelling before any upload must restore storage headroom")
	}
}
