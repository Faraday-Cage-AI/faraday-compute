// Package pyexec is the Go side of the Go-to-Python execution contract
// (docs/execution-contract.md). Go owns jobs, leases and artifacts; Python owns
// the training and Harbor code that has not been ported. This package runs one
// job in a short-lived Python worker and turns whatever comes back into either
// a validated result or a coded failure.
//
// The worker is untrusted in the way a network peer is: its output is parsed
// strictly, bounded in size, and never reaches the jobs table unless it is a
// well-formed result for the job's kind.
package pyexec

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strings"
)

// Version is the contract version. A request or event with any other version
// is refused. Adding or renaming a field means a new version.
const Version = 1

// Kind names a job the Python worker can run.
type Kind string

const (
	CPUTrial     Kind = "cpu_trial"
	HarborCheck  Kind = "harbor_check"
	maxArtifacts      = 8
	maxTaskIDs        = 10
	maxDeadline       = 3600
	defaultLimit      = 300
)

// JobKind is the jobs-table kind that carries a Kind.
func (k Kind) JobKind() string { return "python." + string(k) }

// Kinds lists every kind in a stable order.
func Kinds() []Kind { return []Kind{CPUTrial, HarborCheck} }

// Code is a failure code. The set is closed: a worker may report only the
// codes in workerCodes, and the adapter alone reports the rest.
type Code string

const (
	InvalidRequest      Code = "invalid_request"
	UnsupportedContract Code = "unsupported_contract"
	UnsupportedKind     Code = "unsupported_kind"
	ArtifactMissing     Code = "artifact_missing"
	ArtifactMismatch    Code = "artifact_mismatch"
	InputRejected       Code = "input_rejected"
	RuntimeUnavailable  Code = "runtime_unavailable"
	Canceled            Code = "canceled"
	Internal            Code = "internal"
	// Reported only by the adapter, never accepted from a worker.
	Timeout         Code = "timeout"
	WorkerCrashed   Code = "worker_crashed"
	MalformedOutput Code = "malformed_output"
)

var workerCodes = map[Code]bool{
	InvalidRequest: true, UnsupportedContract: true, UnsupportedKind: true,
	ArtifactMissing: true, ArtifactMismatch: true, InputRejected: true,
	RuntimeUnavailable: true, Canceled: true, Internal: true,
}

// Retryable says whether running the same job again can help. A crashed worker
// or a missing runtime may be a host problem; everything else is a property of
// the job or its inputs, and a retry would fail the same way. Canceled and
// timed-out jobs are not retried either: someone asked for the first, and the
// second would only spend the same deadline again.
func (c Code) Retryable() bool { return c == WorkerCrashed || c == RuntimeUnavailable }

// Error is a coded failure. It never carries worker stderr, which may hold
// customer data; the adapter logs that instead.
type Error struct {
	Code    Code
	Message string
	cause   error
}

func (e *Error) Error() string { return fmt.Sprintf("%s: %s", e.Code, e.Message) }

// Unwrap exposes why a canceled or timed-out run stopped, so callers can use
// errors.Is against the jobs package's stop causes.
func (e *Error) Unwrap() error { return e.cause }

func fail(code Code, format string, args ...any) *Error {
	return &Error{Code: code, Message: clip(fmt.Sprintf(format, args...), 500)}
}

func clip(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return strings.ToValidUTF8(s[:n], "") + "…"
}

var (
	digestRE = regexp.MustCompile(`^[a-f0-9]{64}$`)
	stageRE  = regexp.MustCompile(`^[a-z][a-z0-9_]{0,63}$`)
	// The same shapes as Settings.database_schema.
	schemaRE = regexp.MustCompile(`^(home|ws_[0-9a-f]{16}|tmp_[0-9a-f]{16})$`)
)

// ArtifactRef names one stored artifact and the digests it must still have.
// The worker verifies the digests before it reads anything else.
type ArtifactRef struct {
	Kind  string            `json:"kind"`
	ID    string            `json:"id"`
	Files map[string]string `json:"files"`
}

// Limits bounds a run. A zero deadline means five minutes.
type Limits struct {
	DeadlineSeconds int `json:"deadline_seconds,omitempty"`
}

// Spec is the job payload: what to run and on what. It carries no paths, no
// credentials and no job identity; the adapter supplies those.
type Spec struct {
	V         int             `json:"v"`
	Kind      Kind            `json:"kind"`
	Artifacts []ArtifactRef   `json:"artifacts"`
	Inputs    json.RawMessage `json:"inputs"`
	Limits    Limits          `json:"limits,omitempty"`
}

// ParseSpec decodes a job payload strictly and validates it.
func ParseSpec(payload []byte) (Spec, error) {
	var s Spec
	if err := decodeStrict(payload, &s); err != nil {
		return Spec{}, fail(InvalidRequest, "payload is not a valid job spec: %v", err)
	}
	if err := s.Validate(); err != nil {
		return Spec{}, err
	}
	return s, nil
}

