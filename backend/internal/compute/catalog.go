package compute

import (
	"context"
	"sort"
	"sync"
	"time"
)

// Entry is one compute target in the catalog.
type Entry struct {
	Target    Target `json:"target"`
	Available bool   `json:"available"`
	// Reason says why the target cannot take work, as fixed text Studio shows.
	Reason string `json:"reason,omitempty"`
	// Checks are the names a connection check reports for the target.
	Checks []string `json:"checks"`
}

// Catalog is the provider side of the managed-run catalog: which targets can
// take work right now. The budget, allowance and model parts of the Python
// catalog belong to run admission, not to the provider lifecycle.
type Catalog struct {
	Available bool    `json:"available"`
	Reason    string  `json:"reason,omitempty"`
	Targets   []Entry `json:"targets"`
}

// ConnectionReport is the result of checking one target's account and storage.
type ConnectionReport struct {
	Target Target  `json:"target"`
	OK     bool    `json:"ok"`
	Checks []Check `json:"checks"`
}

// Registry knows the configured providers. It answers the catalog and runs
// connection checks, one at a time.
type Registry struct {
	Policy    Policy
	Providers map[Target]Provider
	// Timeout bounds one connection check. Default 60s.
	Timeout time.Duration

	check sync.Mutex
}

// checkNames are the checks each target's Verify reports, in order.
var checkNames = map[Target][]string{
	Local:      {"local_policy", "local_qualification"},
	Kubernetes: {"network_policy", "tenant_namespace", "shared_volume"},
	SageMaker:  {"workload_identity", "bucket_owner", "bucket_region", "public_access_block", "encryption"},
}

const (
	notConfigured = "Managed compute is not configured"
)

// Catalog lists every supported target. Local and in-cluster compute are
// unavailable on a cloud-only host whatever the profile says; a target with no
// provider is unavailable because it is not configured.
func (r *Registry) Catalog() Catalog {
	var out Catalog
	for _, t := range []Target{Local, Kubernetes, SageMaker} {
		e := Entry{Target: t, Checks: append([]string(nil), checkNames[t]...)}
		switch {
		case r.Providers[t] == nil:
			e.Reason = notConfigured
		case t != SageMaker && r.Policy.CloudOnly:
			e.Reason = CloudRequired
		default:
			e.Available = true
		}
		out.Available = out.Available || e.Available
		out.Targets = append(out.Targets, e)
	}
	if !out.Available {
		out.Reason = notConfigured
		for _, e := range out.Targets {
			if e.Reason == CloudRequired {
				out.Reason = CloudRequired
			}
		}
	}
	sort.SliceStable(out.Targets, func(i, j int) bool { return out.Targets[i].Available && !out.Targets[j].Available })
	return out
}

// Verify runs one connection check. It reads the account and storage and
// allocates nothing. Only one check runs at a time: a second caller gets
// ErrBusy at once instead of queueing behind provider calls.
func (r *Registry) Verify(ctx context.Context, t Target) (ConnectionReport, error) {
	p := r.Providers[t]
	if p == nil {
		return ConnectionReport{}, ErrNoTarget
	}
	if !r.check.TryLock() {
		return ConnectionReport{}, ErrBusy
	}
	defer r.check.Unlock()
	timeout := r.Timeout
	if timeout <= 0 {
		timeout = time.Minute
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	checks := p.Verify(ctx)
	if ctx.Err() != nil {
		// A check cut short says nothing about the unchecked parts.
		for i := range checks {
			if !checks[i].OK && checks[i].Detail == "" {
				checks[i].Detail = "unreachable"
			}
		}
	}
	report := ConnectionReport{Target: t, OK: len(checks) > 0, Checks: checks}
	for _, c := range checks {
		report.OK = report.OK && c.OK
	}
	return report, nil
}
