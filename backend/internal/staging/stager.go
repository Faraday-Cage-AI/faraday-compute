package staging

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"sort"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
)

// ErrStaged means the store holds something other than what was just verified
// and written, so staging stops rather than train on it.
var ErrStaged = errors.New("staged input does not match its verified source")

// Stager implements runs.Stager. It copies a run's approved dataset and base
// model into private storage and proves each copy before the run is submitted.
//
// A step is done only when its completion marker, written last, verifies:
// every file listed in it is present with the digest and size it names. So a
// crash anywhere leaves either a verified input or an incomplete one that the
// next worker repairs, never a marker over missing files.
type Stager struct {
	Source Source
	Store  ObjectStore
	// Owner is the account or volume owner the store must report.
	Owner string
	Log   *slog.Logger
}

func (s *Stager) log() *slog.Logger {
	if s.Log != nil {
		return s.Log
	}
	return slog.Default()
}

// InputPrefix is where a run's input of one kind is staged.
func InputPrefix(runID string, kind Kind) string { return "runs/" + runID + "/inputs/" + string(kind) }

// Location is where the inputs are staged, as a provider names it.
func (s *Stager) Location() string { return s.Store.Location() }

// fileKey is where one staged file lives: under the "files/" folder the provider
// is given as the job's input.
func fileKey(runID string, kind Kind, name string) string {
	return InputPrefix(runID, kind) + "/files/" + name
}

func markerKey(runID string, kind Kind) string { return InputPrefix(runID, kind) + ".manifest.json" }

// marker is the completion record of one staged input.
type marker struct {
	SchemaVersion int                   `json:"schema_version"`
	RunID         string                `json:"run_id"`
	Kind          Kind                  `json:"kind"`
	SourceSHA256  string                `json:"source_sha256"`
	Files         map[string]markerFile `json:"files"`
}

type markerFile struct {
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
}

// classify decides whether a failure is final or worth another try. Only a
// verdict about the data is final; everything else (the network, the disk, the
// database behind the approval check) says nothing about the data.
func classify(ctx context.Context, err error) error {
	switch {
	case err == nil:
		return nil
	case ctx.Err() != nil:
		return err
	case errors.Is(err, runs.ErrTransient):
		return err
	}
	for _, verdict := range []error{ErrNotApproved, ErrInputChanged, ErrNoInput, ErrDigest, ErrPosture, ErrStaged, ErrArchive} {
		if errors.Is(err, verdict) {
			return err
		}
	}
	return fmt.Errorf("%w: %v", runs.ErrTransient, err)
}

// Stage stages the dataset and then the base model of the run.
func (s *Stager) Stage(ctx context.Context, o runs.Order) error {
	in, err := o.Inputs()
	if err != nil {
		return fmt.Errorf("%w: the run's binding is invalid", ErrNoInput)
	}
	if err := requirePosture(ctx, s.Store, s.Owner); err != nil {
		return classify(ctx, err)
	}
	for _, want := range []struct {
		kind Kind
		sha  string
	}{{Dataset, in.DatasetSHA256}, {BaseModel, in.BaseModelSHA256}} {
		if err := s.stageOne(ctx, o.ID, want.kind, want.sha); err != nil {
			return classify(ctx, err)
		}
	}
	return nil
}

