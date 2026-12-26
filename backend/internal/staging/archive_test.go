package staging

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
)

// output writes what a finished training worker leaves under
// <root>/<run>/output: an adapter and the receipt that names it. It returns the
// artifact that FolderVerifier derives from it.
type output struct {
	root string
	art  runs.Artifact
}

func adapterFiles() map[string][]byte {
	return map[string][]byte{
		"adapter_config.json":       []byte(`{"r":8,"peft_type":"LORA"}`),
		"adapter_model.safetensors": bytes.Repeat([]byte{3, 1, 4, 1, 5, 9, 2, 6}, 2048),
	}
}

func newOutput(t *testing.T, w *world) *output {
	t.Helper()
	root := t.TempDir()
	writeRunOutput(t, root, runID, w.order.Plan.Binding, w.dataset, w.model)
	art, err := runs.FolderVerifier{Root: root}.Verify(t.Context(), w.order)
	must(t, err)
	return &output{root: root, art: art}
}

// writeRunOutput writes the files a finished training worker leaves for a run.
func writeRunOutput(t *testing.T, root, id string, binding json.RawMessage, dataset, model string) {
	t.Helper()
	folder := filepath.Join(root, id, "output")
	files := map[string]any{}
	for n, b := range adapterFiles() {
		write(t, filepath.Join(folder, "adapter", n), b)
		files[n] = map[string]any{"sha256": hexSum(b), "bytes": len(b)}
	}
	adapter := map[string]any{"format": "peft-safetensors", "files": files}
	ab, _ := json.Marshal(adapter)
	ac, err := runs.Canonical(ab)
	must(t, err)
	adapter["sha256"] = runs.Digest(ac)

	var bind map[string]any
	must(t, json.Unmarshal(binding, &bind))
	body := map[string]any{
		"schema_version": 1, "kind": "causal-lm", "state": "requires_evaluation", "binding": bind,
		"training": map[string]any{"steps": 10, "method": "sft", "dataset_sha256": dataset, "base_model_sha256": model},
		"model":    map[string]any{"name": "tiny"}, "adapter": adapter,
	}
	bb, _ := json.Marshal(body)
	bc, err := runs.Canonical(bb)
	must(t, err)
	body["sha256"] = runs.Digest(bc)
	raw, _ := json.Marshal(body)
	write(t, filepath.Join(folder, "training-artifact.json"), raw)
}

func (o *output) archiver(store ObjectStore) *Archiver {
	return &Archiver{Store: store, Owner: "acct-1", Root: o.root, TempDir: os.TempDir()}
}

func members(t *testing.T, raw []byte) map[string][]byte {
	t.Helper()
	gz, err := gzip.NewReader(bytes.NewReader(raw))
	must(t, err)
	tr := tar.NewReader(gz)
	out := map[string][]byte{}
	for {
		h, err := tr.Next()
		if err != nil {
			break
		}
		var b bytes.Buffer
		_, _ = b.ReadFrom(tr)
		out[h.Name] = b.Bytes()
	}
	return out
}

func TestPublishesAPrivateVerifiedArchive(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	a := out.archiver(w.store)
	got, err := a.Archive(t.Context(), w.order, out.art)
	must(t, err)

	if got.Key != ArchiveKey(runID, out.art.SHA256) || got.Members != 3 || got.Bytes == 0 {
		t.Fatalf("archive = %+v", got)
	}
	head, err := w.store.Head(t.Context(), got.Key)
	must(t, err)
	if head == nil || head.SHA256 != got.SHA256 || head.Bytes != got.Bytes {
		t.Fatalf("head = %+v, archive = %+v", head, got)
	}
	raw := readObject(t, w.store, got.Key)
	if hexSum(raw) != got.SHA256 {
		t.Fatal("the stored bytes do not hash to the archive digest")
	}
	m := members(t, raw)
	for n, b := range adapterFiles() {
		if !bytes.Equal(m["adapter/"+n], b) {
			t.Fatalf("adapter/%s differs in the archive", n)
		}
	}
	receipt, _, err := runs.ReadReceipt(filepath.Join(out.root, runID, "output"))
	must(t, err)
	if !bytes.Equal(m["training-artifact.json"], receipt) || len(m) != 3 {
		t.Fatalf("members = %d, receipt equal = %v", len(m), bytes.Equal(m["training-artifact.json"], receipt))
	}
	if info, _ := os.Stat(filepath.Join(w.store.Root, got.Key)); info.Mode().Perm()&0o077 != 0 {
		t.Fatalf("archive mode %v is not private", info.Mode())
	}

	// A repeat, from another worker, publishes nothing new.
	counting := newFlaky(w.store)
	again, err := out.archiver(counting).Archive(t.Context(), w.order, out.art)
	must(t, err)
	if again != got || counting.totalPuts() != 0 {
		t.Fatalf("repeat = %+v with %d uploads, want the same archive and none", again, counting.totalPuts())
	}
}

