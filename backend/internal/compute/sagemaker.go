package compute

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"
)

// SageMaker resource kinds the lifecycle manages. Schedule is the independent
// stop (an EventBridge Scheduler one-time schedule) that protects a TrainingJob
// or an Endpoint if this operator is gone.
const (
	TrainingJob    = "TrainingJob"
	Endpoint       = "Endpoint"
	EndpointConfig = "EndpointConfig"
	Model          = "Model"
	Schedule       = "Schedule"
)

// APIError is a SageMaker or AWS API refusal, reduced to what decisions need.
// Its text is the error code only: AWS messages can include resource names
// and customer paths.
type APIError struct {
	Code       string
	HTTPStatus int
	// Retries is how many times the SDK retried before giving up. A refusal
	// that took retries may follow an earlier attempt that was accepted.
	Retries int
}

func (e *APIError) Error() string { return "aws: " + e.Code }

var (
	throttling = map[string]bool{"Throttling": true, "ThrottlingException": true, "TooManyRequestsException": true, "RequestLimitExceeded": true}
	transient  = map[string]bool{
		"Throttling": true, "ThrottlingException": true, "TooManyRequestsException": true, "RequestLimitExceeded": true,
		"ServiceUnavailable": true, "ServiceUnavailableException": true, "InternalFailure": true, "InternalError": true,
	}
)

// Identity is the caller as AWS sees it.
type Identity struct {
	Account string
	ARN     string
	// Method is how the credentials were obtained (container-role, iam-role,
	// assume-role-with-web-identity, ...). Only automatically renewed workload
	// credentials are accepted.
	Method string
}

// BucketInfo is the security posture of the artifact bucket.
type BucketInfo struct {
	Region                string
	BlockPublicAcls       bool
	IgnorePublicAcls      bool
	BlockPublicPolicy     bool
	RestrictPublicBuckets bool
	// Encryption lists the default SSE algorithms, one per rule.
	Encryption []string
}

// Instance describes a pool of workers of an endpoint or training job.
type Instance struct{ Current int }

// SMResource is a described SageMaker resource.
type SMResource struct {
	ARN             string
	Status          string
	SecondaryStatus string
	FailureReason   string
	Tags            map[string]string

	// Training jobs.
	InstanceType     string
	InstanceCount    int
	KeepAliveSeconds int
	TrainingPlanARN  string
	WarmPool         *WarmPool
	BillableSeconds  *int64

	// Endpoints.
	Instances []Instance

	// Training job stopping condition, in seconds. Zero means it was not set.
	MaxRuntimeSeconds int
	// Schedules.
	Schedule *ScheduleInfo
}

// ScheduleInfo is a described one-time stop schedule.
type ScheduleInfo struct {
	State             string
	Expression        string
	Timezone          string
	FlexibleWindowOff bool
	ActionAfter       string
	TargetARN         string
	RoleARN           string
	Input             string
	RetryAttempts     int
	RetryMaxAgeSecond int
}

// WarmPool is a training job's retained worker.
type WarmPool struct {
	Status      string
	ReusedByJob string
}

// SageMakerAPI is the AWS account as the lifecycle sees it.
type SageMakerAPI interface {
	Identity(ctx context.Context) (Identity, error)
	// Bucket reads the artifact bucket. With a non-empty expectedOwner the
	// calls carry ExpectedBucketOwner, so a bucket owned by anyone else fails
	// with an AccessDenied *APIError.
	Bucket(ctx context.Context, expectedOwner string) (BucketInfo, error)
	// Describe returns the resource with its tags, or nil when it does not exist.
	Describe(ctx context.Context, kind, name string) (*SMResource, error)
	Create(ctx context.Context, kind, name string, request json.RawMessage, tags map[string]string) error
	StopTrainingJob(ctx context.Context, name string) error
	Delete(ctx context.Context, kind, name string) error
	// EndWarmPool sets the training job's keep-alive period to zero.
	EndWarmPool(ctx context.Context, name string) error
}

// SageMakerConfig is the operator-approved placement.
type SageMakerConfig struct {
	AccountID       string
	Region          string
	Bucket          string
	WorkloadRoleARN string
	// InstanceTypes are the instance types a run may be billed on.
	InstanceTypes []string
	WritesEnabled bool
	// CustomerOwned makes bucket reads assert the account owns the bucket.
	CustomerOwned bool
	// CleanupRoleARN is the role the stop schedule assumes. It may only stop
	// training jobs and delete endpoints. Without it nothing paid is created.
	CleanupRoleARN string
	// CleanupSeconds is how long the schedule keeps retrying a stop that fails.
	CleanupSeconds int
}

