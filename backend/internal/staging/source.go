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
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"syscall"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
)

// Kind is a kind of approved input.
type Kind string

const (
	Dataset   Kind = "dataset"
	BaseModel Kind = "base_model"
)

var (
	// ErrNotApproved means the input is not approved for training, or its
	// approval was withdrawn.
	ErrNotApproved = errors.New("input is not approved for training")
	// ErrInputChanged means the input on disk is not what its digest names.
	ErrInputChanged = errors.New("input differs from what was approved")
	// ErrNoInput means the approved input does not exist.
	ErrNoInput = errors.New("approved input was not found")
)

// SourceFile is one verified file of an input. Open reads it again; the bytes
// are checked against SHA256 as they are copied, so a file that changes after it
// was verified is refused, not staged.
type SourceFile struct {
	Name   string
	SHA256 string
	Bytes  int64
	Path   string
}

// Open opens the file without following a link swapped in after the check.
func (f SourceFile) Open() (io.ReadCloser, error) {
	h, err := os.OpenFile(f.Path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	if info, err := h.Stat(); err != nil || !info.Mode().IsRegular() {
		h.Close()
		return nil, fmt.Errorf("%w: %s is not a regular file", ErrInputChanged, f.Name)
	}
	return h, nil
}

// Input is an approved, integrity-checked input: a dataset or a base model.
type Input struct {
	Kind   Kind
	SHA256 string
	Files  []SourceFile
}

// Source finds approved inputs. Open never returns an input that is not
// approved right now, whose manifest does not hash to its identifier, or one of
// whose files does not hash to the manifest. A failure that says nothing about
// the input (a database or disk read) is any other error and is retried.
type Source interface {
	Open(ctx context.Context, kind Kind, sha256 string) (Input, error)
	// Approved reports the approval alone, nil or ErrNotApproved. Staging asks
	// again after the copy and before the input is declared staged.
	Approved(ctx context.Context, kind Kind, sha256 string) error
}

// DirSource reads inputs from the places the operators already keep them:
// datasets in the content-addressed source store,
// <Sources>/datasets/<id>/{manifest.json, files...}, and approved base models as
// directories named by their digest, <Models>/<digest>/....
type DirSource struct {
	Sources string
	Models  string
	// Check is the approval decision. It must return ErrNotApproved for an input
	// that is unapproved or withdrawn. DirSource refuses to work without it.
	Check func(ctx context.Context, kind Kind, sha256 string) error

	MaxModelFiles int
	MaxModelBytes int64
}

const (
	maxManifestBytes = 1 << 20
	maxDatasetBytes  = 128 << 20
	defaultModelFile = 4096
	defaultModelByte = int64(4) << 40
)

var (
	digestRE    = regexp.MustCompile(`^[0-9a-f]{64}$`)
	datasetName = map[string]bool{
		"records.jsonl": true, "train.sft.jsonl": true, "train.dpo.jsonl": true,
		"train.rl.jsonl": true, "dev.eval.jsonl": true, "test.eval.jsonl": true,
		"lineage.jsonl": true, "train.grpo.jsonl": true, "train.tasks.jsonl": true,
		"dev.tasks.jsonl": true, "test.tasks.jsonl": true, "environment.py": true,
	}
	modelName = regexp.MustCompile(`^[a-zA-Z0-9_-][a-zA-Z0-9._-]*$`)
)

func (d *DirSource) Approved(ctx context.Context, kind Kind, sha string) error {
	if d.Check == nil {
		return errors.New("no approval check is configured; refusing to stage")
	}
	return d.Check(ctx, kind, sha)
}

func (d *DirSource) Open(ctx context.Context, kind Kind, sha string) (Input, error) {
	if !digestRE.MatchString(sha) {
		return Input{}, fmt.Errorf("%w: %q is not a SHA-256", ErrNoInput, sha)
	}
	if err := d.Approved(ctx, kind, sha); err != nil {
		return Input{}, err
	}
	switch kind {
	case Dataset:
		return d.dataset(sha)
	case BaseModel:
		return d.model(ctx, sha)
	}
	return Input{}, fmt.Errorf("input kind %q is not supported", kind)
}

func (d *DirSource) dataset(sha string) (Input, error) {
	folder := filepath.Join(d.Sources, "datasets", sha)
	info, err := os.Lstat(folder)
	if errors.Is(err, fs.ErrNotExist) {
		return Input{}, ErrNoInput
	}
	if err != nil {
		return Input{}, err
	}
	if !info.IsDir() {
		return Input{}, fmt.Errorf("%w: the dataset folder is a link or a file", ErrInputChanged)
	}
	raw, err := readSmall(filepath.Join(folder, "manifest.json"), maxManifestBytes)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return Input{}, ErrNoInput
		}
		return Input{}, err
	}
	var generic map[string]any
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if !utf8.Valid(raw) || dec.Decode(&generic) != nil || generic == nil {
		return Input{}, fmt.Errorf("%w: the manifest is not valid", ErrInputChanged)
	}
	id, _ := generic["id"].(string)
	payload := map[string]any{}
	for k, v := range generic {
		if k != "id" {
			payload[k] = v
		}
	}
	body, err := json.Marshal(payload)
	if err != nil {
		return Input{}, err
	}
	canon, err := runs.Canonical(body)
	if err != nil || id != sha || runs.Digest(canon) != sha {
		return Input{}, fmt.Errorf("%w: the manifest does not hash to its identifier", ErrInputChanged)
	}
	inventory, _ := generic["files"].(map[string]any)
	if len(inventory) == 0 {
		return Input{}, fmt.Errorf("%w: the manifest lists no files", ErrInputChanged)
	}
	names := make([]string, 0, len(inventory))
	for name := range inventory {
		if !datasetName[name] {
			return Input{}, fmt.Errorf("%w: the manifest lists an unexpected file", ErrInputChanged)
		}
		names = append(names, name)
	}
	sort.Strings(names)
	in := Input{Kind: Dataset, SHA256: sha}
	var total int64
	for _, name := range names {
		want, _ := inventory[name].(string)
		path := filepath.Join(folder, name)
		sum, n, err := hashFile(path)
		if err != nil {
			return Input{}, err
		}
		total += n
		if sum != want || !digestRE.MatchString(want) || total > maxDatasetBytes {
			return Input{}, fmt.Errorf("%w: %s does not match the manifest", ErrInputChanged, name)
		}
		in.Files = append(in.Files, SourceFile{Name: name, SHA256: sum, Bytes: n, Path: path})
	}
	return in, nil
}

