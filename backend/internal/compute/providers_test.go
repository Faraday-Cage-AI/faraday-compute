package compute

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"
)

func newKube(k *FakeKube) *KubernetesProvider {
	return &KubernetesProvider{
		API: k, Policy: Policy{},
		Config: KubeConfig{Tenant: "home", Namespace: "tenant-ns", VolumeClaim: "shared", WritesEnabled: true, NetworkPolicyVerified: true},
	}
}

func newSM(s *FakeSageMaker) *SageMakerProvider {
	return &SageMakerProvider{
		API: s,
		Config: SageMakerConfig{
			AccountID: "123456789012", Region: "us-east-1", Bucket: "artifacts",
			WorkloadRoleARN: "arn:aws:iam::123456789012:role/faraday-worker",
			InstanceTypes:   []string{"ml.g6.xlarge"}, WritesEnabled: true,
		},
	}
}

func checkMap(checks []Check) map[string]Check {
	m := map[string]Check{}
	for _, c := range checks {
		m[c.Name] = c
	}
	return m
}

func TestKubernetesVerify(t *testing.T) {
	for name, tc := range map[string]struct {
		edit  func(k *FakeKube, p *KubernetesProvider)
		check string
		want  string
	}{
		"healthy":           {func(*FakeKube, *KubernetesProvider) {}, "", ""},
		"namespace missing": {func(k *FakeKube, _ *KubernetesProvider) { delete(k.objects, "Namespace/tenant-ns") }, "tenant_namespace", "namespace_missing"},
		"other tenant": {func(k *FakeKube, _ *KubernetesProvider) {
			k.Mutate("Namespace", "tenant-ns", func(o map[string]any) {
				o["metadata"].(map[string]any)["labels"] = map[string]any{labelTenant: "someone-else"}
			})
		}, "tenant_namespace", "namespace_not_tenant"},
		"namespace deleting": {func(k *FakeKube, _ *KubernetesProvider) {
			k.Mutate("Namespace", "tenant-ns", func(o map[string]any) { o["metadata"].(map[string]any)["deletionTimestamp"] = "2026-12-24T00:00:00Z" })
		}, "tenant_namespace", "namespace_deleting"},
		"volume unbound": {func(k *FakeKube, _ *KubernetesProvider) {
			k.Mutate("PersistentVolumeClaim", "shared", func(o map[string]any) { o["status"] = map[string]any{"phase": "Pending"} })
		}, "shared_volume", "volume_not_bound"},
		"volume not shared": {func(k *FakeKube, _ *KubernetesProvider) {
			k.Mutate("PersistentVolumeClaim", "shared", func(o map[string]any) { o["spec"] = map[string]any{"accessModes": []any{"ReadWriteOnce"}} })
		}, "shared_volume", "volume_not_shared"},
		"policy unverified": {func(_ *FakeKube, p *KubernetesProvider) { p.Config.NetworkPolicyVerified = false }, "network_policy", "network_policy_unverified"},
		"unreachable":       {func(k *FakeKube, _ *KubernetesProvider) { k.Unreachable = true }, "tenant_namespace", "unreachable"},
	} {
		t.Run(name, func(t *testing.T) {
			k := NewFakeKube()
			p := newKube(k)
			tc.edit(k, p)
			checks := checkMap(p.Verify(t.Context()))
			for n, c := range checks {
				if n == tc.check {
					if c.OK || c.Detail != tc.want {
						t.Fatalf("%s = %+v, want failing with %q", n, c, tc.want)
					}
				} else if tc.check != "" && n != "tenant_namespace" && n != "shared_volume" && n != "network_policy" {
					t.Fatalf("unexpected check %s", n)
				}
			}
			if tc.check == "" {
				for n, c := range checks {
					if !c.OK {
						t.Fatalf("%s failed on a healthy cluster: %+v", n, c)
					}
				}
			}
		})
	}
}