// SageMakerProvider runs managed training and serving on SageMaker.
type SageMakerProvider struct {
	API    SageMakerAPI
	Config SageMakerConfig
}

func (s *SageMakerProvider) Target() Target { return SageMaker }

var renewable = map[string]bool{"container-role": true, "iam-role": true, "assume-role-with-web-identity": true}

// problem names the fixed code for a failed read.
func problem(err error) string {
	var ae *APIError
	switch {
	case errors.Is(err, ErrUnreachable):
		return "unreachable"
	case errors.As(err, &ae) && transient[ae.Code]:
		return "unreachable"
	case errors.As(err, &ae) && (ae.Code == "AccessDenied" || ae.Code == "AccessDeniedException"):
		return "access_denied"
	}
	return "unreadable"
}

// checkIdentity proves the credentials are renewed workload credentials of the
// configured account and role. It returns a fixed code, "" when good.
func (s *SageMakerProvider) checkIdentity(ctx context.Context) string {
	id, err := s.API.Identity(ctx)
	if err != nil {
		return problem(err)
	}
	if !renewable[id.Method] {
		return "credentials_not_renewable"
	}
	role := s.Config.WorkloadRoleARN[strings.LastIndex(s.Config.WorkloadRoleARN, "/")+1:]
	pattern := regexp.MustCompile("^arn:aws:sts::" + regexp.QuoteMeta(s.Config.AccountID) + ":assumed-role/" + regexp.QuoteMeta(role) + "/[^/]+$")
	if id.Account != s.Config.AccountID || !pattern.MatchString(id.ARN) {
		return "identity_mismatch"
	}
	return ""
}

// Verify reads the account identity and the artifact bucket. It allocates
// nothing and reports fixed codes only.
func (s *SageMakerProvider) Verify(ctx context.Context) []Check {
	result := func(name, code string) Check { return Check{Name: name, OK: code == "", Detail: code} }
	checks := []Check{result("workload_identity", s.checkIdentity(ctx))}
	owner := ""
	if s.Config.CustomerOwned {
		owner = s.Config.AccountID
	}
	bucket, err := s.API.Bucket(ctx, owner)
	if err != nil {
		code := problem(err)
		ownerCode := code
		if code == "access_denied" && owner != "" {
			ownerCode = "bucket_owner_mismatch"
		}
		return append(checks,
			result("bucket_owner", ownerCode),
			result("bucket_region", code),
			result("public_access_block", code),
			result("encryption", code))
	}
	region := ""
	if bucket.Region != s.Config.Region {
		region = "bucket_region_mismatch"
	}
	block := ""
	if !(bucket.BlockPublicAcls && bucket.IgnorePublicAcls && bucket.BlockPublicPolicy && bucket.RestrictPublicBuckets) {
		block = "public_access_not_blocked"
	}
	encryption := ""
	if len(bucket.Encryption) == 0 {
		encryption = "not_encrypted"
	}
	for _, algorithm := range bucket.Encryption {
		if algorithm != "AES256" && algorithm != "aws:kms" {
			encryption = "not_encrypted"
		}
	}
	return append(checks, result("bucket_owner", ""), result("bucket_region", region),
		result("public_access_block", block), result("encryption", encryption))
}

// The inputs of a training job are the run's own staged, verified inputs and
// nothing else. A request cannot name its own: the operator adds one channel per
// staged input, so a job cannot start on data that was not approved and staged.
const (
	ChannelDataset   = "dataset"
	ChannelBaseModel = "base_model"
)

// StagedInputPrefix is the object-store prefix a run's staged input is under.
// Staging writes its files below it, in "files/".
func StagedInputPrefix(runID, channel string) string {
	return "runs/" + runID + "/inputs/" + channel
}

// StagedInputs says where a training job reads its inputs: the artifact bucket.
func (s *SageMakerProvider) StagedInputs(c Contract) (string, bool) {
	if c.Kind != TrainingJob {
		return "", false
	}
	return "s3://" + s.Config.Bucket, true
}

