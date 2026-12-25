package staging

import (
	"context"
	"errors"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
)

func TestStagesApprovedInputsAndVerifiesChecksums(t *testing.T) {
	w := newWorld(t)
	store := newFlaky(w.store)
	st := w.stager(store)
	must(t, st.Stage(t.Context(), w.order))

	want := []string{
		"runs/" + runID + "/inputs/base_model.manifest.json",
		"runs/" + runID + "/inputs/dataset.manifest.json",
	}
	for n := range datasetFiles() {
		want = append(want, "runs/"+runID+"/inputs/dataset/files/"+n)
	}
	for n := range modelFiles() {
		want = append(want, "runs/"+runID+"/inputs/base_model/files/"+n)
	}
	got := keys(t, w.store)
	if len(got) != len(want) {
		t.Fatalf("staged %d objects, want %d:\n%v", len(got), len(want), got)
	}
	for n, b := range modelFiles() {
		key := "runs/" + runID + "/inputs/base_model/files/" + n
		head, err := w.store.Head(t.Context(), key)
		must(t, err)
		if head == nil || head.SHA256 != hexSum(b) || head.Bytes != int64(len(b)) {
			t.Fatalf("%s: head = %+v", n, head)
		}
		if string(readObject(t, w.store, key)) != string(b) {
			t.Fatalf("%s: bytes differ", n)
		}
	}

	// Staging again changes nothing and uploads nothing.
	before := store.totalPuts()
	must(t, w.stager(store).Stage(t.Context(), w.order))
	if store.totalPuts() != before {
		t.Fatalf("a repeat uploaded %d objects", store.totalPuts()-before)
	}
}

func TestRefusesInputsThatAreNotApproved(t *testing.T) {
	for name, which := range map[string]func(w *world) string{
		"dataset":    func(w *world) string { return w.dataset },
		"base model": func(w *world) string { return w.model },
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			w.approved[which(w)] = false
			err := w.stager(w.store).Stage(t.Context(), w.order)
			if !errors.Is(err, ErrNotApproved) || errors.Is(err, runs.ErrTransient) {
				t.Fatalf("got %v, want a final ErrNotApproved", err)
			}
		})
	}
}

// Approval withdrawn after the copy and before the input is declared staged:
// no completion marker is written, even though every byte is in place.
func TestWithdrawnApprovalStopsStagingBeforeTheMarker(t *testing.T) {
	w := newWorld(t)
	// Dataset: Approved (fast path), Open, final recheck. Withdraw at the third.
	w.withdrawAfter = 2
	err := w.stager(w.store).Stage(t.Context(), w.order)
	if !errors.Is(err, ErrNotApproved) {
		t.Fatalf("got %v, want ErrNotApproved", err)
	}
	for _, k := range keys(t, w.store) {
		if strings.HasSuffix(k, ".manifest.json") {
			t.Fatalf("a completion marker %s was written for withdrawn data", k)
		}
	}
	// And a retry never trusts what is already there.
	if err := w.stager(w.store).Stage(t.Context(), w.order); !errors.Is(err, ErrNotApproved) {
		t.Fatalf("retry: %v", err)
	}
}

func TestRefusesInputsThatDoNotMatchTheirDigest(t *testing.T) {
	cases := map[string]func(w *world){
		"dataset file edited": func(w *world) {
			write(t, filepath.Join(w.sources, "datasets", w.dataset, "train.sft.jsonl"), []byte("tampered\n"))
		},
		"dataset manifest edited": func(w *world) {
			p := filepath.Join(w.sources, "datasets", w.dataset, "manifest.json")
			b, _ := os.ReadFile(p)
			write(t, p, []byte(strings.Replace(string(b), `"train":2`, `"train":3`, 1)))
		},
		"dataset file replaced by a link": func(w *world) {
			p := filepath.Join(w.sources, "datasets", w.dataset, "train.sft.jsonl")
			must(t, os.Remove(p))
			must(t, os.Symlink("/etc/hosts", p))
		},
		"dataset file missing": func(w *world) {
			must(t, os.Remove(filepath.Join(w.sources, "datasets", w.dataset, "dev.eval.jsonl")))
		},
		"model weight edited": func(w *world) {
			write(t, filepath.Join(w.models, w.model, "model-00001.safetensors"), []byte("not the weights"))
		},
		"model file added": func(w *world) {
			write(t, filepath.Join(w.models, w.model, "extra.bin"), []byte("x"))
		},
		"model file linked": func(w *world) {
			must(t, os.Symlink("/etc/hosts", filepath.Join(w.models, w.model, "link.txt")))
		},
		"model absent": func(w *world) { must(t, os.RemoveAll(filepath.Join(w.models, w.model))) },
	}
	for name, change := range cases {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			change(w)
			store := newFlaky(w.store)
			err := w.stager(store).Stage(t.Context(), w.order)
			if !errors.Is(err, ErrInputChanged) && !errors.Is(err, ErrNoInput) || errors.Is(err, runs.ErrTransient) {
				t.Fatalf("got %v, want a final ErrInputChanged or ErrNoInput", err)
			}
			for _, k := range keys(t, w.store) {
				if strings.HasSuffix(k, ".manifest.json") && strings.Contains(k, "base_model") && !strings.Contains(name, "dataset") {
					t.Fatalf("marker %s written for a bad input", k)
				}
			}
		})
	}
}