func (s *Stager) stageOne(ctx context.Context, runID string, kind Kind, sha string) error {
	// A withdrawn approval stops staging even for an input that is already
	// complete: a retry after a crash must not run on withdrawn data.
	if err := s.Source.Approved(ctx, kind, sha); err != nil {
		return err
	}
	if done, err := s.complete(ctx, runID, kind, sha); err != nil || done {
		return err
	}
	in, err := s.Source.Open(ctx, kind, sha)
	if err != nil {
		return err
	}
	// The marker says "complete". It is removed before any repair, so a crash in
	// the middle never leaves it over files that are being replaced.
	if err := s.Store.Delete(ctx, markerKey(runID, kind)); err != nil {
		return err
	}
	want := marker{SchemaVersion: 1, RunID: runID, Kind: kind, SourceSHA256: sha, Files: map[string]markerFile{}}
	for _, f := range in.Files {
		if err := s.copyFile(ctx, runID, kind, f); err != nil {
			return err
		}
		want.Files[f.Name] = markerFile{SHA256: f.SHA256, Bytes: f.Bytes}
	}
	if err := s.Source.Approved(ctx, kind, sha); err != nil {
		return err
	}
	body, err := json.Marshal(want)
	if err != nil {
		return err
	}
	canon, err := runs.Canonical(body)
	if err != nil {
		return err
	}
	if err := putBytes(ctx, s.Store, markerKey(runID, kind), canon); err != nil {
		return err
	}
	done, err := s.complete(ctx, runID, kind, sha)
	if err != nil {
		return err
	}
	if !done {
		return fmt.Errorf("%w: the completion record did not verify after it was written", ErrStaged)
	}
	s.log().Info("input staged", "run_id", runID, "kind", kind, "files", len(in.Files))
	return nil
}

// complete reports whether the input is staged and verified. A marker that is
// missing, unreadable, for another input, or over a missing or different file
// is "not complete": the input is staged again from the verified source.
func (s *Stager) complete(ctx context.Context, runID string, kind Kind, sha string) (bool, error) {
	r, err := s.Store.Get(ctx, markerKey(runID, kind))
	if errors.Is(err, ErrNotFound) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	raw, err := io.ReadAll(io.LimitReader(r, maxManifestBytes+1))
	r.Close()
	if err != nil {
		return false, err
	}
	var m marker
	if len(raw) > maxManifestBytes || json.Unmarshal(raw, &m) != nil ||
		m.SchemaVersion != 1 || m.RunID != runID || m.Kind != kind || m.SourceSHA256 != sha || len(m.Files) == 0 {
		return false, nil
	}
	names := make([]string, 0, len(m.Files))
	for n := range m.Files {
		names = append(names, n)
	}
	sort.Strings(names)
	for _, n := range names {
		head, err := s.Store.Head(ctx, fileKey(runID, kind, n))
		if err != nil {
			return false, err
		}
		f := m.Files[n]
		if head == nil || head.SHA256 != f.SHA256 || head.Bytes != f.Bytes {
			return false, nil
		}
	}
	return true, nil
}

func (s *Stager) copyFile(ctx context.Context, runID string, kind Kind, f SourceFile) error {
	key := fileKey(runID, kind, f.Name)
	if head, err := s.Store.Head(ctx, key); err != nil {
		return err
	} else if head != nil && head.SHA256 == f.SHA256 && head.Bytes == f.Bytes {
		return nil // an earlier attempt already staged and verified it
	}
	r, err := f.Open()
	if err != nil {
		return err
	}
	defer r.Close()
	if err := s.Store.Put(ctx, key, r, f.Bytes, f.SHA256); err != nil {
		if errors.Is(err, ErrDigest) {
			// The source changed after it was verified.
			return fmt.Errorf("%w: %s changed while it was staged", ErrInputChanged, f.Name)
		}
		return err
	}
	head, err := s.Store.Head(ctx, key)
	if err != nil {
		return err
	}
	if head == nil || head.SHA256 != f.SHA256 || head.Bytes != f.Bytes {
		// Remove what cannot be proven, so nothing unverified stays beside a marker.
		_ = s.Store.Delete(context.WithoutCancel(ctx), key)
		return fmt.Errorf("%w: %s did not verify after it was written", ErrStaged, f.Name)
	}
	return nil
}

func putBytes(ctx context.Context, s ObjectStore, key string, b []byte) error {
	sum := sha256.Sum256(b)
	return s.Put(ctx, key, bytes.NewReader(b), int64(len(b)), hex.EncodeToString(sum[:]))
}
