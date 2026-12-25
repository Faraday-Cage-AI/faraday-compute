package compute

import (
	"encoding/json"
	"errors"
	"fmt"
	"testing"
	"time"
)

// trainingJob is a paid SageMaker contract with its guard.
func trainingJob(t *testing.T, run string, deadline time.Time) Contract {
	t.Helper()
	return smContract(t, run, Training, TrainingJob, "fc-"+run+"-training", deadline)
}

// The stop schedule exists, is enabled and fires at the deadline before the
// paid create is sent: a crash right after the create still leaves a stop.
func TestSageMakerGuardIsArmedBeforePaidCreate(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	c := trainingJob(t, "g1", deadline)
	var armed *ScheduleInfo
	r.sm.BeforeCreate = func(kind, name string) {
		if kind != TrainingJob {
			return
		}
		res, err := r.sm.Describe(t.Context(), Schedule, name)
		if err == nil && res != nil {
			armed = res.Schedule
		}
	}
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if armed == nil {
		t.Fatal("no schedule existed when the training job was created")
	}
	if armed.State != "ENABLED" || armed.Expression != atExpression(deadline) || armed.Timezone != "UTC" || !armed.FlexibleWindowOff {
		t.Fatalf("schedule = %+v", armed)
	}
	var input map[string]string
	must(t, json.Unmarshal([]byte(armed.Input), &input))
	if input["TrainingJobName"] != c.Name || armed.TargetARN != "arn:aws:scheduler:::aws-sdk:sagemaker:stopTrainingJob" ||
		armed.RoleARN != "arn:aws:iam::123456789012:role/faraday-cleanup" {
		t.Fatalf("schedule action = %+v", armed)
	}
	res, _ := r.sm.Describe(t.Context(), Schedule, c.Name)
	if res.Tags[LabelRun] != "g1" || res.Tags[LabelRole] != "training" || res.Tags[AnnotationHash] == "" {
		t.Fatalf("schedule identity = %v", res.Tags)
	}
}

// An endpoint is protected by a delete, not a stop.
func TestSageMakerEndpointGuardDeletesTheEndpoint(t *testing.T) {
	r := newRig(t)
	c := smContract(t, "g2", Candidate, Endpoint, "fc-g2-endpoint", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	res, _ := r.sm.Describe(t.Context(), Schedule, c.Name)
	if res == nil || res.Schedule.TargetARN != "arn:aws:scheduler:::aws-sdk:sagemaker:deleteEndpoint" ||
		res.Schedule.Input != `{"EndpointName":"fc-g2-endpoint"}` {
		t.Fatalf("schedule = %+v", res)
	}
	// Free resources get no schedule.
	free := smContract(t, "g2", Candidate, Model, "fc-g2-model", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), free); err != nil || r.sm.Has(Schedule, "fc-g2-model") {
		t.Fatalf("model: %v, schedule=%v", err, r.sm.Has(Schedule, "fc-g2-model"))
	}
}

// A schedule that is not exactly the operator's is never trusted, and nothing
// paid is created behind it.
func TestPaidCreateIsRefusedBehindABadGuard(t *testing.T) {
	deadline := after(time.Hour)
	cases := map[string]struct {
		change func(res *SMResource)
		want   error
	}{
		"disabled":       {func(res *SMResource) { res.Schedule.State = "DISABLED" }, ErrGuard},
		"wrong time":     {func(res *SMResource) { res.Schedule.Expression = atExpression(deadline.Add(time.Hour)) }, ErrGuard},
		"wrong timezone": {func(res *SMResource) { res.Schedule.Timezone = "America/New_York" }, ErrGuard},
		"flexible":       {func(res *SMResource) { res.Schedule.FlexibleWindowOff = false }, ErrGuard},
		"other action": {func(res *SMResource) {
			res.Schedule.TargetARN = "arn:aws:scheduler:::aws-sdk:sagemaker:describeTrainingJob"
		}, ErrGuard},
		"other role":       {func(res *SMResource) { res.Schedule.RoleARN = "arn:aws:iam::123456789012:role/admin" }, ErrGuard},
		"other target":     {func(res *SMResource) { res.Schedule.Input = `{"TrainingJobName":"someone-elses-job"}` }, ErrGuard},
		"short retries":    {func(res *SMResource) { res.Schedule.RetryMaxAgeSecond = 60 }, ErrGuard},
		"foreign run":      {func(res *SMResource) { res.Tags[LabelRun] = "other" }, ErrOwnership},
		"foreign contract": {func(res *SMResource) { res.Tags[AnnotationHash] = "0000" }, ErrOwnership},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			c := trainingJob(t, "g3", deadline)
			// The operator arms it once, then something outside changes it.
			guard, err := r.m.Providers[SageMaker].(Guarded).Guard(c)
			must(t, err)
			if _, err := r.m.Provision(t.Context(), *guard); err != nil {
				t.Fatal(err)
			}
			r.sm.Mutate(Schedule, c.Name, tc.change)
			_, err = r.m.Provision(t.Context(), c)
			if !errors.Is(err, tc.want) {
				t.Fatalf("got %v, want %v", err, tc.want)
			}
			if n := r.sm.AttemptsOf(TrainingJob, c.Name); n != 0 {
				t.Fatalf("the paid job was sent %d times behind a bad guard", n)
			}
		})
	}
}

