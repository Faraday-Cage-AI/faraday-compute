package compute

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"math/big"
	"regexp"
	"strings"
	"time"
)

// Labels and annotations that tie a Kubernetes object to one run, role and
// contract. They are the same keys the Python operator writes, so objects
// created by either operator are recognized by the other.
const (
	LabelRun       = "faraday.compute/managed-run"
	LabelRole      = "faraday.compute/managed-role"
	AnnotationHash = "faraday.compute/contract-sha256"
	labelTenant    = "faraday.compute/tenant"
)

// KubeAPI is the cluster as the lifecycle sees it. Namespaced kinds are read
// and written in the namespace the implementation is bound to.
type KubeAPI interface {
	// Get returns the object as JSON, or nil when it does not exist.
	Get(ctx context.Context, kind, name string) (json.RawMessage, error)
	// Create submits a manifest. The cluster may accept it although the
	// caller never sees the answer.
	Create(ctx context.Context, manifest json.RawMessage) error
	// Delete removes the object only if its UID is still uid.
	Delete(ctx context.Context, kind, name, uid string) error
	// Pods lists the pods that match a label selector.
	Pods(ctx context.Context, selector string) ([]json.RawMessage, error)
}

// KubeConfig is the operator-approved placement. A run cannot supply any of it.
type KubeConfig struct {
	Tenant                string
	Namespace             string
	VolumeClaim           string
	WritesEnabled         bool
	NetworkPolicyVerified bool
}

// KubernetesProvider drives managed runs on an operator-qualified cluster.
type KubernetesProvider struct {
	API    KubeAPI
	Config KubeConfig
	Policy Policy
	// Now is the clock used to size a Job's deadline. Default time.Now.
	Now func() time.Time
	// DeadlineSlack is how far past the contract deadline the cluster's own
	// view of a Job's end may fall (clock skew between the operator and the
	// cluster). Default two minutes.
	DeadlineSlack time.Duration
}

func (k *KubernetesProvider) now() time.Time {
	if k.Now != nil {
		return k.Now()
	}
	return time.Now()
}

func (k *KubernetesProvider) slack() time.Duration {
	if k.DeadlineSlack > 0 {
		return k.DeadlineSlack
	}
	return 2 * time.Minute
}

func (k *KubernetesProvider) Target() Target { return Kubernetes }

type kubeObject struct {
	Kind     string `json:"kind"`
	Metadata struct {
		Name              string            `json:"name"`
		UID               string            `json:"uid"`
		Labels            map[string]string `json:"labels"`
		Annotations       map[string]string `json:"annotations"`
		DeletionTimestamp string            `json:"deletionTimestamp"`
		CreationTimestamp string            `json:"creationTimestamp"`
		OwnerReferences   []struct {
			UID string `json:"uid"`
		} `json:"ownerReferences"`
	} `json:"metadata"`
	Spec struct {
		AccessModes           []string `json:"accessModes"`
		ActiveDeadlineSeconds *int64   `json:"activeDeadlineSeconds"`
		BackoffLimit          *int64   `json:"backoffLimit"`
	} `json:"spec"`
	Status struct {
		Phase          string `json:"phase"`
		Active         int    `json:"active"`
		StartTime      string `json:"startTime"`
		CompletionTime string `json:"completionTime"`
		Conditions     []struct {
			Type   string `json:"type"`
			Status string `json:"status"`
		} `json:"conditions"`
	} `json:"status"`
}

func decodeKube(raw json.RawMessage) (*kubeObject, error) {
	if len(raw) == 0 {
		return nil, nil
	}
	var o kubeObject
	if err := json.Unmarshal(raw, &o); err != nil {
		return nil, err
	}
	if o.Metadata.Name == "" {
		return nil, nil // an empty answer, as kubectl --ignore-not-found gives
	}
	return &o, nil
}

func (k *KubernetesProvider) get(ctx context.Context, kind, name string) (*kubeObject, json.RawMessage, error) {
	raw, err := k.API.Get(ctx, kind, name)
	if err != nil {
		return nil, nil, err
	}
	o, err := decodeKube(raw)
	return o, raw, err
}