func TestKubernetesCreateRefusals(t *testing.T) {
	c := kubeContract(t, "r", Training, "Job", "fc-r-training", after(time.Hour))
	for name, tc := range map[string]struct {
		edit func(k *FakeKube, p *KubernetesProvider)
		want error
	}{
		"writes disabled": {func(_ *FakeKube, p *KubernetesProvider) { p.Config.WritesEnabled = false }, ErrDisabled},
		"cloud only host": {func(_ *FakeKube, p *KubernetesProvider) { p.Policy.CloudOnly = true }, ErrPolicy},
		"namespace swap": {func(k *FakeKube, _ *KubernetesProvider) {
			k.Mutate("Namespace", "tenant-ns", func(o map[string]any) { o["metadata"].(map[string]any)["labels"] = map[string]any{} })
		}, ErrInvalid},
		"cluster down": {func(k *FakeKube, _ *KubernetesProvider) { k.Unreachable = true }, ErrRejected},
	} {
		t.Run(name, func(t *testing.T) {
			k := NewFakeKube()
			p := newKube(k)
			tc.edit(k, p)
			if err := p.Create(t.Context(), c); !errors.Is(err, tc.want) {
				t.Fatalf("got %v, want %v", err, tc.want)
			}
			if k.CreateCalls != 0 {
				t.Fatal("wrote to the cluster despite the refusal")
			}
		})
	}
}

func TestKubernetesRunCannotChooseItsPlacement(t *testing.T) {
	k := NewFakeKube()
	p := newKube(k)
	for name, spec := range map[string]map[string]any{
		"namespace": {"apiVersion": "v1", "kind": "Job", "metadata": map[string]any{"name": "fc-r-training", "namespace": "kube-system"}},
		"name":      {"apiVersion": "v1", "kind": "Job", "metadata": map[string]any{"name": "something-else"}},
		"kind":      {"apiVersion": "v1", "kind": "Secret", "metadata": map[string]any{"name": "fc-r-training"}},
	} {
		c := Contract{Target: Kubernetes, RunID: "r", Role: Training, Kind: "Job", Name: "fc-r-training", Deadline: after(time.Hour), Spec: rawJSON(t, spec)}
		if err := p.Create(t.Context(), c); !errors.Is(err, ErrInvalid) {
			t.Fatalf("%s: got %v, want ErrInvalid", name, err)
		}
	}
	if k.CreateCalls != 0 {
		t.Fatal("wrote an invalid manifest")
	}
}

// The operator stamps ownership; a spec cannot claim another run's identity.
func TestKubernetesStampsOwnership(t *testing.T) {
	k := NewFakeKube()
	p := newKube(k)
	spec := map[string]any{"apiVersion": "v1", "kind": "Job", "metadata": map[string]any{
		"name": "fc-r-training", "labels": map[string]any{LabelRun: "someone-else"},
	}}
	c := Contract{Target: Kubernetes, RunID: "r", Role: Training, Kind: "Job", Name: "fc-r-training", Deadline: after(time.Hour), Spec: rawJSON(t, spec)}
	must(t, p.Create(t.Context(), c))
	meta := k.objects["Job/fc-r-training"]["metadata"].(map[string]any)
	if meta["labels"].(map[string]any)[LabelRun] != "r" || meta["annotations"].(map[string]any)[AnnotationHash] != c.Digest() || meta["namespace"] != "tenant-ns" {
		t.Fatalf("metadata = %v", meta)
	}
}

func TestKubernetesDetectsDrift(t *testing.T) {
	k := NewFakeKube()
	p := newKube(k)
	c := kubeContract(t, "r", Training, "Job", "fc-r-training", after(time.Hour))
	must(t, p.Create(t.Context(), c))
	if r, err := p.Find(t.Context(), c); err != nil || r == nil {
		t.Fatalf("find = %v %v", r, err)
	}
	// "1Gi" is the same quantity as "1024Mi", so API normalization is not drift.
	k.Mutate("Job", c.Name, func(o map[string]any) {
		limits := o["spec"].(map[string]any)["template"].(map[string]any)["spec"].(map[string]any)["containers"].([]any)[0].(map[string]any)["resources"].(map[string]any)["limits"].(map[string]any)
		limits["memory"] = "1024Mi"
		limits["cpu"] = 0.5
	})
	if _, err := p.Find(t.Context(), c); err != nil {
		t.Fatalf("normalized quantities flagged as drift: %v", err)
	}
	k.Mutate("Job", c.Name, func(o map[string]any) {
		o["spec"].(map[string]any)["template"].(map[string]any)["spec"].(map[string]any)["containers"].([]any)[0].(map[string]any)["resources"].(map[string]any)["limits"].(map[string]any)["memory"] = "64Gi"
	})
	if _, err := p.Find(t.Context(), c); !errors.Is(err, ErrDrift) {
		t.Fatalf("got %v, want ErrDrift", err)
	}
}