// The source changes after it was verified and before it was copied: the store
// refuses the bytes, nothing is kept, and no marker exists.
func TestSourceChangingDuringTheCopyIsRefused(t *testing.T) {
	w := newWorld(t)
	src := w.source()
	st := &Stager{Source: &changing{Source: src, after: func() {
		write(t, filepath.Join(w.sources, "datasets", w.dataset, "train.sft.jsonl"), []byte(`{"input":"2+2","target":"5"}`+"\n"))
	}}, Store: w.store, Owner: "acct-1", Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	err := st.Stage(t.Context(), w.order)
	if !errors.Is(err, ErrInputChanged) {
		t.Fatalf("got %v, want ErrInputChanged", err)
	}
	for _, k := range keys(t, w.store) {
		if strings.Contains(k, "train.sft") || strings.HasSuffix(k, ".manifest.json") {
			t.Fatalf("%s was kept for changed data", k)
		}
	}
}

type changing struct {
	Source
	after func()
}

func (c *changing) Open(ctx context.Context, k Kind, sha string) (Input, error) {
	in, err := c.Source.Open(ctx, k, sha)
	if err == nil && k == Dataset {
		c.after()
	}
	return in, err
}

// A reply lost on one upload, then a restart: the next worker finds what the
// lost reply left, verifies it, and uploads each object once in total.
func TestLostUploadReplyThenRestart(t *testing.T) {
	w := newWorld(t)
	store := newFlaky(w.store)
	store.apply = true
	failed := false
	store.putErr = func(key string) error {
		if !failed && strings.Contains(key, "model-00001") {
			failed = true
			return errNetwork
		}
		return nil
	}
	err := w.stager(store).Stage(t.Context(), w.order)
	if !errors.Is(err, runs.ErrTransient) {
		t.Fatalf("got %v, want a retryable error", err)
	}
	// A new process, a new Stager, the same storage.
	must(t, w.stager(store).Stage(t.Context(), w.order))
	for k, n := range store.puts {
		if n != 1 {
			t.Errorf("%s was uploaded %d times, want once", k, n)
		}
	}
	if len(keys(t, w.store)) != len(datasetFiles())+len(modelFiles())+2 {
		t.Fatalf("objects = %v", keys(t, w.store))
	}
}

// The process dies in the middle of staging, at every point in turn. Whatever
// the next worker finds, it ends with the same verified objects and uploads
// nothing twice.
func TestRestartAfterACrashAtEveryUpload(t *testing.T) {
	total := len(datasetFiles()) + len(modelFiles()) + 2
	for dead := 0; dead < total; dead++ {
		w := newWorld(t)
		store := newFlaky(w.store)
		store.deadAt = dead
		if dead == 0 {
			store.deadAt = 0
			store.putErr = func(string) error { return errNetwork }
		}
		if err := w.stager(store).Stage(t.Context(), w.order); !errors.Is(err, runs.ErrTransient) {
			t.Fatalf("crash at %d: got %v", dead, err)
		}
		fresh := newFlaky(w.store)
		must(t, w.stager(fresh).Stage(t.Context(), w.order))
		if len(keys(t, w.store)) != total {
			t.Fatalf("crash at %d: objects = %v", dead, keys(t, w.store))
		}
		if fresh.totalPuts()+store.totalPuts() != total {
			t.Fatalf("crash at %d: %d uploads in all, want %d", dead, fresh.totalPuts()+store.totalPuts(), total)
		}
	}
}

// A staged object that is later damaged or removed is repaired from the
// verified source, and the completion marker is removed before the repair.
func TestDamagedStagedObjectsAreRepaired(t *testing.T) {
	for name, damage := range map[string]func(w *world, key string){
		"missing":   func(w *world, key string) { must(t, w.store.Delete(t.Context(), key)) },
		"no digest": func(w *world, key string) { must(t, os.Remove(filepath.Join(w.store.Root, key+".faraday-meta"))) },
		"wrong digest": func(w *world, key string) {
			write(t, filepath.Join(w.store.Root, key+".faraday-meta"), []byte(`{"sha256":"`+strings.Repeat("0", 64)+`","bytes":4096}`))
		},
		"replaced by a link": func(w *world, key string) {
			p := filepath.Join(w.store.Root, key)
			must(t, os.Remove(p))
			must(t, os.Symlink("/etc/hosts", p))
		},
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			must(t, w.stager(w.store).Stage(t.Context(), w.order))
			key := "runs/" + runID + "/inputs/base_model/files/model-00001.safetensors"
			damage(w, key)
			var markerSeen bool
			store := newFlaky(w.store)
			store.afterPut = func(k string) {
				if k == key {
					if h, _ := w.store.Head(t.Context(), "runs/"+runID+"/inputs/base_model.manifest.json"); h != nil {
						markerSeen = true
					}
				}
			}
			must(t, w.stager(store).Stage(t.Context(), w.order))
			if markerSeen {
				t.Fatal("the completion marker stayed in place while its file was being repaired")
			}
			if string(readObject(t, w.store, key)) != string(modelFiles()["model-00001.safetensors"]) {
				t.Fatal("the object was not repaired")
			}
			if n := store.totalPuts(); n < 1 || n > 2 {
				t.Fatalf("%d uploads to repair one object", n)
			}
		})
	}
}