// Verify checks the tenant namespace, the shared volume and network isolation.
// It reads only. Details are fixed codes; cluster error text is never returned.
func (k *KubernetesProvider) Verify(ctx context.Context) []Check {
	checks := []Check{{Name: "network_policy", OK: k.Config.NetworkPolicyVerified}}
	if !checks[0].OK {
		checks[0].Detail = "network_policy_unverified"
	}
	ns, _, err := k.get(ctx, "Namespace", k.Config.Namespace)
	switch {
	case errors.Is(err, ErrUnreachable):
		return append(checks, Check{Name: "tenant_namespace", Detail: "unreachable"}, Check{Name: "shared_volume", Detail: "unreachable"})
	case err != nil:
		checks = append(checks, Check{Name: "tenant_namespace", Detail: "unreadable"})
	case ns == nil:
		checks = append(checks, Check{Name: "tenant_namespace", Detail: "namespace_missing"})
	case ns.Metadata.Labels[labelTenant] != k.Config.Tenant:
		checks = append(checks, Check{Name: "tenant_namespace", Detail: "namespace_not_tenant"})
	case ns.Metadata.DeletionTimestamp != "":
		checks = append(checks, Check{Name: "tenant_namespace", Detail: "namespace_deleting"})
	default:
		checks = append(checks, Check{Name: "tenant_namespace", OK: true})
	}
	claim, _, err := k.get(ctx, "PersistentVolumeClaim", k.Config.VolumeClaim)
	switch {
	case errors.Is(err, ErrUnreachable):
		checks = append(checks, Check{Name: "shared_volume", Detail: "unreachable"})
	case err != nil:
		checks = append(checks, Check{Name: "shared_volume", Detail: "unreadable"})
	case claim == nil:
		checks = append(checks, Check{Name: "shared_volume", Detail: "volume_missing"})
	case claim.Metadata.DeletionTimestamp != "":
		checks = append(checks, Check{Name: "shared_volume", Detail: "volume_deleting"})
	case claim.Status.Phase != "Bound":
		checks = append(checks, Check{Name: "shared_volume", Detail: "volume_not_bound"})
	case !contains(claim.Spec.AccessModes, "ReadWriteMany"):
		checks = append(checks, Check{Name: "shared_volume", Detail: "volume_not_shared"})
	default:
		checks = append(checks, Check{Name: "shared_volume", OK: true})
	}
	return checks
}

func contains(list []string, s string) bool {
	for _, v := range list {
		if v == s {
			return true
		}
	}
	return false
}

// stamp returns the manifest a contract describes, with the object name and the
// ownership labels and annotation set by the operator. A spec cannot choose them.
func (k *KubernetesProvider) stamp(c Contract) (map[string]any, error) {
	var m map[string]any
	if err := json.Unmarshal(c.Spec, &m); err != nil || m == nil {
		return nil, fmt.Errorf("%w: a Kubernetes contract needs a manifest object", ErrInvalid)
	}
	if kind, _ := m["kind"].(string); kind != c.Kind {
		return nil, fmt.Errorf("%w: manifest kind does not match the contract", ErrInvalid)
	}
	meta, _ := m["metadata"].(map[string]any)
	if meta == nil {
		meta = map[string]any{}
	}
	if n, ok := meta["name"].(string); ok && n != c.Name {
		return nil, fmt.Errorf("%w: manifest name does not match the contract", ErrInvalid)
	}
	if ns, ok := meta["namespace"].(string); ok && ns != k.Config.Namespace {
		return nil, fmt.Errorf("%w: a run cannot choose its namespace", ErrInvalid)
	}
	labels, _ := meta["labels"].(map[string]any)
	if labels == nil {
		labels = map[string]any{}
	}
	annotations, _ := meta["annotations"].(map[string]any)
	if annotations == nil {
		annotations = map[string]any{}
	}
	meta["name"] = c.Name
	meta["namespace"] = k.Config.Namespace
	labels[LabelRun], labels[LabelRole] = c.RunID, string(c.Role)
	annotations[AnnotationHash] = c.Digest()
	meta["labels"], meta["annotations"] = labels, annotations
	m["metadata"] = meta
	return m, nil
}

func (k *KubernetesProvider) owned(o *kubeObject, c Contract, uid string) error {
	if o.Metadata.Labels[LabelRun] != c.RunID || o.Metadata.Labels[LabelRole] != string(c.Role) {
		return ErrOwnership
	}
	if o.Metadata.Annotations[AnnotationHash] != c.Digest() {
		return ErrOwnership
	}
	if uid != "" && o.Metadata.UID != uid {
		return ErrOwnership
	}
	return nil
}

