package compute

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"
)

// FakeKube is an in-memory cluster. It records every create and delete so
// tests can prove how many allocations a sequence of retries made.
type FakeKube struct {
	mu      sync.Mutex
	objects map[string]map[string]any // "Kind/name" -> object
	pods    []json.RawMessage
	next    int

	Creates     map[string]int // create calls that reached the cluster, by name
	Deleted     []string       // "Kind/name@uid"
	CreateCalls int

	// LoseReply applies the create but returns an error, like a dropped response.
	LoseReply bool
	// Hide makes this many reads of a name answer "absent" after it exists.
	Hide map[string]int
	// FailCreate refuses a create without applying it.
	FailCreate map[string]error
	// Unreachable fails every call.
	Unreachable bool
	// Block, when set, holds every create until it is closed.
	Block   chan struct{}
	Started chan struct{}
}

func NewFakeKube() *FakeKube {
	k := &FakeKube{objects: map[string]map[string]any{}, Creates: map[string]int{}, Hide: map[string]int{}, FailCreate: map[string]error{}}
	k.Put("Namespace", "tenant-ns", map[string]any{"metadata": map[string]any{"labels": map[string]any{labelTenant: "home"}}})
	k.Put("PersistentVolumeClaim", "shared", map[string]any{
		"spec":   map[string]any{"accessModes": []any{"ReadWriteMany"}},
		"status": map[string]any{"phase": "Bound"},
	})
	return k
}

func objKey(kind, name string) string { return kind + "/" + name }

// Put stores an object, filling in kind, name and a UID.
func (k *FakeKube) Put(kind, name string, o map[string]any) {
	k.mu.Lock()
	defer k.mu.Unlock()
	k.put(kind, name, o)
}

func (k *FakeKube) put(kind, name string, o map[string]any) {
	k.next++
	o["kind"] = kind
	meta, _ := o["metadata"].(map[string]any)
	if meta == nil {
		meta = map[string]any{}
	}
	meta["name"] = name
	if meta["uid"] == nil {
		meta["uid"] = fmt.Sprintf("uid-%d", k.next)
	}
	o["metadata"] = meta
	k.objects[objKey(kind, name)] = o
}

// Mutate edits a stored object in place.
func (k *FakeKube) Mutate(kind, name string, fn func(o map[string]any)) {
	k.mu.Lock()
	defer k.mu.Unlock()
	fn(k.objects[objKey(kind, name)])
}

func (k *FakeKube) Has(kind, name string) bool {
	k.mu.Lock()
	defer k.mu.Unlock()
	_, ok := k.objects[objKey(kind, name)]
	return ok
}

func (k *FakeKube) Count() (n int) {
	k.mu.Lock()
	defer k.mu.Unlock()
	for key := range k.objects {
		if !strings.HasPrefix(key, "Namespace/") && !strings.HasPrefix(key, "PersistentVolumeClaim/") {
			n++
		}
	}
	return n
}

func (k *FakeKube) TotalCreates() (n int) {
	k.mu.Lock()
	defer k.mu.Unlock()
	for _, c := range k.Creates {
		n += c
	}
	return n
}

func (k *FakeKube) Get(ctx context.Context, kind, name string) (json.RawMessage, error) {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.Unreachable {
		return nil, ErrUnreachable
	}
	o, ok := k.objects[objKey(kind, name)]
	if !ok {
		return nil, nil
	}
	if k.Hide[name] > 0 {
		k.Hide[name]--
		return nil, nil
	}
	return json.Marshal(o)
}