// Deletion carries the UID of the object that was verified, so an object that
// was replaced after the read is left alone.
func TestKubernetesDeleteUsesUIDPrecondition(t *testing.T) {
	k := NewFakeKube()
	p := newKube(k)
	c := kubeContract(t, "r", Training, "Job", "fc-r-training", after(time.Hour))
	must(t, p.Create(t.Context(), c))
	receipt, err := p.Find(t.Context(), c)
	must(t, err)

	// Replaced by an identically named object of another UID.
	k.mu.Lock()
	k.objects["Job/fc-r-training"]["metadata"].(map[string]any)["uid"] = "replacement"
	k.mu.Unlock()
	if _, err := p.Remove(t.Context(), c, *receipt); !errors.Is(err, ErrOwnership) {
		t.Fatalf("got %v, want ErrOwnership", err)
	}
	if len(k.Deleted) != 0 || !k.Has("Job", c.Name) {
		t.Fatal("deleted an object whose identity changed")
	}
}

// A Job that is gone is only confirmed gone when its pods have finished.
func TestKubernetesRemoveWaitsForPods(t *testing.T) {
	k := NewFakeKube()
	p := newKube(k)
	c := kubeContract(t, "r", Training, "Job", "fc-r-training", after(time.Hour))
	must(t, p.Create(t.Context(), c))
	receipt, err := p.Find(t.Context(), c)
	must(t, err)
	done, err := p.Remove(t.Context(), c, *receipt)
	if done || err != nil || k.Has("Job", c.Name) {
		t.Fatalf("done=%v err=%v present=%v, want deletion requested and not yet confirmed", done, err, k.Has("Job", c.Name))
	}
	pod := func(phase, owner string) json.RawMessage {
		return rawJSON(t, map[string]any{
			"metadata": map[string]any{
				"name": "pod", "labels": map[string]any{LabelRun: "r", LabelRole: "training"},
				"ownerReferences": []any{map[string]any{"uid": owner}},
			},
			"status": map[string]any{"phase": phase},
		})
	}
	k.pods = []json.RawMessage{pod("Running", receipt.UID)}
	if done, err := p.Remove(t.Context(), c, *receipt); done || err != nil {
		t.Fatalf("done=%v err=%v with a running pod", done, err)
	}
	k.pods = []json.RawMessage{pod("Running", "another-job")}
	if _, err := p.Remove(t.Context(), c, *receipt); !errors.Is(err, ErrOwnership) {
		t.Fatalf("got %v, want ErrOwnership for a pod of another owner", err)
	}
	k.pods = []json.RawMessage{pod("Succeeded", receipt.UID)}
	if done, err := p.Remove(t.Context(), c, *receipt); !done || err != nil {
		t.Fatalf("done=%v err=%v with finished pods", done, err)
	}
}

func TestMatchesContract(t *testing.T) {
	cases := []struct {
		key      string
		expected any
		actual   any
		want     bool
	}{
		{"memory", "1Gi", "1024Mi", true},
		{"memory", "1Gi", "1G", false},
		{"cpu", "500m", 0.5, true},
		{"cpu", "2", "2000m", true},
		{"cpu", "bogus", "bogus", false},
		{"image", "a:1", "a:1", true},
		{"image", "a:1", "a:2", false},
		{"replicas", float64(1), float64(1), true},
		{"", []any{"a", "b"}, []any{"a"}, false},
		{"", map[string]any{"a": "1"}, map[string]any{"a": "1", "defaulted": "x"}, true},
		{"", map[string]any{"a": "1"}, map[string]any{}, false},
	}
	for _, tc := range cases {
		if got := matchesContract(tc.expected, tc.actual, tc.key); got != tc.want {
			t.Errorf("matchesContract(%v, %v, %q) = %v, want %v", tc.expected, tc.actual, tc.key, got, tc.want)
		}
	}
}