func TestArchiveRejectsStoredObjectsAboveTheLimit(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	a := out.archiver(w.store)
	a.MaxBytes = 1
	if _, err := a.Archive(t.Context(), w.order, out.art); !errors.Is(err, ErrArchive) {
		t.Fatalf("expected size error, got %v", err)
	}
	if info, err := w.store.Head(t.Context(), ArchiveKey(runID, out.art.SHA256)); err != nil || info != nil {
		t.Fatalf("oversize archive should not have been written: %v, %v", info, err)
	}
	a.MaxBytes = 0
	existing, err := a.Archive(t.Context(), w.order, out.art)
	must(t, err)
	a.MaxBytes = existing.Bytes - 1
	if _, err := a.Archive(t.Context(), w.order, out.art); !errors.Is(err, ErrArchive) {
		t.Fatalf("reused oversized object: %v", err)
	}
}

func TestTheSameCheckpointMakesTheSameArchive(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	first, err := out.archiver(w.store).Archive(t.Context(), w.order, out.art)
	must(t, err)
	other := newWorld(t)
	other.order, other.dataset, other.model = w.order, w.dataset, w.model
	second, err := out.archiver(other.store).Archive(t.Context(), w.order, out.art)
	must(t, err)
	if first.SHA256 != second.SHA256 {
		t.Fatalf("archives differ: %s and %s", first.SHA256, second.SHA256)
	}
}

func TestAdapterChangedAfterVerificationIsNeverPublished(t *testing.T) {
	for name, change := range map[string]func(dir string){
		"bytes edited": func(dir string) {
			write(t, filepath.Join(dir, "adapter_model.safetensors"), bytes.Repeat([]byte{9}, 16384))
		},
		"same size, different bytes": func(dir string) {
			b := adapterFiles()["adapter_model.safetensors"]
			b = append([]byte(nil), b...)
			b[0] ^= 0xff
			write(t, filepath.Join(dir, "adapter_model.safetensors"), b)
		},
		"replaced by a link": func(dir string) {
			p := filepath.Join(dir, "adapter_model.safetensors")
			must(t, os.Remove(p))
			must(t, os.Symlink("/etc/hosts", p))
		},
		"removed": func(dir string) { must(t, os.Remove(filepath.Join(dir, "adapter_model.safetensors"))) },
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			out := newOutput(t, w)
			change(filepath.Join(out.root, runID, "output", "adapter"))
			_, err := out.archiver(w.store).Archive(t.Context(), w.order, out.art)
			if !errors.Is(err, ErrArchive) || errors.Is(err, runs.ErrTransient) {
				t.Fatalf("got %v, want a final ErrArchive", err)
			}
			if len(keys(t, w.store)) != 0 {
				t.Fatalf("published despite the change: %v", keys(t, w.store))
			}
		})
	}
}

func TestChangedReceiptIsNeverPublished(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	p := filepath.Join(out.root, runID, "output", "training-artifact.json")
	b, _ := os.ReadFile(p)
	write(t, p, bytes.Replace(b, []byte(`"tiny"`), []byte(`"huge"`), 1))
	_, err := out.archiver(w.store).Archive(t.Context(), w.order, out.art)
	if !errors.Is(err, ErrArchive) {
		t.Fatalf("got %v, want ErrArchive", err)
	}
}