// request is what is sent to SageMaker: the contract's own request, with the
// run's staged inputs as its only input channels.
func (s *SageMakerProvider) request(c Contract) (json.RawMessage, error) {
	if c.Kind != TrainingJob {
		return c.Spec, nil
	}
	var req map[string]json.RawMessage
	if err := json.Unmarshal(c.Spec, &req); err != nil || req == nil {
		return nil, fmt.Errorf("%w: a training request must be a JSON object", ErrInvalid)
	}
	if _, named := req["InputDataConfig"]; named {
		return nil, fmt.Errorf("%w: a training job trains on its run's staged inputs; a request cannot name its own", ErrInvalid)
	}
	if s.Config.Bucket == "" {
		return nil, fmt.Errorf("%w: no artifact bucket is configured for staged inputs", ErrInvalid)
	}
	type s3Source struct {
		S3DataType             string
		S3Uri                  string
		S3DataDistributionType string
	}
	type channel struct {
		ChannelName string
		DataSource  struct{ S3DataSource s3Source }
	}
	var channels []channel
	for _, name := range []string{ChannelDataset, ChannelBaseModel} {
		ch := channel{ChannelName: name}
		ch.DataSource.S3DataSource = s3Source{
			S3DataType:             "S3Prefix",
			S3Uri:                  "s3://" + s.Config.Bucket + "/" + StagedInputPrefix(c.RunID, name) + "/files/",
			S3DataDistributionType: "FullyReplicated",
		}
		channels = append(channels, ch)
	}
	raw, err := json.Marshal(channels)
	if err != nil {
		return nil, err
	}
	req["InputDataConfig"] = raw
	return json.Marshal(req)
}

func (s *SageMakerProvider) tags(c Contract) map[string]string {
	return map[string]string{LabelRun: c.RunID, LabelRole: string(c.Role), AnnotationHash: c.Digest()}
}

func (s *SageMakerProvider) owned(c Contract, r *SMResource, arn string) error {
	if r.Tags[LabelRun] != c.RunID || r.Tags[LabelRole] != string(c.Role) || r.Tags[AnnotationHash] != c.Digest() {
		return ErrOwnership
	}
	if arn != "" && r.ARN != arn {
		return ErrOwnership
	}
	return nil
}

func (s *SageMakerProvider) Find(ctx context.Context, c Contract) (*Receipt, error) {
	r, err := s.API.Describe(ctx, c.Kind, c.Name)
	if err != nil || r == nil {
		return nil, err
	}
	if err := s.owned(c, r, ""); err != nil {
		return nil, err
	}
	return &Receipt{Kind: c.Kind, Name: c.Name, UID: r.ARN}, nil
}

// Create submits one create. Only a definitive refusal is reported as such:
// quota on the first try, or throttling. Conflicts, transient and network
// errors are ambiguous, because AWS may have accepted the request.
func (s *SageMakerProvider) Create(ctx context.Context, c Contract) error {
	if !s.Config.WritesEnabled {
		return ErrDisabled
	}
	if code := s.checkIdentity(ctx); code != "" {
		if code == "unreachable" {
			return fmt.Errorf("%w: identity check: %w", ErrRejected, ErrUnreachable)
		}
		return fmt.Errorf("%w: identity check: %s", ErrInvalid, code)
	}
	request, err := s.request(c)
	if err != nil {
		return err
	}
	err = s.API.Create(ctx, c.Kind, c.Name, request, s.tags(c))
	var ae *APIError
	if err == nil || !errors.As(err, &ae) {
		return err // accepted, or a network failure whose outcome is unknown
	}
	switch {
	case (c.Kind == TrainingJob || c.Kind == Endpoint) && ae.Code == "ResourceLimitExceeded" && ae.HTTPStatus == 400 && ae.Retries == 0:
		return fmt.Errorf("%w: quota: %w", ErrRejected, err)
	case throttling[ae.Code]:
		return fmt.Errorf("%w: %w", ErrRejected, err)
	case transient[ae.Code], ae.Code == "ConflictException", ae.Code == "ResourceInUse", ae.Code == "ResourceLimitExceeded":
		// ResourceLimitExceeded only gets here after SDK retries: an earlier
		// attempt may have been accepted, so it is not a refusal.
		return err
	}
	return fmt.Errorf("%w: %w", ErrInvalid, err)
}