func TestSageMakerVerify(t *testing.T) {
	for name, tc := range map[string]struct {
		edit  func(s *FakeSageMaker, p *SageMakerProvider)
		check string
		want  string
	}{
		"healthy":            {func(*FakeSageMaker, *SageMakerProvider) {}, "", ""},
		"static credentials": {func(s *FakeSageMaker, _ *SageMakerProvider) { s.Ident.Method = "shared-credentials-file" }, "workload_identity", "credentials_not_renewable"},
		"wrong account":      {func(s *FakeSageMaker, _ *SageMakerProvider) { s.Ident.Account = "999999999999" }, "workload_identity", "identity_mismatch"},
		"wrong role": {func(s *FakeSageMaker, _ *SageMakerProvider) {
			s.Ident.ARN = "arn:aws:sts::123456789012:assumed-role/admin/x"
		}, "workload_identity", "identity_mismatch"},
		"public bucket":   {func(s *FakeSageMaker, _ *SageMakerProvider) { s.Bucket_.BlockPublicPolicy = false }, "public_access_block", "public_access_not_blocked"},
		"unencrypted":     {func(s *FakeSageMaker, _ *SageMakerProvider) { s.Bucket_.Encryption = nil }, "encryption", "not_encrypted"},
		"weak encryption": {func(s *FakeSageMaker, _ *SageMakerProvider) { s.Bucket_.Encryption = []string{"aws:kms", "none"} }, "encryption", "not_encrypted"},
		"wrong region":    {func(s *FakeSageMaker, _ *SageMakerProvider) { s.Bucket_.Region = "eu-west-1" }, "bucket_region", "bucket_region_mismatch"},
		"customer bucket": {func(s *FakeSageMaker, p *SageMakerProvider) {
			p.Config.CustomerOwned = true
			s.BucketErr = &APIError{Code: "AccessDenied", HTTPStatus: 403}
		}, "bucket_owner", "bucket_owner_mismatch"},
		"throttled": {func(s *FakeSageMaker, _ *SageMakerProvider) {
			s.BucketErr = &APIError{Code: "ThrottlingException", HTTPStatus: 400}
		}, "bucket_region", "unreachable"},
	} {
		t.Run(name, func(t *testing.T) {
			s := NewFakeSageMaker()
			p := newSM(s)
			tc.edit(s, p)
			checks := checkMap(p.Verify(t.Context()))
			if len(checks) != 5 {
				t.Fatalf("checks = %v, want the five of the Python operator", checks)
			}
			for n, c := range checks {
				switch {
				case tc.check == "":
					if !c.OK {
						t.Fatalf("%s failed: %+v", n, c)
					}
				case n == tc.check:
					if c.OK || c.Detail != tc.want {
						t.Fatalf("%s = %+v, want failing with %q", n, c, tc.want)
					}
				}
			}
		})
	}
}

// Check details are fixed codes. Provider error text can name customer
// resources and never reaches the report.
func TestSageMakerVerifyNeverLeaksProviderText(t *testing.T) {
	s := NewFakeSageMaker()
	s.BucketErr = errors.New("AccessDenied: arn:aws:s3:::acme-customer-secret-bucket is not authorized")
	for _, c := range newSM(s).Verify(t.Context()) {
		if strings.Contains(c.Detail, "acme") || strings.Contains(c.Detail, "arn:") {
			t.Fatalf("check %+v leaks provider text", c)
		}
	}
}