// A different checkpoint's valid receipt in the run's folder is not this
// checkpoint: it is refused even though it is internally consistent.
func TestAnotherValidReceiptIsNeverArchivedForThisCheckpoint(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	p := filepath.Join(out.root, runID, "output", "training-artifact.json")
	var receipt map[string]any
	must(t, json.Unmarshal(readFile(t, p), &receipt))
	receipt["model"] = map[string]any{"name": "another"}
	delete(receipt, "sha256")
	body, _ := json.Marshal(receipt)
	canon, err := runs.Canonical(body)
	must(t, err)
	receipt["sha256"] = runs.Digest(canon)
	raw, _ := json.Marshal(receipt)
	write(t, p, raw)
	if _, _, err := runs.ReadReceipt(filepath.Join(out.root, runID, "output")); err != nil {
		t.Fatalf("the replacement should be internally valid: %v", err)
	}
	_, err = out.archiver(w.store).Archive(t.Context(), w.order, out.art)
	if !errors.Is(err, ErrArchive) || len(keys(t, w.store)) != 0 {
		t.Fatalf("got %v, objects %v; want ErrArchive and nothing published", err, keys(t, w.store))
	}
}

// A reply lost on the archive's upload, or a crash before its receipt: the next
// worker ends with one verified archive.
func TestLostArchiveReplyAndCrashBeforeTheReceipt(t *testing.T) {
	for name, hook := range map[string]func(key string) error{
		"lost archive reply": func(key string) error {
			if strings.HasSuffix(key, archiveName) {
				return errNetwork
			}
			return nil
		},
		"crash before the receipt": func(key string) error {
			if strings.HasSuffix(key, receiptName) {
				return errNetwork
			}
			return nil
		},
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			out := newOutput(t, w)
			store := newFlaky(w.store)
			store.apply = true
			store.putErr = hook
			if _, err := out.archiver(store).Archive(t.Context(), w.order, out.art); !errors.Is(err, runs.ErrTransient) {
				t.Fatalf("got %v, want a retryable error", err)
			}
			store.putErr = nil
			got, err := out.archiver(store).Archive(t.Context(), w.order, out.art)
			must(t, err)
			head, _ := w.store.Head(t.Context(), got.Key)
			if head == nil || head.SHA256 != got.SHA256 {
				t.Fatalf("head = %+v, archive = %+v", head, got)
			}
			if n := len(keys(t, w.store)); n != 2 {
				t.Fatalf("%d objects, want the archive and its receipt: %v", n, keys(t, w.store))
			}
		})
	}
}

// An archive that a previous attempt published and that was damaged is not
// trusted: it is read back, refused, and published again.
func TestDamagedPublishedArchiveIsReplaced(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	good, err := out.archiver(w.store).Archive(t.Context(), w.order, out.art)
	must(t, err)

	bad := buildArchive(t, map[string][]byte{
		"training-artifact.json":            readFile(t, filepath.Join(out.root, runID, "output", "training-artifact.json")),
		"adapter/adapter_config.json":       adapterFiles()["adapter_config.json"],
		"adapter/adapter_model.safetensors": []byte("swapped weights"),
	})
	// The receipt and the store's digest both say "fine"; only the bytes differ.
	must(t, w.store.Put(t.Context(), good.Key, bytes.NewReader(bad), int64(len(bad)), hexSum(bad)))
	again, err := out.archiver(w.store).Archive(t.Context(), w.order, out.art)
	must(t, err)
	if again.SHA256 != good.SHA256 {
		t.Fatalf("republished %s, want the original %s", again.SHA256, good.SHA256)
	}
	if hexSum(readObject(t, w.store, good.Key)) != good.SHA256 {
		t.Fatal("the damaged archive is still in place")
	}
}

func readFile(t *testing.T, p string) []byte {
	t.Helper()
	b, err := os.ReadFile(p)
	must(t, err)
	return b
}

func buildArchive(t *testing.T, files map[string][]byte) []byte {
	t.Helper()
	var buf bytes.Buffer
	gz := gzip.NewWriter(&buf)
	tw := tar.NewWriter(gz)
	for n, b := range files {
		must(t, tw.WriteHeader(&tar.Header{Typeflag: tar.TypeReg, Name: n, Size: int64(len(b)), Mode: 0o644}))
		_, err := tw.Write(b)
		must(t, err)
	}
	must(t, tw.Close())
	must(t, gz.Close())
	return buf.Bytes()
}