func (k *FakeKube) Create(ctx context.Context, manifest json.RawMessage) error {
	k.mu.Lock()
	k.CreateCalls++
	block, started := k.Block, k.Started
	k.mu.Unlock()
	if started != nil {
		select {
		case started <- struct{}{}:
		default:
		}
	}
	if block != nil {
		<-block
	}
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.Unreachable {
		return ErrUnreachable
	}
	var o map[string]any
	if err := json.Unmarshal(manifest, &o); err != nil {
		return err
	}
	meta := o["metadata"].(map[string]any)
	kind, name := o["kind"].(string), meta["name"].(string)
	if err := k.FailCreate[name]; err != nil {
		return err
	}
	if _, exists := k.objects[objKey(kind, name)]; exists {
		return errors.New("AlreadyExists")
	}
	k.Creates[name]++
	k.put(kind, name, o)
	if k.LoseReply {
		return errors.New("connection reset by peer")
	}
	return nil
}

func (k *FakeKube) Delete(ctx context.Context, kind, name, uid string) error {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.Unreachable {
		return ErrUnreachable
	}
	o, ok := k.objects[objKey(kind, name)]
	if !ok {
		return nil
	}
	if o["metadata"].(map[string]any)["uid"] != uid {
		return errors.New("Precondition failed: UID in precondition does not match")
	}
	delete(k.objects, objKey(kind, name))
	k.Deleted = append(k.Deleted, fmt.Sprintf("%s/%s@%s", kind, name, uid))
	return nil
}

func (k *FakeKube) Pods(ctx context.Context, selector string) ([]json.RawMessage, error) {
	k.mu.Lock()
	defer k.mu.Unlock()
	return k.pods, nil
}

// FakeSageMaker is an in-memory AWS account.
type FakeSageMaker struct {
	mu        sync.Mutex
	resources map[string]*SMResource
	nextARN   int

	Ident   Identity
	Bucket_ BucketInfo
	// BucketErr fails the bucket read.
	BucketErr error
	// CreateErr is returned by Create. With Apply the resource is created
	// first, so the answer is a lost reply.
	CreateErr error
	Apply     bool
	// CreateErrFor overrides CreateErr for one kind.
	CreateErrFor map[string]error
	// Hide makes this many describes of a name answer "absent" after it exists.
	Hide map[string]int
	// Block holds every create until closed; Started is signaled when one waits.
	Block   chan struct{}
	Started chan struct{}

	Creates     map[string]int
	CreateCalls int
	Actions     []string // "stop:name", "delete:Kind/name", "endwarm:name"
}

func NewFakeSageMaker() *FakeSageMaker {
	return &FakeSageMaker{
		resources: map[string]*SMResource{}, Hide: map[string]int{}, Creates: map[string]int{}, CreateErrFor: map[string]error{},
		Ident: Identity{Account: "123456789012", ARN: "arn:aws:sts::123456789012:assumed-role/faraday-worker/session-1", Method: "container-role"},
		Bucket_: BucketInfo{
			Region: "us-east-1", BlockPublicAcls: true, IgnorePublicAcls: true, BlockPublicPolicy: true, RestrictPublicBuckets: true,
			Encryption: []string{"aws:kms"},
		},
	}
}

func smKey(kind, name string) string { return kind + "/" + name }

func (s *FakeSageMaker) Identity(ctx context.Context) (Identity, error) { return s.Ident, nil }

func (s *FakeSageMaker) Bucket(ctx context.Context, owner string) (BucketInfo, error) {
	return s.Bucket_, s.BucketErr
}

// Set stores or replaces a resource.
func (s *FakeSageMaker) Set(kind, name string, r *SMResource) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if r.ARN == "" {
		s.nextARN++
		r.ARN = fmt.Sprintf("arn:aws:sagemaker:us-east-1:123456789012:%s/%s-%d", strings.ToLower(kind), name, s.nextARN)
	}
	s.resources[smKey(kind, name)] = r
}

func (s *FakeSageMaker) Mutate(kind, name string, fn func(r *SMResource)) {
	s.mu.Lock()
	defer s.mu.Unlock()
	fn(s.resources[smKey(kind, name)])
}

func (s *FakeSageMaker) Has(kind, name string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	_, ok := s.resources[smKey(kind, name)]
	return ok
}