// endpointFailure reduces a failure reason to a fixed code. AWS errors can
// include private resource names, so the text itself is never kept.
func endpointFailure(reason string) string {
	t := strings.ToLower(reason)
	has := func(words ...string) bool {
		for _, w := range words {
			if strings.Contains(t, w) {
				return true
			}
		}
		return false
	}
	switch {
	case has("quota", "resource limit", "resourcelimitexceeded"):
		return "quota_exceeded"
	case has("insufficient capacity", "insufficientcapacity", "insufficientinstancecapacity", "capacityerror", "not enough capacity"):
		return "capacity_unavailable"
	case has("download") && has("model", "s3"):
		return "model_download_failed"
	case has("health check", "healthcheck"):
		return "health_check_failed"
	}
	return "startup_failed"
}

var trainingStage = map[string]string{
	"Starting": "allocating", "Pending": "allocating", "Downloading": "loading_data",
	"Training": "optimizing", "Uploading": "saving_weights",
}

func (s *SageMakerProvider) approvedInstance(t string) bool {
	for _, a := range s.Config.InstanceTypes {
		if a == t {
			return true
		}
	}
	return false
}

// requestedInstanceType reads ResourceConfig.InstanceType from a training request.
func requestedInstanceType(spec json.RawMessage) string {
	var req struct {
		ResourceConfig struct{ InstanceType string }
	}
	_ = json.Unmarshal(spec, &req)
	return req.ResourceConfig.InstanceType
}

func (s *SageMakerProvider) Observe(ctx context.Context, c Contract, r Receipt) (State, error) {
	res, err := s.API.Describe(ctx, r.Kind, r.Name)
	if err != nil {
		return State{}, err
	}
	if res == nil {
		return State{Phase: PhaseAbsent}, nil
	}
	if err := s.owned(c, res, r.UID); err != nil {
		return State{}, err
	}
	switch r.Kind {
	case TrainingJob:
		return s.observeTraining(c, res)
	case Endpoint:
		return s.observeEndpoint(res), nil
	}
	return State{Phase: PhaseRunning}, nil
}

func (s *SageMakerProvider) observeTraining(c Contract, res *SMResource) (State, error) {
	if res.TrainingPlanARN != "" || res.KeepAliveSeconds > 0 || res.WarmPool != nil {
		return State{}, fmt.Errorf("%w: expected on-demand training without a retained worker", ErrPlacement)
	}
	if res.Status == "Completed" {
		if want := requestedInstanceType(c.Spec); want != "" && (res.InstanceType != want || res.InstanceCount != 1) {
			return State{}, fmt.Errorf("%w: could not verify the selected GPU for training", ErrPlacement)
		}
		st := State{Phase: PhaseSucceeded}
		switch {
		case !s.approvedInstance(res.InstanceType) || res.InstanceCount != 1 || res.BillableSeconds == nil || *res.BillableSeconds < 0:
			st.Detail = "usage_unverified"
		case limit(c.Spec) > 0 && *res.BillableSeconds > int64(limit(c.Spec)):
			// Billable time beyond the stopping condition the run was created
			// with contradicts the contract, so it is not evidence of a charge.
			st.Detail = "usage_exceeds_limit"
		default:
			st.Usage = &Usage{Instance: res.InstanceType, Seconds: *res.BillableSeconds}
		}
		return st, nil
	}
	stage, ok := trainingStage[res.SecondaryStatus]
	if !ok {
		stage = "allocating"
	}
	if res.Status == "InProgress" || res.Status == "Stopping" {
		return State{Phase: PhaseRunning, Detail: stage}, nil
	}
	return State{Phase: PhaseFailed, Detail: stage}, nil
}

func (s *SageMakerProvider) observeEndpoint(res *SMResource) State {
	switch res.Status {
	case "InService":
		return State{Phase: PhaseRunning, Detail: "ready"}
	case "Creating", "Updating", "SystemUpdating":
		// Desired capacity alone does not mean a worker was allocated.
		for _, i := range res.Instances {
			if i.Current > 0 {
				return State{Phase: PhasePending, Detail: "loading_model"}
			}
		}
		return State{Phase: PhasePending, Detail: "allocating"}
	}
	return State{Phase: PhaseFailed, Detail: endpointFailure(res.FailureReason)}
}