// readBack refuses every way an archive can differ from the verified checkpoint.
func TestReadBackRefusesAnythingButTheVerifiedCheckpoint(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	receipt := readFile(t, filepath.Join(out.root, runID, "output", "training-artifact.json"))
	good := map[string][]byte{
		"training-artifact.json":            receipt,
		"adapter/adapter_config.json":       adapterFiles()["adapter_config.json"],
		"adapter/adapter_model.safetensors": adapterFiles()["adapter_model.safetensors"],
	}
	with := func(edit func(m map[string][]byte)) map[string][]byte {
		m := map[string][]byte{}
		for k, v := range good {
			m[k] = v
		}
		edit(m)
		return m
	}
	a := out.archiver(w.store)
	check := func(raw []byte, declared string) error {
		key := "runs/" + runID + "/probe/" + declared + ".tar.gz"
		must(t, w.store.Put(t.Context(), key, bytes.NewReader(raw), int64(len(raw)), hexSum(raw)))
		return a.readBack(t.Context(), runs.Archive{Key: key, SHA256: hexSum(raw), Bytes: int64(len(raw))}, out.art, receipt)
	}
	if err := check(buildArchive(t, good), "good"); err != nil {
		t.Fatalf("the exact checkpoint was refused: %v", err)
	}
	for name, files := range map[string]map[string][]byte{
		"extra file":     with(func(m map[string][]byte) { m["adapter/backdoor.py"] = []byte("import os") }),
		"missing file":   with(func(m map[string][]byte) { delete(m, "adapter/adapter_config.json") }),
		"edited weights": with(func(m map[string][]byte) { m["adapter/adapter_model.safetensors"] = []byte("x") }),
		"other receipt":  with(func(m map[string][]byte) { m["training-artifact.json"] = []byte("{}") }),
		"no receipt":     with(func(m map[string][]byte) { delete(m, "training-artifact.json") }),
		"path escape":    with(func(m map[string][]byte) { m["../../etc/passwd"] = []byte("x") }),
	} {
		if err := check(buildArchive(t, files), strings.ReplaceAll(name, " ", "-")); !errors.Is(err, ErrArchive) {
			t.Errorf("%s: got %v, want ErrArchive", name, err)
		}
	}
	// A link, a duplicate, trailing data, and bytes that are not the published bytes.
	var link bytes.Buffer
	gz := gzip.NewWriter(&link)
	tw := tar.NewWriter(gz)
	must(t, tw.WriteHeader(&tar.Header{Typeflag: tar.TypeSymlink, Name: "adapter/adapter_config.json", Linkname: "/etc/hosts", Mode: 0o777}))
	must(t, tw.Close())
	must(t, gz.Close())
	if err := check(link.Bytes(), "link"); !errors.Is(err, ErrArchive) {
		t.Errorf("link: got %v", err)
	}
	var dup bytes.Buffer
	gz = gzip.NewWriter(&dup)
	tw = tar.NewWriter(gz)
	for range 2 {
		must(t, tw.WriteHeader(&tar.Header{Typeflag: tar.TypeReg, Name: "training-artifact.json", Size: int64(len(receipt)), Mode: 0o644}))
		_, _ = tw.Write(receipt)
	}
	must(t, tw.Close())
	must(t, gz.Close())
	if err := check(dup.Bytes(), "dup"); !errors.Is(err, ErrArchive) {
		t.Errorf("duplicate: got %v", err)
	}
	trailing := append(buildArchive(t, good), []byte("trailing garbage")...)
	if err := check(trailing, "trailing"); err == nil {
		t.Error("trailing garbage after the archive was accepted")
	}
	raw := buildArchive(t, good)
	key := "runs/" + runID + "/probe/lie.tar.gz"
	must(t, w.store.Put(t.Context(), key, bytes.NewReader(raw), int64(len(raw)), hexSum(raw)))
	if err := a.readBack(t.Context(), runs.Archive{Key: key, SHA256: strings.Repeat("a", 64), Bytes: int64(len(raw))}, out.art, receipt); !errors.Is(err, ErrArchive) {
		t.Errorf("wrong published digest: got %v", err)
	}
}