func TestSageMakerCreateClassification(t *testing.T) {
	c := smContract(t, "r", Training, TrainingJob, "fc-r-training", after(time.Hour))
	for name, tc := range map[string]struct {
		err       error
		rejected  bool
		invalid   bool
		ambiguous bool
	}{
		"quota first try":  {err: &APIError{Code: "ResourceLimitExceeded", HTTPStatus: 400}, rejected: true},
		"throttled":        {err: &APIError{Code: "ThrottlingException", HTTPStatus: 400}, rejected: true},
		"quota retried":    {err: &APIError{Code: "ResourceLimitExceeded", HTTPStatus: 400, Retries: 1}, ambiguous: true},
		"internal failure": {err: &APIError{Code: "InternalFailure", HTTPStatus: 500}, ambiguous: true},
		"conflict":         {err: &APIError{Code: "ConflictException", HTTPStatus: 409}, ambiguous: true},
		"network":          {err: errors.New("connection reset"), ambiguous: true},
		"validation":       {err: &APIError{Code: "ValidationException", HTTPStatus: 400}, invalid: true},
	} {
		t.Run(name, func(t *testing.T) {
			s := NewFakeSageMaker()
			s.CreateErr = tc.err
			err := newSM(s).Create(t.Context(), c)
			got := map[string]bool{"rejected": errors.Is(err, ErrRejected), "invalid": errors.Is(err, ErrInvalid)}
			if got["rejected"] != tc.rejected || got["invalid"] != tc.invalid || (tc.ambiguous && (got["rejected"] || got["invalid"] || err == nil)) {
				t.Fatalf("err = %v, want rejected=%v invalid=%v ambiguous=%v", err, tc.rejected, tc.invalid, tc.ambiguous)
			}
		})
	}
	s := NewFakeSageMaker()
	p := newSM(s)
	p.Config.WritesEnabled = false
	if err := p.Create(t.Context(), c); !errors.Is(err, ErrDisabled) || s.CreateCalls != 0 {
		t.Fatalf("got %v, calls %d", err, s.CreateCalls)
	}
	s.Ident.Method = "environment"
	p.Config.WritesEnabled = true
	if err := p.Create(t.Context(), c); !errors.Is(err, ErrInvalid) || s.CreateCalls != 0 {
		t.Fatalf("static credentials must not allocate: %v, calls %d", err, s.CreateCalls)
	}
}

func TestSageMakerTagsAndOwnership(t *testing.T) {
	s := NewFakeSageMaker()
	p := newSM(s)
	c := smContract(t, "r", Training, TrainingJob, "fc-r-training", after(time.Hour))
	must(t, p.Create(t.Context(), c))
	r, err := p.Find(t.Context(), c)
	must(t, err)
	if r == nil {
		t.Fatal("not found")
	}
	other := c
	other.RunID = "someone-else"
	if _, err := p.Find(t.Context(), other); !errors.Is(err, ErrOwnership) {
		t.Fatalf("got %v, want ErrOwnership for a run that does not own the name", err)
	}
	if _, err := p.Remove(t.Context(), other, *r); !errors.Is(err, ErrOwnership) || len(s.Actions) != 0 {
		t.Fatalf("got %v, actions %v: removed a resource another run owns", err, s.Actions)
	}
}

func TestSageMakerObserveTraining(t *testing.T) {
	s := NewFakeSageMaker()
	p := newSM(s)
	c := smContract(t, "r", Training, TrainingJob, "fc-r-training", after(time.Hour))
	must(t, p.Create(t.Context(), c))
	r, err := p.Find(t.Context(), c)
	must(t, err)
	observe := func() (State, error) { return p.Observe(t.Context(), c, *r) }
	set := func(fn func(*SMResource)) { s.Mutate(TrainingJob, c.Name, fn) }

	set(func(x *SMResource) { x.SecondaryStatus = "Training" })
	if st, err := observe(); err != nil || st.Phase != PhaseRunning || st.Detail != "optimizing" {
		t.Fatalf("%+v %v", st, err)
	}
	set(func(x *SMResource) { x.Status = "Failed" })
	if st, err := observe(); err != nil || st.Phase != PhaseFailed {
		t.Fatalf("%+v %v", st, err)
	}
	seconds := int64(900)
	set(func(x *SMResource) {
		x.Status, x.InstanceType, x.InstanceCount, x.BillableSeconds = "Completed", "ml.g6.xlarge", 1, &seconds
	})
	st, err := observe()
	if err != nil || st.Phase != PhaseSucceeded || st.Usage == nil || st.Usage.Seconds != 900 {
		t.Fatalf("%+v %v, want succeeded with 900 billable seconds", st, err)
	}
	// Another instance type than requested is a placement failure, not success.
	set(func(x *SMResource) { x.InstanceType = "ml.p5.48xlarge" })
	if _, err := observe(); !errors.Is(err, ErrPlacement) {
		t.Fatalf("got %v, want ErrPlacement", err)
	}
	// A retained worker keeps billing and is never expected.
	set(func(x *SMResource) { x.InstanceType = "ml.g6.xlarge"; x.KeepAliveSeconds = 600 })
	if _, err := observe(); !errors.Is(err, ErrPlacement) {
		t.Fatalf("got %v, want ErrPlacement for a warm pool", err)
	}
}