func (d *DirSource) model(ctx context.Context, sha string) (Input, error) {
	dir := filepath.Join(d.Models, sha)
	info, err := os.Lstat(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return Input{}, ErrNoInput
	}
	if err != nil {
		return Input{}, err
	}
	if !info.IsDir() {
		return Input{}, fmt.Errorf("%w: the model folder is a link or a file", ErrInputChanged)
	}
	maxFiles, maxBytes := d.MaxModelFiles, d.MaxModelBytes
	if maxFiles == 0 {
		maxFiles = defaultModelFile
	}
	if maxBytes == 0 {
		maxBytes = defaultModelByte
	}
	var found []string
	err = filepath.WalkDir(dir, func(path string, e fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if path == dir {
			return nil
		}
		if !modelName.MatchString(e.Name()) || e.Type()&fs.ModeSymlink != 0 {
			return fmt.Errorf("%w: the snapshot has an unsupported name or a link", ErrInputChanged)
		}
		if e.IsDir() {
			return nil
		}
		if !e.Type().IsRegular() {
			return fmt.Errorf("%w: the snapshot has a special file", ErrInputChanged)
		}
		rel, _ := filepath.Rel(dir, path)
		found = append(found, filepath.ToSlash(rel))
		if len(found) > maxFiles {
			return fmt.Errorf("%w: the snapshot has too many files", ErrInputChanged)
		}
		return nil
	})
	if err != nil {
		return Input{}, err
	}
	sort.Strings(found)
	in := Input{Kind: BaseModel, SHA256: sha}
	table := map[string]any{}
	names := map[string]bool{}
	var total int64
	for _, name := range found {
		if err := ctx.Err(); err != nil {
			return Input{}, err
		}
		path := filepath.Join(dir, filepath.FromSlash(name))
		sum, n, err := hashFile(path)
		if err != nil {
			return Input{}, err
		}
		if total += n; total > maxBytes {
			return Input{}, fmt.Errorf("%w: the snapshot is too large", ErrInputChanged)
		}
		table[name] = map[string]any{"sha256": sum, "bytes": n}
		names[name] = true
		in.Files = append(in.Files, SourceFile{Name: name, SHA256: sum, Bytes: n, Path: path})
	}
	if !modelComplete(names) {
		return Input{}, fmt.Errorf("%w: the snapshot is not a complete model", ErrInputChanged)
	}
	body, err := json.Marshal(map[string]any{"schema_version": 1, "format": "transformers-safetensors", "files": table})
	if err != nil {
		return Input{}, err
	}
	if runs.Digest(body) != sha {
		return Input{}, fmt.Errorf("%w: the snapshot does not hash to the approved digest", ErrInputChanged)
	}
	return in, nil
}

// modelComplete is the Python component rule: config, tokenizer, safetensors.
func modelComplete(names map[string]bool) bool {
	if !names["config.json"] || !names["tokenizer_config.json"] {
		return false
	}
	if !(names["tokenizer.json"] || names["tokenizer.model"] || names["spiece.model"] || names["vocab.json"]) {
		return false
	}
	for n := range names {
		if !strings.Contains(n, "/") && strings.HasSuffix(n, ".safetensors") {
			return true
		}
	}
	return false
}

func readSmall(path string, limit int64) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	if info, err := f.Stat(); err != nil || !info.Mode().IsRegular() {
		return nil, fmt.Errorf("%w: %s is not a regular file", ErrInputChanged, filepath.Base(path))
	}
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return nil, err
	}
	if int64(len(b)) > limit {
		return nil, fmt.Errorf("%w: %s is too large", ErrInputChanged, filepath.Base(path))
	}
	return b, nil
}

// hashFile hashes a regular file and refuses one that changed while it was read.
func hashFile(path string) (string, int64, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		if errors.Is(err, syscall.ELOOP) {
			return "", 0, fmt.Errorf("%w: a file is a link", ErrInputChanged)
		}
		if errors.Is(err, fs.ErrNotExist) {
			return "", 0, fmt.Errorf("%w: a listed file is missing", ErrInputChanged)
		}
		return "", 0, err
	}
	defer f.Close()
	before, err := f.Stat()
	if err != nil {
		return "", 0, err
	}
	if !before.Mode().IsRegular() {
		return "", 0, fmt.Errorf("%w: a file is not a regular file", ErrInputChanged)
	}
	h := sha256.New()
	n, err := io.Copy(h, f)
	if err != nil {
		return "", 0, err
	}
	after, err := f.Stat()
	if err != nil {
		return "", 0, err
	}
	if before.Size() != after.Size() || !before.ModTime().Equal(after.ModTime()) || n != after.Size() {
		return "", 0, fmt.Errorf("%w: a file changed while it was read", ErrInputChanged)
	}
	return hex.EncodeToString(h.Sum(nil)), n, nil
}