// Find reads the named object and checks it is this contract's and still matches it.
func (k *KubernetesProvider) Find(ctx context.Context, c Contract) (*Receipt, error) {
	want, err := k.stamp(c)
	if err != nil {
		return nil, err
	}
	o, raw, err := k.get(ctx, c.Kind, c.Name)
	if err != nil || o == nil {
		return nil, err
	}
	if err := k.owned(o, c, ""); err != nil {
		return nil, err
	}
	var live any
	if err := json.Unmarshal(raw, &live); err != nil {
		return nil, err
	}
	// The operator sets a Job's deadline from the clock when it creates the Job.
	// VerifyGuard checks it; it is not part of the authored contract.
	if spec, ok := want["spec"].(map[string]any); ok {
		delete(spec, "activeDeadlineSeconds")
	}
	receipt := &Receipt{Kind: c.Kind, Name: c.Name, UID: o.Metadata.UID}
	if !matchesContract(want, live, "") {
		// Ownership was proven, so the receipt is returned with the error: a
		// resource the cluster changed (admission, defaulting) must still be
		// removable by shutdown.
		return receipt, ErrDrift
	}
	return receipt, nil
}

// Create submits the manifest after the placement is verified again. The
// namespace and volume are checked here, not only at connection time, so a
// replaced namespace is never written into.
func (k *KubernetesProvider) Create(ctx context.Context, c Contract) error {
	if !k.Config.WritesEnabled {
		return ErrDisabled
	}
	if err := k.Policy.RequireLocal(); err != nil {
		return err
	}
	manifest, err := k.stamp(c)
	if err != nil {
		return err
	}
	if c.Kind == "Job" {
		if err := k.limitJob(manifest, c); err != nil {
			return err
		}
	}
	for _, check := range k.Verify(ctx) {
		if check.OK {
			continue
		}
		if check.Detail == "unreachable" {
			return fmt.Errorf("%w: cluster %s check: %w", ErrRejected, check.Name, ErrUnreachable)
		}
		return fmt.Errorf("%w: cluster check %s: %s", ErrInvalid, check.Name, check.Detail)
	}
	body, err := json.Marshal(manifest)
	if err != nil {
		return err
	}
	return k.API.Create(ctx, body)
}

func (k *KubernetesProvider) Observe(ctx context.Context, c Contract, r Receipt) (State, error) {
	o, _, err := k.get(ctx, r.Kind, r.Name)
	if err != nil {
		return State{}, err
	}
	if o == nil {
		return State{Phase: PhaseAbsent}, nil
	}
	if o.Metadata.Labels[LabelRun] != c.RunID || o.Metadata.Labels[LabelRole] != string(c.Role) || o.Metadata.UID != r.UID {
		return State{}, ErrOwnership
	}
	for _, cond := range o.Status.Conditions {
		if cond.Status != "True" {
			continue
		}
		switch cond.Type {
		case "Complete":
			st := State{Phase: PhaseSucceeded}
			if o.Kind == "Job" {
				st.Usage, st.Detail = k.jobUsage(o, c)
			}
			return st, nil
		case "Failed":
			return State{Phase: PhaseFailed}, nil
		}
	}
	if o.Kind != "Job" || o.Status.Active > 0 {
		return State{Phase: PhaseRunning}, nil
	}
	return State{Phase: PhasePending}, nil
}

// Remove deletes the object with a UID precondition, so an object that was
// replaced between the read and the delete is left alone. It returns false after
// asking for deletion: only a later call that finds nothing confirms it. For a
// Job that is gone, it also waits for the Job's pods to finish.
func (k *KubernetesProvider) Remove(ctx context.Context, c Contract, r Receipt) (bool, error) {
	o, _, err := k.get(ctx, r.Kind, r.Name)
	if err != nil {
		return false, err
	}
	if o == nil {
		if r.Kind != "Job" {
			return true, nil
		}
		selector := fmt.Sprintf("%s=%s,%s=%s", LabelRun, c.RunID, LabelRole, c.Role)
		pods, err := k.API.Pods(ctx, selector)
		if err != nil {
			return false, err
		}
		for _, raw := range pods {
			pod, err := decodeKube(raw)
			if err != nil {
				return false, err
			}
			if pod == nil {
				continue
			}
			if pod.Metadata.Labels[LabelRun] != c.RunID || pod.Metadata.Labels[LabelRole] != string(c.Role) {
				return false, ErrOwnership
			}
			ours := false
			for _, ref := range pod.Metadata.OwnerReferences {
				ours = ours || ref.UID == r.UID
			}
			if !ours {
				return false, fmt.Errorf("%w: a worker pod has a different owner; cleanup is unconfirmed", ErrOwnership)
			}
			if p := pod.Status.Phase; p != "Succeeded" && p != "Failed" {
				return false, nil
			}
		}
		return true, nil
	}
	if o.Metadata.Labels[LabelRun] != c.RunID || o.Metadata.Labels[LabelRole] != string(c.Role) || o.Metadata.UID != r.UID {
		return false, ErrOwnership
	}
	if !k.Config.WritesEnabled {
		return false, ErrDisabled
	}
	return false, k.API.Delete(ctx, r.Kind, r.Name, r.UID)
}