// Remove stops or deletes the resource and returns false: only a later call
// that sees it absent (or a terminated warm pool) confirms the shutdown.
func (s *SageMakerProvider) Remove(ctx context.Context, c Contract, r Receipt) (bool, error) {
	res, err := s.API.Describe(ctx, r.Kind, r.Name)
	if err != nil {
		return false, err
	}
	if res == nil {
		return true, nil
	}
	if err := s.owned(c, res, r.UID); err != nil {
		return false, err
	}
	var act func() error
	switch {
	case r.Kind == TrainingJob:
		switch res.Status {
		case "Completed", "Failed", "Stopped":
			// A finished job may still hold a separately billed warm pool. Never
			// follow ReusedByJob or touch another job's worker.
			switch {
			case res.WarmPool == nil:
				return res.KeepAliveSeconds == 0, nil
			case res.WarmPool.Status == "Terminated":
				return true, nil
			case res.WarmPool.Status != "Available" || res.KeepAliveSeconds == 0 || res.WarmPool.ReusedByJob != "":
				return false, nil
			}
			act = func() error { return s.API.EndWarmPool(ctx, r.Name) }
		case "Stopping":
			return false, nil
		default:
			act = func() error { return s.API.StopTrainingJob(ctx, r.Name) }
		}
	case r.Kind == Endpoint && res.Status == "Deleting":
		return false, nil
	default:
		act = func() error { return s.API.Delete(ctx, r.Kind, r.Name) }
	}
	if code := s.checkIdentity(ctx); code != "" {
		return false, fmt.Errorf("identity check before shutdown: %s", code)
	}
	if err := act(); err != nil {
		var ae *APIError
		if errors.As(err, &ae) && (transient[ae.Code] || ae.Code == "ConflictException" || ae.Code == "ResourceInUse" || ae.Code == "ValidationException") {
			// AWS may refuse while the resource is still provisioning. The
			// journal keeps the obligation, so ask again later.
			return false, nil
		}
		return false, err
	}
	return false, nil
}

// limit is the longest the job may bill: its runtime plus the time it may wait.
func limit(spec json.RawMessage) int {
	var req struct {
		StoppingCondition struct {
			MaxRuntimeInSeconds     int
			MaxPendingTimeInSeconds int
		}
	}
	_ = json.Unmarshal(spec, &req)
	if req.StoppingCondition.MaxRuntimeInSeconds <= 0 {
		return 0
	}
	return req.StoppingCondition.MaxRuntimeInSeconds + req.StoppingCondition.MaxPendingTimeInSeconds
}

// Paid reports whether the contract can bill: a training job or an endpoint.
func (s *SageMakerProvider) Paid(c Contract) bool { return c.Kind == TrainingJob || c.Kind == Endpoint }

// IsGuard reports whether the contract is a stop schedule.
func (s *SageMakerProvider) IsGuard(c Contract) bool { return c.Kind == Schedule }

// scheduleRequest is the CreateSchedule request the operator sends. Nothing in
// it comes from the run except the name and the deadline.
type scheduleRequest struct {
	Name                       string
	ClientToken                string
	ScheduleExpression         string
	ScheduleExpressionTimezone string
	FlexibleTimeWindow         struct{ Mode string }
	State                      string
	ActionAfterCompletion      string
	Target                     struct {
		Arn         string
		RoleArn     string
		Input       string
		RetryPolicy struct {
			MaximumRetryAttempts     int
			MaximumEventAgeInSeconds int
		}
	}
}

func atExpression(deadline time.Time) string {
	return "at(" + deadline.UTC().Truncate(time.Second).Format("2006-01-02T15:04:05") + ")"
}