func (s *FakeSageMaker) Count() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.resources)
}

func (s *FakeSageMaker) TotalCreates() (n int) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, c := range s.Creates {
		n += c
	}
	return n
}

func (s *FakeSageMaker) Describe(ctx context.Context, kind, name string) (*SMResource, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	r, ok := s.resources[smKey(kind, name)]
	if !ok {
		return nil, nil
	}
	if s.Hide[name] > 0 {
		s.Hide[name]--
		return nil, nil
	}
	copy := *r
	return &copy, nil
}

func (s *FakeSageMaker) Create(ctx context.Context, kind, name string, request json.RawMessage, tags map[string]string) error {
	s.mu.Lock()
	s.CreateCalls++
	block, started := s.Block, s.Started
	s.mu.Unlock()
	if started != nil {
		select {
		case started <- struct{}{}:
		default:
		}
	}
	if block != nil {
		<-block
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	err := s.CreateErr
	if e, ok := s.CreateErrFor[kind]; ok {
		err = e
	}
	if err != nil && !s.Apply {
		return err
	}
	if _, exists := s.resources[smKey(kind, name)]; exists {
		return &APIError{Code: "ResourceInUse", HTTPStatus: 400}
	}
	s.Creates[name]++
	s.nextARN++
	status := "InProgress"
	if kind == Endpoint {
		status = "Creating"
	}
	s.resources[smKey(kind, name)] = &SMResource{
		ARN:    fmt.Sprintf("arn:aws:sagemaker:us-east-1:123456789012:%s/%s-%d", strings.ToLower(kind), name, s.nextARN),
		Status: status, Tags: tags,
	}
	return err
}

func (s *FakeSageMaker) StopTrainingJob(ctx context.Context, name string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.Actions = append(s.Actions, "stop:"+name)
	if r, ok := s.resources[smKey(TrainingJob, name)]; ok {
		r.Status = "Stopped"
	}
	return nil
}

func (s *FakeSageMaker) Delete(ctx context.Context, kind, name string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.Actions = append(s.Actions, "delete:"+smKey(kind, name))
	delete(s.resources, smKey(kind, name))
	return nil
}

func (s *FakeSageMaker) EndWarmPool(ctx context.Context, name string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.Actions = append(s.Actions, "endwarm:"+name)
	if r, ok := s.resources[smKey(TrainingJob, name)]; ok {
		r.KeepAliveSeconds = 0
		r.WarmPool = &WarmPool{Status: "Terminated"}
	}
	return nil
}

// FakeSupervisor is a local worker supervisor.
type FakeSupervisor struct {
	mu     sync.Mutex
	Phase  map[string]WorkerPhase // run/role
	Starts int
	Stops  int
	// StartErr is returned by Start. With StartApplies the worker starts first.
	StartErr     error
	StartApplies bool
	// StopTo is the phase a Stop observes.
	StopTo WorkerPhase
}

func NewFakeSupervisor() *FakeSupervisor {
	return &FakeSupervisor{Phase: map[string]WorkerPhase{}, StopTo: WorkerSucceeded}
}

func (f *FakeSupervisor) Observe(ctx context.Context, runID string, role Role) (WorkerPhase, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if p, ok := f.Phase[runID+"/"+string(role)]; ok {
		return p, nil
	}
	return WorkerAbsent, nil
}

func (f *FakeSupervisor) Start(ctx context.Context, c Contract) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.Starts++
	if f.StartErr != nil && !f.StartApplies {
		return f.StartErr
	}
	f.Phase[c.RunID+"/"+string(c.Role)] = WorkerRunning
	return f.StartErr
}

func (f *FakeSupervisor) Stop(ctx context.Context, runID string, role Role) (WorkerPhase, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.Stops++
	f.Phase[runID+"/"+string(role)] = f.StopTo
	return f.StopTo, nil
}

func after(d time.Duration) time.Time { return time.Now().Add(d) }