var quantity = regexp.MustCompile(`^([0-9.]+)(m|Ki|Mi|Gi|Ti|k|M|G|T)?$`)

var quantityKeys = map[string]bool{"cpu": true, "memory": true, "storage": true, "ephemeral-storage": true, "sizeLimit": true}

var quantityFactor = map[string]*big.Rat{
	"":   big.NewRat(1, 1),
	"m":  big.NewRat(1, 1000),
	"Ki": big.NewRat(1<<10, 1),
	"Mi": big.NewRat(1<<20, 1),
	"Gi": big.NewRat(1<<30, 1),
	"Ti": big.NewRat(1<<40, 1),
	"k":  big.NewRat(1000, 1),
	"M":  big.NewRat(1000*1000, 1),
	"G":  big.NewRat(1000*1000*1000, 1),
	"T":  big.NewRat(1000*1000*1000*1000, 1),
}

func parseQuantity(v any) (*big.Rat, bool) {
	var s string
	switch t := v.(type) {
	case string:
		s = t
	case float64:
		s = new(big.Rat).SetFloat64(t).FloatString(9)
		s = strings.TrimRight(strings.TrimRight(s, "0"), ".")
	default:
		return nil, false
	}
	m := quantity.FindStringSubmatch(s)
	if m == nil {
		return nil, false
	}
	n, ok := new(big.Rat).SetString(m[1])
	if !ok {
		return nil, false
	}
	return n.Mul(n, quantityFactor[m[2]]), true
}

// matchesContract compares the fields the operator wrote against the live
// object. The cluster may add fields (defaulting), so only authored ones count,
// and resource quantities compare by value ("1Gi" equals "1024Mi").
func matchesContract(expected, actual any, key string) bool {
	switch e := expected.(type) {
	case map[string]any:
		a, ok := actual.(map[string]any)
		if !ok {
			// The API omits empty collections when it serializes an object.
			return len(e) == 0 && actual == nil
		}
		for k, v := range e {
			av, present := a[k]
			if !present && isEmpty(v) {
				continue
			}
			if !present || !matchesContract(v, av, k) {
				return false
			}
		}
		return true
	case []any:
		a, ok := actual.([]any)
		if actual == nil && len(e) == 0 {
			return true // an empty list may come back omitted (a deny-all NetworkPolicy)
		}
		if !ok || len(a) != len(e) {
			return false
		}
		for i := range e {
			if !matchesContract(e[i], a[i], key) {
				return false
			}
		}
		return true
	}
	if quantityKeys[key] {
		x, okx := parseQuantity(expected)
		y, oky := parseQuantity(actual)
		return okx && oky && x.Cmp(y) == 0
	}
	return expected == actual // JSON scalars are comparable
}

// isEmpty reports an empty list or map: what the API leaves out when it serializes.
func isEmpty(v any) bool {
	switch t := v.(type) {
	case []any:
		return len(t) == 0
	case map[string]any:
		return len(t) == 0
	}
	return false
}

// Job is the Kubernetes kind that bills.
const jobKind = "Job"

// Paid reports whether creating the contract can bill: a Job holds a GPU.
func (k *KubernetesProvider) Paid(c Contract) bool { return c.Kind == jobKind }

// IsGuard is false: a Kubernetes run has no second resource.
func (k *KubernetesProvider) IsGuard(Contract) bool { return false }

// Guard returns nil. The independent protection of a Job is its own
// activeDeadlineSeconds: the Job controller ends the pods when it passes, with
// no help from this operator. Create sets it from the contract's deadline and
// VerifyGuard reads it back from the live Job.
func (k *KubernetesProvider) Guard(Contract) (*Contract, error) { return nil, nil }