func TestStorageThatIsNotPrivateEncryptedAndOwnedIsRefused(t *testing.T) {
	for name, change := range map[string]func(w *world){
		"public directory": func(w *world) { must(t, os.Chmod(w.store.Root, 0o755)) },
		"not encrypted":    func(w *world) { w.store.AtRestEncrypted = false },
		"someone else's":   func(w *world) { w.store.Owner = "acct-2" },
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			change(w)
			err := w.stager(w.store).Stage(t.Context(), w.order)
			if !errors.Is(err, ErrPosture) || errors.Is(err, runs.ErrTransient) {
				t.Fatalf("got %v, want a final ErrPosture", err)
			}
			if len(keys(t, w.store)) != 0 {
				t.Fatalf("objects written to unsafe storage: %v", keys(t, w.store))
			}
		})
	}
}

func TestAnUnreachableStoreIsRetriedNotFailed(t *testing.T) {
	w := newWorld(t)
	store := newFlaky(w.store)
	store.headErr = errNetwork
	err := w.stager(store).Stage(t.Context(), w.order)
	if !errors.Is(err, runs.ErrTransient) {
		t.Fatalf("got %v, want a retryable error", err)
	}
	store.headErr, store.getErr = nil, errNetwork
	if err := w.stager(store).Stage(t.Context(), w.order); !errors.Is(err, runs.ErrTransient) {
		t.Fatalf("get failure: %v", err)
	}
}

func TestCanceledStagingReturnsTheContextError(t *testing.T) {
	w := newWorld(t)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := w.stager(w.store).Stage(ctx, w.order); !errors.Is(err, context.Canceled) {
		t.Fatalf("got %v", err)
	}
}

func TestStorageKeysCannotEscape(t *testing.T) {
	w := newWorld(t)
	for _, key := range []string{"../x", "a/../../x", "/abs", "a//b", "a/.hidden", "x.faraday-meta", strings.Repeat("a/", 20) + "b"} {
		if err := w.store.Put(t.Context(), key, strings.NewReader("x"), 1, hexSum([]byte("x"))); err == nil {
			t.Errorf("key %q was accepted", key)
		}
	}
	if err := w.store.Put(t.Context(), "ok/key", io.LimitReader(strings.NewReader("xx"), 2), 1, hexSum([]byte("x"))); !errors.Is(err, ErrDigest) {
		t.Fatalf("size mismatch: %v", err)
	}
}

// A store that accepts an upload and then reports different bytes is not
// trusted: the object is removed and no completion marker is written.
func TestStoreThatDisagreesAfterAnUploadIsRefused(t *testing.T) {
	w := newWorld(t)
	store := &lying{ObjectStore: w.store, lie: "dataset/files/dev.eval.jsonl"}
	err := w.stager(store).Stage(t.Context(), w.order)
	if !errors.Is(err, ErrStaged) || errors.Is(err, runs.ErrTransient) {
		t.Fatalf("got %v, want a final ErrStaged", err)
	}
	for _, k := range keys(t, w.store) {
		if strings.Contains(k, "dev.eval") || strings.HasSuffix(k, ".manifest.json") {
			t.Fatalf("%s was kept although it did not verify", k)
		}
	}
}

type lying struct {
	ObjectStore
	lie string
}

func (l *lying) Head(ctx context.Context, key string) (*ObjectInfo, error) {
	h, err := l.ObjectStore.Head(ctx, key)
	if h != nil && strings.HasSuffix(key, l.lie) {
		h.SHA256 = strings.Repeat("f", 64)
	}
	return h, err
}

// The provider names the staged inputs of a run; staging writes them. The two
// must agree on where they are, or a job would train on nothing.
func TestStagedInputsAreWhereTheProviderLooksForThem(t *testing.T) {
	for kind, channel := range map[Kind]string{Dataset: compute.ChannelDataset, BaseModel: compute.ChannelBaseModel} {
		if got, want := InputPrefix(runID, kind), compute.StagedInputPrefix(runID, channel); got != want {
			t.Fatalf("%s: staging writes under %q, the provider reads %q", kind, got, want)
		}
		if got := fileKey(runID, kind, "x"); got != compute.StagedInputPrefix(runID, channel)+"/files/x" {
			t.Fatalf("%s: file key %q", kind, got)
		}
	}
}

// The stager says where it stages, so a run can be refused when a job would
// read somewhere else.
func TestStagerSaysWhereItStages(t *testing.T) {
	w := newWorld(t)
	if got := w.stager(w.store).Location(); got != "" {
		t.Fatalf("a store that does not say where it is reported %q", got)
	}
	w.store.Bucket = "artifacts"
	if got := w.stager(w.store).Location(); got != "s3://artifacts" {
		t.Fatalf("location = %q", got)
	}
}