// Validate checks the spec's shape. The worker checks it again against the
// real models; this catches a bad job before a process is started for it.
func (s Spec) Validate() error {
	if s.V != Version {
		return fail(UnsupportedContract, "contract version %d is not supported", s.V)
	}
	switch s.Kind {
	case CPUTrial, HarborCheck:
	default:
		return fail(UnsupportedKind, "unknown kind %q", s.Kind)
	}
	if n := len(s.Artifacts); n < 1 || n > maxArtifacts {
		return fail(InvalidRequest, "between 1 and %d artifacts are required", maxArtifacts)
	}
	envs := 0
	for _, a := range s.Artifacts {
		switch a.Kind {
		case "snapshots", "datasets":
		case "environments":
			envs++
		default:
			return fail(InvalidRequest, "artifact kind %q is not recognized", a.Kind)
		}
		if !digestRE.MatchString(a.ID) || len(a.Files) == 0 {
			return fail(InvalidRequest, "artifact references need an id and file digests")
		}
		for name, d := range a.Files {
			if name == "" || !digestRE.MatchString(d) {
				return fail(InvalidRequest, "artifact file digests must be SHA-256 hex")
			}
		}
	}
	if envs != 1 {
		return fail(InvalidRequest, "reference exactly one environment")
	}
	if d := s.Limits.DeadlineSeconds; d < 0 || d > maxDeadline {
		return fail(InvalidRequest, "deadline_seconds must be between 1 and %d", maxDeadline)
	}
	var inputs map[string]json.RawMessage
	if err := json.Unmarshal(s.Inputs, &inputs); err != nil || inputs == nil {
		return fail(InvalidRequest, "inputs must be a JSON object")
	}
	return validateInputs(s.Kind, s.Inputs)
}

// Deadline is the run's wall-clock limit in seconds.
func (s Spec) Deadline() int {
	if s.Limits.DeadlineSeconds > 0 {
		return s.Limits.DeadlineSeconds
	}
	return defaultLimit
}

func validateInputs(k Kind, raw json.RawMessage) error {
	switch k {
	case CPUTrial:
		var in struct {
			ExpectedDev string  `json:"expected_dev_sha256"`
			Mode        string  `json:"mode"`
			Approved    bool    `json:"approved"`
			Examples    *bool   `json:"include_examples"`
			Probe       *string `json:"probe"`
		}
		if err := decodeStrict(raw, &in); err != nil {
			return fail(InvalidRequest, "cpu_trial inputs: %v", err)
		}
		if !digestRE.MatchString(in.ExpectedDev) || (in.Mode != "records" && in.Mode != "labels") || !in.Approved {
			return fail(InvalidRequest, "cpu_trial needs expected_dev_sha256, mode records|labels and approved=true")
		}
	case HarborCheck:
		var in struct {
			Split   string   `json:"split"`
			TaskIDs []string `json:"task_ids"`
		}
		if err := decodeStrict(raw, &in); err != nil {
			return fail(InvalidRequest, "harbor_check inputs: %v", err)
		}
		seen := map[string]bool{}
		for _, id := range in.TaskIDs {
			if id == "" || seen[id] {
				return fail(InvalidRequest, "task_ids must be distinct and non-empty")
			}
			seen[id] = true
		}
		if (in.Split != "train" && in.Split != "dev" && in.Split != "test") ||
			len(in.TaskIDs) < 1 || len(in.TaskIDs) > maxTaskIDs {
			return fail(InvalidRequest, "harbor_check needs a split and 1 to %d task_ids", maxTaskIDs)
		}
	}
	return nil
}

// Identity says which claim a run belongs to. The worker echoes nothing back
// from it; it exists so a stale request file can be traced to its claim.
type Identity struct {
	JobID      string
	Generation int64
	Attempt    int
}

// request is the file the worker reads. Go writes it; Python never writes one.
type request struct {
	V          int             `json:"v"`
	Kind       Kind            `json:"kind"`
	JobID      string          `json:"job_id"`
	Generation int64           `json:"generation"`
	Attempt    int             `json:"attempt"`
	Tenant     string          `json:"tenant"`
	DataDir    string          `json:"data_dir"`
	Artifacts  []ArtifactRef   `json:"artifacts"`
	Inputs     json.RawMessage `json:"inputs"`
	Limits     Limits          `json:"limits"`
}

// Progress is one progress event: Completed of Total steps of the named stage
// are done. Completed never decreases within a run.
type Progress struct {
	Seq       int
	Stage     string
	Completed int
	Total     int
	Message   string
}

// wire is every field any event may carry. Unknown fields are malformed.
type wire struct {
	V         *int            `json:"v"`
	Type      string          `json:"type"`
	Seq       *int            `json:"seq"`
	Stage     *string         `json:"stage"`
	Completed *int            `json:"completed"`
	Total     *int            `json:"total"`
	Message   *string         `json:"message"`
	Result    json.RawMessage `json:"result"`
	Code      *string         `json:"code"`
}

func decodeStrict(b []byte, v any) error {
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		return err
	}
	// Only a clean end of input is acceptable: more JSON and garbage both fail.
	if _, err := dec.Token(); !errors.Is(err, io.EOF) {
		return errors.New("trailing data after the JSON value")
	}
	return nil
}
