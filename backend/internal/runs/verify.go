package runs

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"syscall"
	"unicode/utf8"
)

// Artifact is a verified training result: what a checkpoint is registered from.
type Artifact struct {
	// SHA256 is the training receipt's own digest, the checkpoint's identity.
	SHA256 string
	// AdapterSHA256 is the digest of the adapter's file listing.
	AdapterSHA256 string
	Kind          string
	Files         map[string]File
	// Archive is set by the Archiver, never by a Verifier.
	Archive *Archive
}

// File is one verified file.
type File struct {
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
}

// Verifier checks the files a finished training resource left behind against
// the run's plan. A refusal means the artifact must not be published. An error
// wrapping ErrTransient says nothing about the files (the disk could not be
// read right now) and is retried.
type Verifier interface {
	Verify(ctx context.Context, o Order) (Artifact, error)
}

// ErrTransient marks a verification failure that a retry may cure.
var ErrTransient = errors.New("could not read the training output; will retry")

// refused is an artifact that must not be published.
type refused string

func (r refused) Error() string { return string(r) }

const (
	receiptFile      = "training-artifact.json"
	maxReceiptBytes  = 1 << 20
	maxAdapterFiles  = 16
	receiptKeyCount  = 8
	adapterConfig    = "adapter_config.json"
	adapterWeights   = "adapter_model.safetensors"
	adapterExtraFile = "README.md"
)

// FolderVerifier verifies the output a training worker wrote under
// Root/<run id>/output: the training receipt, and the adapter files it lists.
// It applies the checks of the Python verifier (training_artifact) that decide
// whether a checkpoint may exist:
//
//   - the receipt is a bounded regular file whose own digest matches its body;
//   - its binding is the plan's binding and its training evidence matches the
//     authorized method, dataset, base model and step limit;
//   - the adapter directory holds exactly the adapter files the receipt lists,
//     with the digests it lists; a link, a special file or an extra file is
//     refused.
type FolderVerifier struct{ Root string }

func (f FolderVerifier) Verify(ctx context.Context, o Order) (Artifact, error) {
	folder := filepath.Join(f.Root, o.ID, "output")
	for _, dir := range []string{filepath.Join(f.Root, o.ID), folder, filepath.Join(folder, "adapter")} {
		if err := realDir(dir); err != nil {
			return Artifact{}, err
		}
	}
	manifest, err := readReceipt(folder)
	if err != nil {
		return Artifact{}, err
	}
	bind, err := parseBinding(o.Plan.Binding)
	if err != nil {
		return Artifact{}, refused("plan binding is invalid")
	}
	want, err := canonical(o.Plan.Binding)
	if err != nil {
		return Artifact{}, refused("plan binding is invalid")
	}
	got, err := canonical(manifest["binding"])
	if err != nil || !bytes.Equal(want, got) {
		return Artifact{}, refused("Training artifact does not match the authorized run")
	}
	training, _ := manifest["training"].(map[string]any)
	steps, ok := asInt(training["steps"])
	if !ok || steps < 0 || steps > bind.MaxSteps ||
		training["method"] != bind.Method || training["dataset_sha256"] != bind.DatasetSHA256 ||
		training["base_model_sha256"] != bind.BaseModelSHA {
		return Artifact{}, refused("Training evidence does not match the authorized inputs and step limit")
	}
	kind := "causal-lm"
	if bind.Method == "reward" {
		kind = "reward-model"
	}
	if v, ok := asInt(manifest["schema_version"]); !ok || v != 1 || manifest["state"] != "requires_evaluation" || manifest["kind"] != kind {
		return Artifact{}, refused("Training artifact does not match the authorized run")
	}
	adapter, err := adapterSnapshot(filepath.Join(folder, "adapter"))
	if err != nil {
		return Artifact{}, err
	}
	have, err := canonical(adapter)
	if err != nil {
		return Artifact{}, err
	}
	listed, err := canonical(manifest["adapter"])
	if err != nil || !bytes.Equal(have, listed) {
		return Artifact{}, refused("Exported adapter files changed")
	}
	files := map[string]File{}
	for name, entry := range adapter["files"].(map[string]any) {
		e := entry.(map[string]any)
		files[name] = File{SHA256: e["sha256"].(string), Bytes: e["bytes"].(int64)}
	}
	return Artifact{
		SHA256: manifest["sha256"].(string), AdapterSHA256: adapter["sha256"].(string),
		Kind: kind, Files: files,
	}, nil
}

// realDir refuses a missing directory, and one that is a link.
func realDir(path string) error {
	info, err := os.Lstat(path)
	if err != nil {
		return transient(err)
	}
	if !info.IsDir() {
		return refused("Use real directories and files, not symbolic links")
	}
	return nil
}

func asInt(v any) (int64, bool) {
	n, ok := v.(json.Number)
	if !ok {
		return 0, false
	}
	i, err := n.Int64()
	return i, err == nil
}