func TestSageMakerObserveEndpoint(t *testing.T) {
	s := NewFakeSageMaker()
	p := newSM(s)
	c := smContract(t, "r", Candidate, Endpoint, "fc-r-endpoint", after(time.Hour))
	must(t, p.Create(t.Context(), c))
	r, err := p.Find(t.Context(), c)
	must(t, err)
	for _, tc := range []struct {
		edit  func(*SMResource)
		phase Phase
		code  string
	}{
		{func(x *SMResource) { x.Status = "Creating" }, PhasePending, "allocating"},
		{func(x *SMResource) { x.Instances = []Instance{{Current: 1}} }, PhasePending, "loading_model"},
		{func(x *SMResource) { x.Status = "InService" }, PhaseRunning, "ready"},
		{func(x *SMResource) {
			x.Status, x.FailureReason = "Failed", "ResourceLimitExceeded for acme-private-name"
		}, PhaseFailed, "quota_exceeded"},
		{func(x *SMResource) { x.FailureReason = "InsufficientInstanceCapacity" }, PhaseFailed, "capacity_unavailable"},
		{func(x *SMResource) { x.FailureReason = "could not download model from s3://acme/private" }, PhaseFailed, "model_download_failed"},
		{func(x *SMResource) { x.FailureReason = "container failed the health check" }, PhaseFailed, "health_check_failed"},
		{func(x *SMResource) { x.FailureReason = "something with s3://acme/private" }, PhaseFailed, "startup_failed"},
	} {
		s.Mutate(Endpoint, c.Name, tc.edit)
		st, err := p.Observe(t.Context(), c, *r)
		if err != nil || st.Phase != tc.phase || st.Detail != tc.code {
			t.Fatalf("got %+v %v, want %s %s", st, err, tc.phase, tc.code)
		}
	}
}