func TestPaidCreateNeedsAStopScheduleRole(t *testing.T) {
	r := newRig(t)
	r.m.Providers[SageMaker].(*SageMakerProvider).Config.CleanupRoleARN = ""
	c := trainingJob(t, "g4", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrGuard) {
		t.Fatalf("got %v, want ErrGuard", err)
	}
	if r.sm.CreateCalls != 0 {
		t.Fatalf("%d creates were sent without a stop schedule", r.sm.CreateCalls)
	}
}

func TestTrainingJobNeedsAMaximumRuntime(t *testing.T) {
	r := newRig(t)
	c := trainingJob(t, "g5", after(time.Hour))
	c.Spec = rawJSON(t, map[string]any{"ResourceConfig": map[string]any{"InstanceType": "ml.g6.xlarge", "InstanceCount": 1}})
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrGuard) {
		t.Fatalf("got %v, want ErrGuard", err)
	}
	if r.sm.AttemptsOf(TrainingJob, c.Name) != 0 {
		t.Fatal("a job with no runtime limit was sent")
	}
}

// A lost reply on the schedule's create never reaches the paid create, and a
// fresh process finds the schedule by name instead of making another.
func TestLostGuardReplyNeverLeadsToADuplicateOrAnUnguardedJob(t *testing.T) {
	r := newRig(t)
	c := trainingJob(t, "g6", after(time.Hour))
	r.sm.CreateErrFor[Schedule] = errors.New("read tcp: connection reset")
	r.sm.Apply = true
	r.sm.Hide["Schedule/"+c.Name] = 1
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("got %v, want an unknown outcome", err)
	}
	if r.sm.AttemptsOf(TrainingJob, c.Name) != 0 {
		t.Fatal("the paid job was sent although the guard was unconfirmed")
	}
	delete(r.sm.CreateErrFor, Schedule)
	r.sm.Apply = false
	// A restarted process: a new Manager over the same journal and account.
	if _, err := r.manager().Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if r.sm.CreatedOf(Schedule, c.Name) != 1 || r.sm.CreatedOf(TrainingJob, c.Name) != 1 {
		t.Fatalf("schedule creates %d job creates %d, want 1 and 1", r.sm.CreatedOf(Schedule, c.Name), r.sm.CreatedOf(TrainingJob, c.Name))
	}
}

// A lost reply on the paid create keeps the stop armed and is never repeated.
func TestLostPaidReplyKeepsTheGuard(t *testing.T) {
	r := newRig(t)
	c := trainingJob(t, "g7", after(time.Hour))
	r.sm.CreateErrFor[TrainingJob] = errors.New("timeout")
	r.sm.Apply = true
	r.sm.Hide[c.Name] = 1
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("got %v", err)
	}
	delete(r.sm.CreateErrFor, TrainingJob)
	if _, err := r.manager().Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if r.sm.AttemptsOf(TrainingJob, c.Name) != 1 || r.sm.CreatedOf(Schedule, c.Name) != 1 {
		t.Fatalf("job attempts %d schedule creates %d", r.sm.AttemptsOf(TrainingJob, c.Name), r.sm.CreatedOf(Schedule, c.Name))
	}
	if !r.sm.Has(Schedule, c.Name) {
		t.Fatal("the guard is gone")
	}
}

