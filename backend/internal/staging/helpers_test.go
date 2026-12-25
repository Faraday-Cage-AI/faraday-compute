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
	"os"
	"path/filepath"
	"sort"
	"sync"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
)

const runID = "0123456789abcdef0123456789abcdef"

func hexSum(b []byte) string { s := sha256.Sum256(b); return hex.EncodeToString(s[:]) }

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func write(t *testing.T, path string, data []byte) {
	t.Helper()
	must(t, os.MkdirAll(filepath.Dir(path), 0o700))
	must(t, os.WriteFile(path, data, 0o600))
}

// world is isolated data: a source store, an approved model, a private store.
type world struct {
	t       *testing.T
	sources string
	models  string
	store   *DirStore
	dataset string // digest
	model   string // digest
	order   runs.Order

	mu       sync.Mutex
	approved map[string]bool
	checks   int
	// withdrawAfter flips approval off after that many checks (0: never).
	withdrawAfter int
}

func datasetFiles() map[string][]byte {
	return map[string][]byte{
		"train.sft.jsonl": []byte(`{"input":"2+2","target":"4"}` + "\n" + `{"input":"3+3","target":"6"}` + "\n"),
		"dev.eval.jsonl":  []byte(`{"id":"a","input":"1+1","expected":"2"}` + "\n"),
	}
}

func modelFiles() map[string][]byte {
	return map[string][]byte{
		"config.json":                  []byte(`{"model_type":"tiny"}`),
		"tokenizer_config.json":        []byte(`{}`),
		"tokenizer.json":               []byte(`{"version":"1.0"}`),
		"model-00001.safetensors":      bytes.Repeat([]byte{7}, 4096),
		"model.safetensors.index.json": []byte(`{"weight_map":{}}`),
	}
}

func newWorld(t *testing.T) *world {
	t.Helper()
	root := t.TempDir()
	w := &world{t: t, sources: filepath.Join(root, "sources"), models: filepath.Join(root, "models"), approved: map[string]bool{}}
	w.store = &DirStore{Root: filepath.Join(root, "store"), Owner: "acct-1", AtRestEncrypted: true}
	must(t, os.MkdirAll(w.store.Root, 0o700))

	// A dataset the way the source store writes it: id = digest of the canonical manifest.
	files := datasetFiles()
	inventory := map[string]any{}
	for n, b := range files {
		inventory[n] = hexSum(b)
	}
	payload := map[string]any{"schema_version": 1, "kind": "datasets", "files": inventory, "counts": map[string]any{"train": 2}}
	body, _ := json.Marshal(payload)
	canon, err := runs.Canonical(body)
	must(t, err)
	w.dataset = runs.Digest(canon)
	manifest := map[string]any{"id": w.dataset}
	for k, v := range payload {
		manifest[k] = v
	}
	raw, _ := json.Marshal(manifest)
	dir := filepath.Join(w.sources, "datasets", w.dataset)
	write(t, filepath.Join(dir, "manifest.json"), append(raw, '\n'))
	for n, b := range files {
		write(t, filepath.Join(dir, n), b)
	}

	// A model snapshot named by its digest.
	table := map[string]any{}
	for n, b := range modelFiles() {
		table[n] = map[string]any{"sha256": hexSum(b), "bytes": len(b)}
	}
	mb, _ := json.Marshal(map[string]any{"schema_version": 1, "format": "transformers-safetensors", "files": table})
	w.model = runs.Digest(mb)
	for n, b := range modelFiles() {
		write(t, filepath.Join(w.models, w.model, n), b)
	}
	w.approved[w.dataset], w.approved[w.model] = true, true

	binding, _ := json.Marshal(map[string]any{"method": "sft", "dataset_sha256": w.dataset, "base_model_sha256": w.model, "max_steps": 10})
	w.order = runs.Order{ID: runID, Plan: runs.Plan{Binding: binding}}
	return w
}

func (w *world) source() *DirSource {
	return &DirSource{Sources: w.sources, Models: w.models, Check: func(ctx context.Context, k Kind, sha string) error {
		w.mu.Lock()
		defer w.mu.Unlock()
		w.checks++
		if w.withdrawAfter > 0 && w.checks > w.withdrawAfter {
			return ErrNotApproved
		}
		if !w.approved[sha] {
			return ErrNotApproved
		}
		return nil
	}}
}

func (w *world) stager(store ObjectStore) *Stager {
	return &Stager{Source: w.source(), Store: store, Owner: "acct-1", Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
}

// flaky is an object store that fails the way a network does, and counts what
// reached it.
type flaky struct {
	ObjectStore
	mu sync.Mutex
	// putErr, if set, is returned by the next matching Put. With apply the
	// object is stored first: a lost reply.
	putErr   func(key string) error
	apply    bool
	puts     map[string]int
	headErr  error
	getErr   error
	deadAt   int // every call after this many Puts fails: the process died
	putCount int
	// afterPut runs after a successful Put, for tampering.
	afterPut func(key string)
}

func newFlaky(s ObjectStore) *flaky { return &flaky{ObjectStore: s, puts: map[string]int{}} }

var errNetwork = errors.New("connection reset by peer")

func (f *flaky) Put(ctx context.Context, key string, body io.Reader, size int64, sha string) error {
	f.mu.Lock()
	f.putCount++
	dead := f.deadAt > 0 && f.putCount > f.deadAt
	hook, apply := f.putErr, f.apply
	f.mu.Unlock()
	if dead {
		return errNetwork
	}
	var failure error
	if hook != nil {
		failure = hook(key)
	}
	if failure != nil && !apply {
		return failure
	}
	if err := f.ObjectStore.Put(ctx, key, body, size, sha); err != nil {
		return err
	}
	f.mu.Lock()
	f.puts[key]++
	after := f.afterPut
	f.mu.Unlock()
	if after != nil {
		after(key)
	}
	return failure
}

func (f *flaky) Head(ctx context.Context, key string) (*ObjectInfo, error) {
	if f.headErr != nil {
		return nil, f.headErr
	}
	return f.ObjectStore.Head(ctx, key)
}

func (f *flaky) Get(ctx context.Context, key string) (io.ReadCloser, error) {
	if f.getErr != nil {
		return nil, f.getErr
	}
	return f.ObjectStore.Get(ctx, key)
}

func (f *flaky) totalPuts() (n int) {
	f.mu.Lock()
	defer f.mu.Unlock()
	for _, c := range f.puts {
		n += c
	}
	return n
}

// keys lists the objects in a DirStore, without sidecars.
func keys(t *testing.T, d *DirStore) []string {
	t.Helper()
	var out []string
	must(t, filepath.WalkDir(d.Root, func(p string, e os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(d.Root, p)
		if e.IsDir() || filepath.Ext(p) == ".faraday-meta" || filepath.Base(filepath.Dir(p)) == ".pending" {
			return nil
		}
		out = append(out, filepath.ToSlash(rel))
		return nil
	}))
	sort.Strings(out)
	return out
}

func readObject(t *testing.T, s ObjectStore, key string) []byte {
	t.Helper()
	r, err := s.Get(t.Context(), key)
	must(t, err)
	defer r.Close()
	b, err := io.ReadAll(r)
	must(t, err)
	return b
}

func fatalf(t *testing.T, format string, a ...any) { t.Helper(); t.Fatal(fmt.Sprintf(format, a...)) }