func TestArchiveNeedsPrivateEncryptedOwnedStorage(t *testing.T) {
	for name, change := range map[string]func(w *world){
		"public":        func(w *world) { must(t, os.Chmod(w.store.Root, 0o755)) },
		"not encrypted": func(w *world) { w.store.AtRestEncrypted = false },
		"not ours":      func(w *world) { w.store.Owner = "acct-2" },
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			out := newOutput(t, w)
			change(w)
			if _, err := out.archiver(w.store).Archive(t.Context(), w.order, out.art); !errors.Is(err, ErrPosture) {
				t.Fatalf("got %v, want ErrPosture", err)
			}
			if len(keys(t, w.store)) != 0 {
				t.Fatal("something was published to unsafe storage")
			}
		})
	}
}

func TestArchiveNeedsAVerifiedCheckpoint(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	empty := out.art
	empty.Files = nil
	if _, err := out.archiver(w.store).Archive(t.Context(), w.order, empty); !errors.Is(err, ErrArchive) {
		t.Fatalf("got %v", err)
	}
	var _ context.Context = t.Context()
}

// cutRead serves the archive and then fails part way through, as a connection
// reset does.
type cutRead struct {
	ObjectStore
	on    bool
	after int64
}

type cutReader struct {
	io.ReadCloser
	left int64
}

func (c *cutReader) Read(p []byte) (int, error) {
	if c.left <= 0 {
		return 0, errNetwork
	}
	if int64(len(p)) > c.left {
		p = p[:c.left]
	}
	n, err := c.ReadCloser.Read(p)
	c.left -= int64(n)
	return n, err
}

func (c *cutRead) Get(ctx context.Context, key string) (io.ReadCloser, error) {
	r, err := c.ObjectStore.Get(ctx, key)
	if err != nil || !c.on || !strings.HasSuffix(key, archiveName) {
		return r, err
	}
	return &cutReader{ReadCloser: r, left: c.after}, nil
}

// A connection that dies while a correct archive is being read back says
// nothing about the archive: it is kept, the step is retried, and the next
// attempt publishes it.
func TestReadFailureWhileCheckingAnArchiveNeverDeletesIt(t *testing.T) {
	for _, after := range []int64{0, 5, 100, 300} {
		w := newWorld(t)
		out := newOutput(t, w)
		store := &cutRead{ObjectStore: w.store, on: true, after: after}
		_, err := out.archiver(store).Archive(t.Context(), w.order, out.art)
		if !errors.Is(err, runs.ErrTransient) || errors.Is(err, ErrArchive) {
			t.Fatalf("cut after %d bytes: got %v, want a retryable error and not ErrArchive", after, err)
		}
		if kept, herr := w.store.Head(t.Context(), ArchiveKey(w.order.ID, out.art.SHA256)); herr != nil || kept == nil {
			t.Fatalf("cut after %d bytes: the correct archive was deleted (%v)", after, herr)
		}
		store.on = false
		got, err := out.archiver(store).Archive(t.Context(), w.order, out.art)
		must(t, err)
		if head, _ := w.store.Head(t.Context(), got.Key); head == nil || head.SHA256 != got.SHA256 {
			t.Fatalf("cut after %d bytes: head %+v, archive %+v", after, head, got)
		}
	}
}

// The same failure on a published archive found by a later attempt keeps it too.
func TestReadFailureOnAnExistingArchiveIsRetriedNotReplaced(t *testing.T) {
	w := newWorld(t)
	out := newOutput(t, w)
	first, err := out.archiver(w.store).Archive(t.Context(), w.order, out.art)
	must(t, err)
	store := &cutRead{ObjectStore: w.store, on: true, after: 100}
	if _, err := out.archiver(store).Archive(t.Context(), w.order, out.art); !errors.Is(err, runs.ErrTransient) {
		t.Fatalf("got %v, want a retryable error", err)
	}
	head, _ := w.store.Head(t.Context(), first.Key)
	if head == nil || head.SHA256 != first.SHA256 {
		t.Fatalf("the published archive changed: %+v", head)
	}
}