func TestSageMakerRemove(t *testing.T) {
	deadline := after(time.Hour)
	setup := func(kind string, edit func(*SMResource)) (*FakeSageMaker, *SageMakerProvider, Contract, Receipt) {
		s := NewFakeSageMaker()
		p := newSM(s)
		c := smContract(t, "r", Training, kind, "fc-r-x", deadline)
		must(t, p.Create(t.Context(), c))
		r, err := p.Find(t.Context(), c)
		must(t, err)
		s.Mutate(kind, c.Name, edit)
		return s, p, c, *r
	}
	t.Run("running job is stopped, then confirmed", func(t *testing.T) {
		s, p, c, r := setup(TrainingJob, func(*SMResource) {})
		if done, err := p.Remove(t.Context(), c, r); done || err != nil {
			t.Fatalf("done=%v err=%v", done, err)
		}
		if done, err := p.Remove(t.Context(), c, r); !done || err != nil {
			t.Fatalf("stopped job with no warm pool: done=%v err=%v, want confirmed", done, err)
		}

		if len(s.Actions) != 1 || s.Actions[0] != "stop:fc-r-x" {
			t.Fatalf("actions = %v", s.Actions)
		}
	})
	t.Run("finished job without warm pool is gone", func(t *testing.T) {
		_, p, c, r := setup(TrainingJob, func(x *SMResource) { x.Status = "Completed" })
		if done, err := p.Remove(t.Context(), c, r); !done || err != nil {
			t.Fatalf("done=%v err=%v", done, err)
		}
	})
	t.Run("warm pool is ended", func(t *testing.T) {
		s, p, c, r := setup(TrainingJob, func(x *SMResource) {
			x.Status, x.KeepAliveSeconds, x.WarmPool = "Completed", 600, &WarmPool{Status: "Available"}
		})
		if done, err := p.Remove(t.Context(), c, r); done || err != nil {
			t.Fatalf("done=%v err=%v", done, err)
		}
		if len(s.Actions) != 1 || s.Actions[0] != "endwarm:fc-r-x" {
			t.Fatalf("actions = %v", s.Actions)
		}
		if done, err := p.Remove(t.Context(), c, r); !done || err != nil {
			t.Fatalf("after ending the pool: done=%v err=%v", done, err)
		}
	})
	t.Run("a reused warm pool is left alone", func(t *testing.T) {
		s, p, c, r := setup(TrainingJob, func(x *SMResource) {
			x.Status, x.KeepAliveSeconds, x.WarmPool = "Completed", 600, &WarmPool{Status: "Available", ReusedByJob: "another"}
		})
		if done, err := p.Remove(t.Context(), c, r); done || err != nil || len(s.Actions) != 0 {
			t.Fatalf("done=%v err=%v actions=%v", done, err, s.Actions)
		}
	})
	t.Run("endpoint is deleted once", func(t *testing.T) {
		s, p, c, r := setup(Endpoint, func(x *SMResource) { x.Status = "InService" })
		must(t, func() error { _, err := p.Remove(t.Context(), c, r); return err }())
		if done, err := p.Remove(t.Context(), c, r); !done || err != nil {
			t.Fatalf("done=%v err=%v", done, err)
		}
		if len(s.Actions) != 1 {
			t.Fatalf("actions = %v", s.Actions)
		}
	})
	t.Run("an endpoint that is deleting is not deleted again", func(t *testing.T) {
		s, p, c, r := setup(Endpoint, func(x *SMResource) { x.Status = "Deleting" })
		if done, err := p.Remove(t.Context(), c, r); done || err != nil || len(s.Actions) != 0 {
			t.Fatalf("done=%v err=%v actions=%v", done, err, s.Actions)
		}
	})
}

func TestLocalProvider(t *testing.T) {
	sup := NewFakeSupervisor()
	l := &LocalProvider{Supervisor: sup, Enabled: true}
	c := Contract{Target: Local, RunID: "r", Role: Candidate, Kind: "Process", Name: "candidate", Deadline: after(time.Hour)}

	l.Policy.CloudOnly = true
	if err := l.Create(t.Context(), c); !errors.Is(err, ErrPolicy) || !strings.Contains(err.Error(), CloudRequired) || sup.Starts != 0 {
		t.Fatalf("got %v starts %d, want the cloud-only refusal and no worker", err, sup.Starts)
	}
	if got := checkMap(l.Verify(t.Context())); got["local_policy"].OK || got["local_policy"].Detail != "cloud_only" {
		t.Fatalf("checks = %+v", got)
	}
	l.Policy.CloudOnly = false
	l.Enabled = false
	if err := l.Create(t.Context(), c); !errors.Is(err, ErrInvalid) || sup.Starts != 0 {
		t.Fatalf("got %v: local compute must be explicitly configured", err)
	}
	l.Enabled = true

	must(t, l.Create(t.Context(), c))
	r, err := l.Find(t.Context(), c)
	must(t, err)
	if st, err := l.Observe(t.Context(), c, *r); err != nil || st.Phase != PhaseRunning {
		t.Fatalf("%+v %v", st, err)
	}
	// A worker that ended without a receipt is an unknown outcome.
	sup.Phase["r/candidate"] = WorkerUnknown
	if _, err := l.Find(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("got %v", err)
	}
	sup.StopTo = WorkerUnknown
	if done, err := l.Remove(t.Context(), c, *r); done || err == nil {
		t.Fatalf("done=%v err=%v: an unconfirmed termination is never reported as gone", done, err)
	}
	sup.StopTo = WorkerSucceeded
	if done, err := l.Remove(t.Context(), c, *r); !done || err != nil {
		t.Fatalf("done=%v err=%v", done, err)
	}
	if _, err := l.Remove(t.Context(), Contract{RunID: "r", Role: Candidate, Deadline: time.Now()}, *r); !errors.Is(err, ErrOwnership) {
		t.Fatalf("got %v, want ErrOwnership for a receipt of another contract", err)
	}
}