// While the job runs, a schedule that disappears or changes is noticed, and a
// restarted process proves it again before trusting the earlier check.
func TestGuardLostWhileRunning(t *testing.T) {
	r := newRig(t)
	r.m.GuardInterval = time.Hour
	c := trainingJob(t, "g8", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if _, err := r.m.Observe(t.Context(), "g8", c.Kind, c.Name); err != nil {
		t.Fatal(err)
	}
	r.sm.Mutate(Schedule, c.Name, func(res *SMResource) { res.Schedule.State = "DISABLED" })
	// Inside the interval this process does not read the schedule again.
	if _, err := r.m.Observe(t.Context(), "g8", c.Kind, c.Name); err != nil {
		t.Fatalf("within the interval: %v", err)
	}
	// A restart has no memory of the earlier check.
	restarted := r.manager()
	restarted.GuardInterval = time.Hour
	if _, err := restarted.Observe(t.Context(), "g8", c.Kind, c.Name); !errors.Is(err, ErrGuardLost) {
		t.Fatalf("restarted: %v, want ErrGuardLost", err)
	}
	// And a schedule that is simply gone.
	r.sm.Mutate(Schedule, c.Name, func(res *SMResource) { res.Schedule.State = "ENABLED" })
	delete(r.sm.resources, smKey(Schedule, c.Name))
	if _, err := r.manager().Observe(t.Context(), "g8", c.Kind, c.Name); !errors.Is(err, ErrGuardLost) {
		t.Fatalf("deleted: %v, want ErrGuardLost", err)
	}
}

// Shutdown never removes the stop while the job it protects is not confirmed
// gone, even though the stop's row is the newer one.
func TestShutdownKeepsTheGuardUntilTheJobIsGone(t *testing.T) {
	r := newRig(t)
	c := trainingJob(t, "g9", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	r.sm.Mutate(TrainingJob, c.Name, func(res *SMResource) { res.Status = "InProgress" })
	if done, err := r.m.Shutdown(t.Context(), "g9"); err != nil || done {
		t.Fatalf("done=%v err=%v", done, err)
	}
	if !r.sm.Has(Schedule, c.Name) {
		t.Fatal("the stop schedule was removed while the job was only asked to stop")
	}
	// The job stays "Stopping" for a while: still not gone, still guarded.
	r.sm.Mutate(TrainingJob, c.Name, func(res *SMResource) { res.Status = "Stopping" })
	for range 3 {
		if done, err := r.m.Shutdown(t.Context(), "g9"); err != nil || done {
			t.Fatalf("done=%v err=%v while stopping", done, err)
		}
		if !r.sm.Has(Schedule, c.Name) {
			t.Fatal("the stop schedule was removed while the job was stopping")
		}
	}
	r.sm.Mutate(TrainingJob, c.Name, func(res *SMResource) { res.Status = "Stopped" })
	shutdownUntilDone(t, r.m, "g9")
	if r.sm.Has(Schedule, c.Name) {
		t.Fatal("the schedule outlived the confirmed cleanup")
	}
}

// Usage is evidence only when the job ran on the approved single instance and
// did not bill beyond its own stopping condition.
func TestSageMakerUsageEvidence(t *testing.T) {
	seconds := func(n int64) *int64 { return &n }
	cases := map[string]struct {
		change func(res *SMResource)
		usage  *Usage
		detail string
	}{
		"verified":       {func(res *SMResource) { res.BillableSeconds = seconds(900) }, &Usage{Instance: "ml.g6.xlarge", Seconds: 900}, ""},
		"at the limit":   {func(res *SMResource) { res.BillableSeconds = seconds(2400) }, &Usage{Instance: "ml.g6.xlarge", Seconds: 2400}, ""},
		"over the limit": {func(res *SMResource) { res.BillableSeconds = seconds(2401) }, nil, "usage_exceeds_limit"},
		"missing":        {func(res *SMResource) { res.BillableSeconds = nil }, nil, "usage_unverified"},
		"negative":       {func(res *SMResource) { res.BillableSeconds = seconds(-1) }, nil, "usage_unverified"},
		"two workers":    {func(res *SMResource) { res.BillableSeconds = seconds(10); res.InstanceCount = 2 }, nil, "placement"},
		"unapproved":     {func(res *SMResource) { res.BillableSeconds = seconds(10); res.InstanceType = "ml.p5.48xlarge" }, nil, "placement"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			c := trainingJob(t, "g10", after(time.Hour))
			if _, err := r.m.Provision(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			r.sm.Mutate(TrainingJob, c.Name, func(res *SMResource) {
				res.Status, res.InstanceType, res.InstanceCount = "Completed", "ml.g6.xlarge", 1
				tc.change(res)
			})
			st, err := r.m.Observe(t.Context(), "g10", c.Kind, c.Name)
			if tc.detail == "placement" {
				if !errors.Is(err, ErrPlacement) {
					t.Fatalf("got %v, want ErrPlacement", err)
				}
				return
			}
			if err != nil || st.Phase != PhaseSucceeded || st.Detail != tc.detail {
				t.Fatalf("state %+v err %v, want succeeded with detail %q", st, err, tc.detail)
			}
			if (tc.usage == nil) != (st.Usage == nil) || (tc.usage != nil && *tc.usage != *st.Usage) {
				t.Fatalf("usage = %+v, want %+v", st.Usage, tc.usage)
			}
		})
	}
}

// A timeout on any one read of the schedule, whichever step makes it (the
// lookup, the check after the create, the read-back), says nothing about the
// schedule. The paid create is not sent behind an unread guard, the error is one
// to retry, and the next attempt finishes with one schedule and one job.
func TestGuardReadTimeoutIsRetriedAndNeverTearsTheRunDown(t *testing.T) {
	failedSomewhere := false
	for nth := 1; nth <= 6; nth++ {
		r := newRig(t)
		c := trainingJob(t, "g12", after(time.Hour))
		reads := 0
		r.sm.DescribeHook = func(kind, name string) error {
			if kind != Schedule {
				return nil
			}
			reads++
			if reads == nth {
				return errors.New("context deadline exceeded")
			}
			return nil
		}
		_, err := r.m.Provision(t.Context(), c)
		if err != nil {
			failedSomewhere = true
			if !Retryable(err) || errors.Is(err, ErrGuard) || errors.Is(err, ErrGuardLost) {
				t.Fatalf("read %d: got %v, want a retryable read failure and not a refused guard", nth, err)
			}
			if n := r.sm.AttemptsOf(TrainingJob, c.Name); n != 0 {
				t.Fatalf("read %d: the paid job was sent %d times behind an unread guard", nth, n)
			}
			if _, err := r.m.Provision(t.Context(), c); err != nil {
				t.Fatalf("read %d: retry: %v", nth, err)
			}
		}
		if r.sm.CreatedOf(Schedule, c.Name) != 1 || r.sm.CreatedOf(TrainingJob, c.Name) != 1 || r.sm.AttemptsOf(TrainingJob, c.Name) != 1 {
			t.Fatalf("read %d: schedules %d, jobs %d", nth, r.sm.CreatedOf(Schedule, c.Name), r.sm.CreatedOf(TrainingJob, c.Name))
		}
	}
	if !failedSomewhere {
		t.Fatal("no read of the schedule ever failed")
	}
}

// A read that fails while a job is running is also only "look again".
func TestGuardReadTimeoutWhileRunningIsNotGuardLoss(t *testing.T) {
	r := newRig(t)
	r.m.GuardInterval = time.Nanosecond
	c := trainingJob(t, "g13", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	r.sm.DescribeHook = func(kind, name string) error {
		if kind == Schedule {
			return errors.New("context deadline exceeded")
		}
		return nil
	}
	time.Sleep(time.Millisecond)
	_, err := r.m.Observe(t.Context(), "g13", c.Kind, c.Name)
	if err == nil || errors.Is(err, ErrGuardLost) || errors.Is(err, ErrGuard) {
		t.Fatalf("got %v, want a read failure that is not a lost guard", err)
	}
}

// What the operator remembers about guards ends with the run: a long-lived
// process does not keep an entry for every run it ever drove.
func TestFinishedRunsLeaveNoGuardCheckBehind(t *testing.T) {
	r := newRig(t)
	r.m.GuardInterval = time.Hour
	size := func() int {
		r.m.checks.mu.Lock()
		defer r.m.checks.mu.Unlock()
		return len(r.m.checks.last)
	}
	done := trainingJob(t, "g14", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), done); err != nil {
		t.Fatal(err)
	}
	if size() != 1 {
		t.Fatalf("entries after arming = %d", size())
	}
	secs := int64(60)
	r.sm.Mutate(TrainingJob, done.Name, func(res *SMResource) {
		res.Status, res.InstanceType, res.InstanceCount, res.BillableSeconds = "Completed", "ml.g6.xlarge", 1, &secs
	})
	if _, err := r.m.Observe(t.Context(), "g14", done.Kind, done.Name); err != nil {
		t.Fatal(err)
	}
	if size() != 0 {
		t.Fatalf("entries after the job finished = %d", size())
	}

	stopped := trainingJob(t, "g15", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), stopped); err != nil {
		t.Fatal(err)
	}
	r.sm.Mutate(TrainingJob, stopped.Name, func(res *SMResource) { res.Status = "Stopped" })
	shutdownUntilDone(t, r.m, "g15")
	if size() != 0 {
		t.Fatalf("entries after confirmed cleanup = %d", size())
	}

	// An entry that expired is dropped when it is looked at, not kept.
	k := guardKey{"g16", TrainingJob, "x"}
	r.m.checks.mark(k)
	time.Sleep(2 * time.Millisecond)
	if r.m.checks.fresh(k, time.Millisecond) || size() != 0 {
		t.Fatalf("an expired entry was kept (%d)", size())
	}
}

// A training job trains on its run's staged inputs and nothing else: the
// request that is sent carries exactly those channels.
func TestTrainingJobIsSentWithOnlyItsRunsStagedInputs(t *testing.T) {
	r := newRig(t)
	c := trainingJob(t, "g17", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	var req struct {
		ResourceConfig  struct{ InstanceType string }
		InputDataConfig []struct {
			ChannelName string
			DataSource  struct {
				S3DataSource struct{ S3DataType, S3Uri, S3DataDistributionType string }
			}
		}
	}
	must(t, json.Unmarshal(r.sm.RequestOf(TrainingJob, c.Name), &req))
	if req.ResourceConfig.InstanceType != "ml.g6.xlarge" {
		t.Fatalf("the rest of the request was changed: %+v", req)
	}
	got := map[string]string{}
	for _, ch := range req.InputDataConfig {
		got[ch.ChannelName] = ch.DataSource.S3DataSource.S3Uri
		if ch.DataSource.S3DataSource.S3DataType != "S3Prefix" {
			t.Fatalf("channel %s: %+v", ch.ChannelName, ch.DataSource)
		}
	}
	want := map[string]string{
		"dataset":    "s3://artifacts/runs/g17/inputs/dataset/files/",
		"base_model": "s3://artifacts/runs/g17/inputs/base_model/files/",
	}
	if len(got) != 2 || got["dataset"] != want["dataset"] || got["base_model"] != want["base_model"] {
		t.Fatalf("input channels = %v, want %v", got, want)
	}
}

// A request that names its own inputs could train on data nobody approved or
// staged. It is refused before the stop schedule or the job is created.
func TestRequestThatNamesItsOwnInputsIsRefusedBeforeAnythingIsCreated(t *testing.T) {
	r := newRig(t)
	n := 0
	for name, spec := range map[string]string{
		"another bucket": `{"ResourceConfig":{"InstanceType":"ml.g6.xlarge","InstanceCount":1},"StoppingCondition":{"MaxRuntimeInSeconds":1800},"InputDataConfig":[{"ChannelName":"x","DataSource":{"S3DataSource":{"S3Uri":"s3://other/data/"}}}]}`,
		"empty channels": `{"ResourceConfig":{"InstanceType":"ml.g6.xlarge","InstanceCount":1},"StoppingCondition":{"MaxRuntimeInSeconds":1800},"InputDataConfig":[]}`,
		"not an object":  `[]`,
	} {
		n++
		c := trainingJob(t, fmt.Sprintf("g18-%d", n), after(time.Hour))
		c.Spec = json.RawMessage(spec)
		if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrInvalid) {
			t.Fatalf("%s: got %v, want ErrInvalid", name, err)
		}
		if r.sm.Count() != 0 || r.sm.Calls() != 0 {
			t.Fatalf("%s: %d resources, %d create calls; want nothing", name, r.sm.Count(), r.sm.Calls())
		}
	}
}