// limitJob sets the deadline the cluster enforces, so a Job cannot outlive its
// contract. A run may ask for a shorter deadline, never a longer one.
func (k *KubernetesProvider) limitJob(manifest map[string]any, c Contract) error {
	remaining := int64(math.Ceil(c.Deadline.Sub(k.now()).Seconds()))
	if remaining < 1 {
		return ErrDeadline
	}
	spec, _ := manifest["spec"].(map[string]any)
	if spec == nil {
		spec = map[string]any{}
		manifest["spec"] = spec
	}
	limit := remaining
	switch v := spec["activeDeadlineSeconds"].(type) {
	case nil:
	case float64:
		if v < 1 || v != math.Trunc(v) {
			return fmt.Errorf("%w: activeDeadlineSeconds must be a positive whole number", ErrInvalid)
		}
		limit = min(limit, int64(v))
	default:
		return fmt.Errorf("%w: activeDeadlineSeconds must be a positive whole number", ErrInvalid)
	}
	spec["activeDeadlineSeconds"] = limit
	// A replayed pod would restart the work, and the bill, inside one deadline.
	if v, set := spec["backoffLimit"]; set && v != float64(0) {
		return fmt.Errorf("%w: a managed Job cannot retry its pods", ErrInvalid)
	}
	spec["backoffLimit"] = 0
	return nil
}

// VerifyGuard checks a Job's own deadline. Before dispatch there is nothing to
// read, so the contract must still have time left. Afterwards the live Job must
// still carry a deadline, no retries, and an end no later than the contract's
// deadline (allowing for clock skew).
func (k *KubernetesProvider) VerifyGuard(ctx context.Context, paid Contract, _ *Contract, _ *Receipt, live bool, now time.Time) error {
	if !paid.Deadline.After(now) {
		return fmt.Errorf("%w: the deadline has passed", ErrDeadline)
	}
	if !live {
		return nil
	}
	o, _, err := k.get(ctx, paid.Kind, paid.Name)
	if err != nil {
		return err
	}
	if o == nil {
		return nil // nothing to protect; Observe and Find report absence
	}
	if err := k.owned(o, paid, ""); err != nil {
		return err
	}
	ads := o.Spec.ActiveDeadlineSeconds
	if ads == nil || *ads < 1 {
		return fmt.Errorf("%w: the Job has no deadline", ErrGuardLost)
	}
	if o.Spec.BackoffLimit == nil || *o.Spec.BackoffLimit != 0 {
		return fmt.Errorf("%w: the Job can retry its pods", ErrGuardLost)
	}
	created, err := time.Parse(time.RFC3339, o.Metadata.CreationTimestamp)
	if err != nil {
		return fmt.Errorf("%w: the Job has no creation time", ErrGuardLost)
	}
	if created.Add(time.Duration(*ads) * time.Second).After(paid.Deadline.Add(k.slack())) {
		return fmt.Errorf("%w: the Job ends after the contract deadline", ErrGuardLost)
	}
	return nil
}

// jobUsage is the billable evidence of a finished Job: the time between its
// creation and its completion, the same basis the Python operator prices. It is
// returned only when the times are consistent with the deadline the cluster
// enforced; otherwise the code says why there is none.
func (k *KubernetesProvider) jobUsage(o *kubeObject, c Contract) (*Usage, string) {
	created, e1 := time.Parse(time.RFC3339, o.Metadata.CreationTimestamp)
	started, e2 := time.Parse(time.RFC3339, o.Status.StartTime)
	done, e3 := time.Parse(time.RFC3339, o.Status.CompletionTime)
	ads := o.Spec.ActiveDeadlineSeconds
	switch {
	case e1 != nil || e2 != nil || e3 != nil:
		return nil, "usage_unverified"
	case started.Before(created) || done.Before(started):
		return nil, "usage_unverified"
	case ads == nil || done.Sub(started) > time.Duration(*ads)*time.Second+time.Second:
		return nil, "usage_exceeds_limit"
	case done.After(c.Deadline.Add(k.slack())):
		return nil, "usage_exceeds_limit"
	}
	return &Usage{Instance: "kubernetes_job", Seconds: int64(math.Ceil(done.Sub(created).Seconds()))}, ""
}
