// Package runs orchestrates one managed training run from admission to a
// registered checkpoint: it checks the plan, holds the budget, submits the
// provider resource, follows its progress, honors cancellation, and publishes
// the verified checkpoint.
//
// It adds no new way to spend money or allocate compute. Both safety rules
// come from the packages it connects:
//
//   - Money. The hold is one row of managed_compute_holds, inserted in the
//     transaction that admits the run, and settled by one conditional update
//     that carries the revision it read. Neither operator's budget needs to
//     know this package exists.
//   - Compute. The provider is only reached through compute.Manager, whose
//     journal makes a second create impossible, however many times and from
//     however many workers a step is repeated.
//
// What this package adds is that every step is repeatable. A run's position is
// its phase in run_orders; each transition applies only to the revision it
// read and only for the job claim that holds the run. A worker that dies
// between any two steps leaves a run the next worker continues, and a worker
// that was presumed dead cannot change anything after its job moved on.
package runs

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
)

// Limits on a plan. The money limit is the Python request limit.
const (
	maxHoldMicro    = int64(1_000_000) * 1_000_000
	maxDeadline     = 7 * 24 * 3600
	maxNameLength   = 128
	maxSpecBytes    = 256 << 10
	maxBindingBytes = 16 << 10
)

// Plan is everything a run is allowed to do, sealed at admission. Its digest
// is part of the run's identity: the same request key with a different plan is
// refused, never merged.
type Plan struct {
	Project string         `json:"project"`
	Profile string         `json:"profile"`
	Target  compute.Target `json:"target"`
	// MaxTrainingUSD is the most the run may spend. It is held in full at
	// admission and stays held until a measured charge settles it.
	MaxTrainingUSD string `json:"max_training_usd"`
	// The approved storage ceiling and its monthly allowance are separate
	// from compute. Omit zeroes to preserve digests for unarchived runs.
	ArchiveBytes        int64 `json:"archive_bytes,omitempty"`
	ArchiveReserveMicro int64 `json:"archive_reserve_micro,omitempty"`
	// DeadlineSeconds bounds training from admission. The provider contract
	// carries the resulting deadline, so it is fixed once.
	DeadlineSeconds int `json:"deadline_seconds"`
	// Binding names what the run may train: method, dataset and base model
	// digests and the step limit. The finished artifact must match it exactly.
	Binding json.RawMessage `json:"binding"`
	// Resource is the provider's own document for the training resource.
	Resource Resource `json:"resource"`
}

// Resource is the provider resource that does the training. Its name is
// derived from the run, never chosen by the plan.
type Resource struct {
	Kind string          `json:"kind"`
	Spec json.RawMessage `json:"spec"`
}

// binding is the part of a TrainingBinding this package reads.
type binding struct {
	Method        string `json:"method"`
	DatasetSHA256 string `json:"dataset_sha256"`
	BaseModelSHA  string `json:"base_model_sha256"`
	MaxSteps      int64  `json:"max_steps"`
}

func isDigest(s string) bool {
	if len(s) != 64 {
		return false
	}
	for _, r := range s {
		if !(r >= '0' && r <= '9' || r >= 'a' && r <= 'f') {
			return false
		}
	}
	return true
}