// transient wraps an I/O failure so the job is retried instead of the run failed.
func transient(err error) error {
	if errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ELOOP) || errors.Is(err, syscall.ENOTDIR) {
		return refused("Training output is missing or is not a plain file")
	}
	return fmt.Errorf("%w: %v", ErrTransient, err)
}

func readReceipt(folder string) (map[string]any, error) {
	manifest, _, err := readReceiptBytes(folder)
	return manifest, err
}

// ReadReceipt reads and checks a finished run's training receipt in
// folder (a run's output directory) and returns the exact bytes that were
// checked with the digest the receipt declares for itself.
func ReadReceipt(folder string) (raw []byte, sha256 string, err error) {
	manifest, raw, err := readReceiptBytes(folder)
	if err != nil {
		return nil, "", err
	}
	return raw, manifest["sha256"].(string), nil
}

func readReceiptBytes(folder string) (map[string]any, []byte, error) {
	f, err := os.OpenFile(filepath.Join(folder, receiptFile), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, nil, transient(err)
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, nil, transient(err)
	}
	if !info.Mode().IsRegular() {
		return nil, nil, refused("Training artifact manifest must be a regular file")
	}
	content, err := io.ReadAll(io.LimitReader(f, maxReceiptBytes+1))
	if err != nil {
		return nil, nil, transient(err)
	}
	if len(content) > maxReceiptBytes {
		return nil, nil, refused("Training artifact manifest exceeds 1 MiB")
	}
	if !utf8.Valid(content) {
		return nil, nil, refused("Invalid training artifact manifest")
	}
	var generic any
	if err := decodeNumbers(content, &generic); err != nil {
		return nil, nil, refused("Invalid training artifact manifest")
	}
	manifest, ok := generic.(map[string]any)
	if !ok || len(manifest) != receiptKeyCount {
		return nil, nil, refused("Invalid training artifact manifest")
	}
	for _, key := range []string{"schema_version", "kind", "state", "binding", "training", "model", "adapter", "sha256"} {
		if _, present := manifest[key]; !present {
			return nil, nil, refused("Invalid training artifact manifest")
		}
	}
	body := map[string]any{}
	for k, v := range manifest {
		if k != "sha256" {
			body[k] = v
		}
	}
	encoded, err := canonical(body)
	if err != nil {
		return nil, nil, refused("Invalid training artifact manifest")
	}
	if declared, _ := manifest["sha256"].(string); !isDigest(declared) || sha(encoded) != declared {
		return nil, nil, refused("Training artifact identity mismatch")
	}
	return manifest, content, nil
}

// adapterSnapshot hashes the adapter directory the way training_artifact does.
func adapterSnapshot(dir string) (map[string]any, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, transient(err)
	}
	if len(entries) > maxAdapterFiles {
		return nil, refused("Use one complete LoRA adapter with safetensors weights")
	}
	names := map[string]bool{}
	for _, e := range entries {
		names[e.Name()] = true
		if e.Name() != adapterConfig && e.Name() != adapterWeights && e.Name() != adapterExtraFile {
			return nil, refused("Use one complete LoRA adapter with safetensors weights")
		}
	}
	if !names[adapterConfig] || !names[adapterWeights] {
		return nil, refused("Use one complete LoRA adapter with safetensors weights")
	}
	sorted := make([]string, 0, len(names))
	for n := range names {
		sorted = append(sorted, n)
	}
	sort.Strings(sorted)
	files := map[string]any{}
	for _, name := range sorted {
		digest, size, err := regularDigest(filepath.Join(dir, name))
		if err != nil {
			return nil, err
		}
		files[name] = map[string]any{"sha256": digest, "bytes": size}
	}
	body := map[string]any{"format": "peft-safetensors", "files": files}
	encoded, err := canonical(body)
	if err != nil {
		return nil, err
	}
	body["sha256"] = sha(encoded)
	return body, nil
}

// regularDigest hashes a regular file and fails if it changed while it was read.
func regularDigest(path string) (string, int64, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return "", 0, transient(err)
	}
	defer f.Close()
	before, err := f.Stat()
	if err != nil {
		return "", 0, transient(err)
	}
	if !before.Mode().IsRegular() {
		return "", 0, refused("Model inputs must be regular files")
	}
	sum := sha256.New()
	if _, err := io.Copy(sum, f); err != nil {
		return "", 0, transient(err)
	}
	after, err := f.Stat()
	if err != nil {
		return "", 0, transient(err)
	}
	if before.Size() != after.Size() || !before.ModTime().Equal(after.ModTime()) {
		return "", 0, fmt.Errorf("%w: the file changed while it was being read", ErrTransient)
	}
	return hex.EncodeToString(sum.Sum(nil)), after.Size(), nil
}