// Guard is the schedule that stops or deletes a paid resource at its deadline.
func (s *SageMakerProvider) Guard(paid Contract) (*Contract, error) {
	if !s.Paid(paid) {
		return nil, nil
	}
	// Refuse a request that could not be sent before anything is created for it.
	if _, err := s.request(paid); err != nil {
		return nil, err
	}
	if s.Config.CleanupRoleARN == "" || s.Config.CleanupSeconds < 60 {
		return nil, fmt.Errorf("%w: no stop schedule role is configured for this account", ErrGuard)
	}
	action, argument := "stopTrainingJob", "TrainingJobName"
	if paid.Kind == Endpoint {
		action, argument = "deleteEndpoint", "EndpointName"
	}
	input, err := json.Marshal(map[string]string{argument: paid.Name})
	if err != nil {
		return nil, err
	}
	token := sha256.Sum256([]byte(paid.Name + "\x00" + paid.Deadline.UTC().Truncate(time.Second).Format(time.RFC3339)))
	var req scheduleRequest
	req.Name = paid.Name
	req.ClientToken = hex.EncodeToString(token[:])
	req.ScheduleExpression = atExpression(paid.Deadline)
	req.ScheduleExpressionTimezone = "UTC"
	req.FlexibleTimeWindow.Mode = "OFF"
	req.State = "ENABLED"
	req.ActionAfterCompletion = "NONE"
	req.Target.Arn = "arn:aws:scheduler:::aws-sdk:sagemaker:" + action
	req.Target.RoleArn = s.Config.CleanupRoleARN
	req.Target.Input = string(input)
	req.Target.RetryPolicy.MaximumRetryAttempts = 185
	req.Target.RetryPolicy.MaximumEventAgeInSeconds = s.Config.CleanupSeconds
	spec, err := json.Marshal(req)
	if err != nil {
		return nil, err
	}
	return &Contract{Target: SageMaker, RunID: paid.RunID, Role: paid.Role, Kind: Schedule, Name: paid.Name, Deadline: paid.Deadline, Spec: spec}, nil
}

// VerifyGuard checks the stop schedule of a paid resource: it exists, carries
// this run's identity, is enabled, fires at the contract's deadline, and calls
// the stop or delete of this resource with the configured role. Before
// dispatch it also requires a stopping condition on a training job, so the job
// ends by itself too.
func (s *SageMakerProvider) VerifyGuard(ctx context.Context, paid Contract, guard *Contract, receipt *Receipt, live bool, now time.Time) error {
	if paid.Kind == TrainingJob {
		var req struct {
			StoppingCondition         struct{ MaxRuntimeInSeconds int }
			EnableManagedSpotTraining bool
		}
		if err := json.Unmarshal(paid.Spec, &req); err != nil || req.StoppingCondition.MaxRuntimeInSeconds <= 0 {
			return fmt.Errorf("%w: a training job needs a maximum runtime", ErrGuard)
		}
		if req.EnableManagedSpotTraining {
			return fmt.Errorf("%w: managed spot training is not allowed", ErrGuard)
		}
	}
	if guard == nil || receipt == nil {
		return fmt.Errorf("%w: a paid resource needs a stop schedule", ErrGuard)
	}
	if !paid.Deadline.After(now) {
		return fmt.Errorf("%w: the deadline has passed", ErrDeadline)
	}
	res, err := s.API.Describe(ctx, Schedule, guard.Name)
	if err != nil {
		return err
	}
	if res == nil {
		return fmt.Errorf("%w: the schedule is gone", ErrGuardLost)
	}
	if err := s.owned(*guard, res, receipt.UID); err != nil {
		return err
	}
	var want scheduleRequest
	if err := json.Unmarshal(guard.Spec, &want); err != nil {
		return err
	}
	have := res.Schedule
	switch {
	case have == nil:
		return fmt.Errorf("%w: the schedule cannot be read", ErrGuardLost)
	case have.State != "ENABLED":
		return fmt.Errorf("%w: the schedule is not enabled", ErrGuardLost)
	case have.Expression != want.ScheduleExpression || have.Timezone != "UTC" || have.Expression != atExpression(paid.Deadline):
		return fmt.Errorf("%w: the schedule fires at another time", ErrGuardLost)
	case !have.FlexibleWindowOff:
		return fmt.Errorf("%w: the schedule has a flexible window", ErrGuardLost)
	case have.TargetARN != want.Target.Arn || have.RoleARN != want.Target.RoleArn || have.RoleARN != s.Config.CleanupRoleARN:
		return fmt.Errorf("%w: the schedule calls another action or role", ErrGuardLost)
	case have.Input != want.Target.Input:
		return fmt.Errorf("%w: the schedule names another resource", ErrGuardLost)
	case have.RetryMaxAgeSecond != want.Target.RetryPolicy.MaximumEventAgeInSeconds || have.RetryAttempts != want.Target.RetryPolicy.MaximumRetryAttempts:
		return fmt.Errorf("%w: the schedule retry policy changed", ErrGuardLost)
	}
	return nil
}