func parseBinding(raw json.RawMessage) (binding, error) {
	var b binding
	if err := json.Unmarshal(raw, &b); err != nil {
		return b, errors.New("binding must be a JSON object")
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(raw, &fields) != nil || fields == nil {
		return b, errors.New("binding must be a JSON object")
	}
	switch {
	case b.Method == "":
		return b, errors.New("binding needs a method")
	case !isDigest(b.DatasetSHA256) || !isDigest(b.BaseModelSHA):
		return b, errors.New("binding needs dataset_sha256 and base_model_sha256 digests")
	case b.MaxSteps < 1:
		return b, errors.New("binding needs a positive max_steps")
	}
	return b, nil
}

func plainName(s string) bool {
	if s == "" || len(s) > maxNameLength || !utf8.ValidString(s) || strings.TrimSpace(s) != s {
		return false
	}
	for _, r := range s {
		if unicode.IsControl(r) {
			return false
		}
	}
	return true
}

// Check validates a plan and returns the microdollars it holds. Every refusal
// is a message the caller may show.
func (p Plan) Check() (holdMicro int64, err error) {
	switch {
	case !plainName(p.Project):
		return 0, errors.New("plan needs a project name")
	case !plainName(p.Profile):
		return 0, errors.New("plan needs a compute profile name")
	case !p.Target.Valid():
		return 0, fmt.Errorf("compute target %q is not supported", p.Target)
	case p.ArchiveBytes < 0 || p.ArchiveBytes > 64<<30 || p.ArchiveReserveMicro < 0 || (p.ArchiveBytes == 0 && p.ArchiveReserveMicro != 0):
		return 0, errors.New("invalid checkpoint storage allowance")
	case p.DeadlineSeconds < 1 || p.DeadlineSeconds > maxDeadline:
		return 0, fmt.Errorf("deadline_seconds must be between 1 and %d", maxDeadline)
	case p.Resource.Kind == "" || len(p.Resource.Kind) > 64:
		return 0, errors.New("plan needs a resource kind")
	case len(p.Resource.Spec) == 0 || len(p.Resource.Spec) > maxSpecBytes || !isObject(p.Resource.Spec):
		return 0, errors.New("resource spec must be a JSON object")
	case len(p.Binding) == 0 || len(p.Binding) > maxBindingBytes:
		return 0, errors.New("binding must be a JSON object")
	}
	if _, err := parseBinding(p.Binding); err != nil {
		return 0, err
	}
	micro, err := budget.CeilMicro(p.MaxTrainingUSD)
	if err != nil || micro < 1 || micro > maxHoldMicro {
		return 0, errors.New("max_training_usd must be a positive amount of at most 1000000 USD")
	}
	return micro, nil
}

func isObject(raw json.RawMessage) bool {
	var m map[string]json.RawMessage
	return json.Unmarshal(raw, &m) == nil && m != nil
}

// canonical encodes a value with sorted keys and no insignificant whitespace,
// and keeps numbers as written, the way Python's json.dumps(sort_keys=True,
// ensure_ascii=False, separators=(",", ":")) does.
func canonical(v any) ([]byte, error) {
	var generic any
	switch t := v.(type) {
	case json.RawMessage:
		if err := decodeNumbers(t, &generic); err != nil {
			return nil, err
		}
	default:
		raw, err := json.Marshal(v)
		if err != nil {
			return nil, err
		}
		if err := decodeNumbers(raw, &generic); err != nil {
			return nil, err
		}
	}
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(generic); err != nil {
		return nil, err
	}
	out := bytes.TrimSuffix(b.Bytes(), []byte("\n"))
	// Go escapes the line separators that Python leaves as characters.
	out = bytes.ReplaceAll(out, []byte(`\u2028`), []byte("\u2028"))
	out = bytes.ReplaceAll(out, []byte(`\u2029`), []byte("\u2029"))
	return out, nil
}

func decodeNumbers(raw []byte, into *any) error {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if err := dec.Decode(into); err != nil {
		return err
	}
	if _, err := dec.Token(); err == nil {
		return errors.New("trailing data after the JSON value")
	}
	return nil
}

func sha(b []byte) string {
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

// Digest identifies the plan.
func (p Plan) Digest() (string, error) {
	b, err := canonical(p)
	if err != nil {
		return "", err
	}
	return sha(b), nil
}

// Inputs are the approved inputs a run may train on, from its sealed binding.
type Inputs struct {
	Method          string
	DatasetSHA256   string
	BaseModelSHA256 string
	MaxSteps        int64
}

// Inputs returns what the run is bound to. It fails only for a plan that
// admission would have refused.
func (o Order) Inputs() (Inputs, error) {
	b, err := parseBinding(o.Plan.Binding)
	if err != nil {
		return Inputs{}, err
	}
	return Inputs{Method: b.Method, DatasetSHA256: b.DatasetSHA256, BaseModelSHA256: b.BaseModelSHA, MaxSteps: b.MaxSteps}, nil
}

// Canonical encodes JSON the way the Python operator does for digests: sorted
// keys, no insignificant whitespace, numbers as written.
func Canonical(raw []byte) ([]byte, error) { return canonical(json.RawMessage(raw)) }

// Digest is the SHA-256 of b as lower-case hex.
func Digest(b []byte) string { return sha(b) }