func TestRegistryCatalog(t *testing.T) {
	all := map[Target]Provider{Local: &LocalProvider{Enabled: true}, Kubernetes: newKube(NewFakeKube()), SageMaker: newSM(NewFakeSageMaker())}
	availability := func(c Catalog) map[Target]bool {
		m := map[Target]bool{}
		for _, e := range c.Targets {
			m[e.Target] = e.Available
		}
		return m
	}

	open := (&Registry{Providers: all}).Catalog()
	if !open.Available || open.Reason != "" || len(open.Targets) != 3 {
		t.Fatalf("catalog = %+v", open)
	}
	if got := availability(open); !got[Local] || !got[Kubernetes] || !got[SageMaker] {
		t.Fatalf("availability = %v", got)
	}

	cloudOnly := (&Registry{Policy: Policy{CloudOnly: true}, Providers: all}).Catalog()
	if got := availability(cloudOnly); got[Local] || got[Kubernetes] || !got[SageMaker] || !cloudOnly.Available {
		t.Fatalf("cloud-only availability = %v", got)
	}
	for _, e := range cloudOnly.Targets {
		if e.Target == Local && e.Reason != CloudRequired {
			t.Fatalf("local reason = %q", e.Reason)
		}
	}
	if cloudOnly.Targets[0].Target != SageMaker {
		t.Fatalf("available targets come first, got %v", cloudOnly.Targets)
	}

	blocked := (&Registry{Policy: Policy{CloudOnly: true}, Providers: map[Target]Provider{Local: all[Local]}}).Catalog()
	if blocked.Available || blocked.Reason != CloudRequired {
		t.Fatalf("catalog = %+v, want unavailable with the cloud-required reason", blocked)
	}
	none := (&Registry{}).Catalog()
	if none.Available || none.Reason != "Managed compute is not configured" || len(none.Targets) != 3 {
		t.Fatalf("catalog = %+v", none)
	}
	raw, err := json.Marshal(open)
	must(t, err)
	if !strings.Contains(string(raw), `"checks":["workload_identity"`) {
		t.Fatalf("catalog JSON lacks the check names: %s", raw)
	}
}

type slowProvider struct {
	Provider
	entered chan struct{}
	release chan struct{}
}

func (s *slowProvider) Verify(ctx context.Context) []Check {
	close(s.entered)
	<-s.release
	return []Check{{Name: "workload_identity", OK: true}}
}

func TestRegistryVerifyRunsOneCheckAtATime(t *testing.T) {
	slow := &slowProvider{Provider: newSM(NewFakeSageMaker()), entered: make(chan struct{}), release: make(chan struct{})}
	reg := &Registry{Providers: map[Target]Provider{SageMaker: slow, Kubernetes: newKube(NewFakeKube())}}
	result := make(chan ConnectionReport, 1)
	go func() {
		r, err := reg.Verify(t.Context(), SageMaker)
		must(t, err)
		result <- r
	}()
	<-slow.entered
	if _, err := reg.Verify(t.Context(), Kubernetes); !errors.Is(err, ErrBusy) {
		t.Fatalf("got %v, want ErrBusy while a check runs", err)
	}
	close(slow.release)
	if r := <-result; !r.OK || r.Target != SageMaker {
		t.Fatalf("report = %+v", r)
	}
	if r, err := reg.Verify(t.Context(), Kubernetes); err != nil || !r.OK {
		t.Fatalf("report = %+v %v", r, err)
	}
	if _, err := reg.Verify(t.Context(), Local); !errors.Is(err, ErrNoTarget) {
		t.Fatalf("got %v, want ErrNoTarget", err)
	}
}

func TestRegistryVerifyReportsFailure(t *testing.T) {
	s := NewFakeSageMaker()
	s.Bucket_.Encryption = nil
	reg := &Registry{Providers: map[Target]Provider{SageMaker: newSM(s)}}
	r, err := reg.Verify(t.Context(), SageMaker)
	must(t, err)
	if r.OK {
		t.Fatalf("report = %+v, want a failing check", r)
	}
	m := checkMap(r.Checks)
	if m["encryption"].OK || !m["workload_identity"].OK {
		t.Fatalf("checks = %+v", m)
	}
}
