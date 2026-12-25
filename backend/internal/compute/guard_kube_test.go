package compute

import (
	"encoding/json"
	"errors"
	"testing"
	"time"
)

// jobContract is a Job whose authored spec may ask for its own deadline.
func jobContract(t *testing.T, run string, deadline time.Time, spec map[string]any) Contract {
	t.Helper()
	c := kubeContract(t, run, Training, "Job", "fc-"+run+"-training", deadline)
	if spec == nil {
		return c
	}
	var m map[string]any
	must(t, json.Unmarshal(c.Spec, &m))
	s := m["spec"].(map[string]any)
	for k, v := range spec {
		s[k] = v
	}
	c.Spec = rawJSON(t, m)
	return c
}

func liveJob(t *testing.T, r *rig, name string) map[string]any {
	t.Helper()
	raw, err := r.kube.Get(t.Context(), "Job", name)
	must(t, err)
	var o map[string]any
	must(t, json.Unmarshal(raw, &o))
	return o
}

func adsOf(o map[string]any) int64 {
	spec := o["spec"].(map[string]any)
	v, _ := spec["activeDeadlineSeconds"].(float64)
	return int64(v)
}

// The deadline the Job controller enforces comes from the contract, never from
// the run. A run may ask for less time but not more.
func TestKubernetesJobDeadlineComesFromTheContract(t *testing.T) {
	for name, tc := range map[string]struct {
		ask    map[string]any
		lo, hi int64
	}{
		"not asked":     {nil, 3590, 3600},
		"asks for more": {map[string]any{"activeDeadlineSeconds": 86400}, 3590, 3600},
		"asks for less": {map[string]any{"activeDeadlineSeconds": 120}, 120, 120},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			c := jobContract(t, "k1", after(time.Hour), tc.ask)
			if _, err := r.m.Provision(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			job := liveJob(t, r, c.Name)
			if got := adsOf(job); got < tc.lo || got > tc.hi {
				t.Fatalf("activeDeadlineSeconds = %d, want %d..%d", got, tc.lo, tc.hi)
			}
			if bl := job["spec"].(map[string]any)["backoffLimit"]; bl != float64(0) {
				t.Fatalf("backoffLimit = %v, want 0", bl)
			}
			// The operator's own deadline is not drift on the next read.
			if _, err := r.manager().Provision(t.Context(), c); err != nil {
				t.Fatalf("second provision: %v", err)
			}
		})
	}
}

func TestKubernetesJobRefusesRetriesAndBadDeadlines(t *testing.T) {
	for name, spec := range map[string]map[string]any{
		"retries":      {"backoffLimit": 5},
		"negative":     {"activeDeadlineSeconds": -5},
		"fraction":     {"activeDeadlineSeconds": 1.5},
		"not a number": {"activeDeadlineSeconds": "forever"},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			c := jobContract(t, "k2", after(time.Hour), spec)
			if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrInvalid) {
				t.Fatalf("got %v, want ErrInvalid", err)
			}
			if r.kube.TotalCreates() != 0 {
				t.Fatal("a Job that cannot be bounded was created")
			}
		})
	}
}

// A Job whose protection is removed or stretched while it runs is noticed.
func TestKubernetesJobGuardLostWhileRunning(t *testing.T) {
	for name, change := range map[string]func(spec map[string]any){
		"deadline removed":   func(spec map[string]any) { delete(spec, "activeDeadlineSeconds") },
		"deadline stretched": func(spec map[string]any) { spec["activeDeadlineSeconds"] = float64(30 * 24 * 3600) },
		"retries allowed":    func(spec map[string]any) { spec["backoffLimit"] = float64(6) },
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			c := jobContract(t, "k3", after(time.Hour), nil)
			if _, err := r.m.Provision(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			r.kube.Mutate("Job", c.Name, func(o map[string]any) { change(o["spec"].(map[string]any)) })
			if _, err := r.manager().Observe(t.Context(), "k3", c.Kind, c.Name); !errors.Is(err, ErrGuardLost) {
				t.Fatalf("got %v, want ErrGuardLost", err)
			}
		})
	}
}

// Another run's Job under the same name is ownership, not protection.
func TestKubernetesGuardChecksOwnership(t *testing.T) {
	r := newRig(t)
	c := jobContract(t, "k4", after(time.Hour), nil)
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	r.kube.Mutate("Job", c.Name, func(o map[string]any) {
		o["metadata"].(map[string]any)["labels"].(map[string]any)[LabelRun] = "someone-else"
	})
	if _, err := r.manager().Observe(t.Context(), "k4", c.Kind, c.Name); !errors.Is(err, ErrOwnership) {
		t.Fatalf("got %v, want ErrOwnership", err)
	}
}

func TestKubernetesUsageEvidence(t *testing.T) {
	stamp := func(base time.Time, d time.Duration) string { return base.Add(d).UTC().Format(time.RFC3339) }
	now := time.Now().UTC().Truncate(time.Second)
	complete := func(start, done time.Duration) func(o map[string]any) {
		return func(o map[string]any) {
			o["metadata"].(map[string]any)["creationTimestamp"] = stamp(now, 0)
			o["status"] = map[string]any{
				"startTime": stamp(now, start), "completionTime": stamp(now, done),
				"conditions": []any{map[string]any{"type": "Complete", "status": "True"}},
			}
		}
	}
	for name, tc := range map[string]struct {
		change func(o map[string]any)
		usage  *Usage
		detail string
	}{
		"verified":                   {complete(10*time.Second, 610*time.Second), &Usage{Instance: "kubernetes_job", Seconds: 610}, ""},
		"completes before it starts": {complete(100*time.Second, 50*time.Second), nil, "usage_unverified"},
		"starts before it exists":    {complete(-30*time.Second, 50*time.Second), nil, "usage_unverified"},
		"ran past its deadline":      {complete(0, 2*time.Hour), nil, "usage_exceeds_limit"},
		"no times": {func(o map[string]any) {
			o["status"] = map[string]any{"conditions": []any{map[string]any{"type": "Complete", "status": "True"}}}
		}, nil, "usage_unverified"},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			c := jobContract(t, "k5", now.Add(time.Hour), nil)
			if _, err := r.m.Provision(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			r.kube.Mutate("Job", c.Name, tc.change)
			st, err := r.m.Observe(t.Context(), "k5", c.Kind, c.Name)
			if err != nil || st.Phase != PhaseSucceeded || st.Detail != tc.detail {
				t.Fatalf("state %+v err %v, want succeeded with detail %q", st, err, tc.detail)
			}
			if (tc.usage == nil) != (st.Usage == nil) || (tc.usage != nil && *tc.usage != *st.Usage) {
				t.Fatalf("usage = %+v, want %+v", st.Usage, tc.usage)
			}
		})
	}
}
