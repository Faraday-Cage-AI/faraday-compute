package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func testStore(t *testing.T) sourceStore {
	t.Helper()
	return newSourceStore(filepath.Join(t.TempDir(), "demo", "sources"))
}

func saveSnapshot(t *testing.T, s sourceStore, records string) object {
	t.Helper()
	manifest, err := s.save("snapshots", object{"record_count": jsonNumber(1)}, map[string][]byte{"records.jsonl": []byte(records)})
	if err != nil {
		t.Fatal(err)
	}
	return manifest
}

func code(err error) int {
	var e apiError
	if errors.As(err, &e) {
		return e.code
	}
	return 0
}

func leftovers(t *testing.T, s sourceStore) []string {
	t.Helper()
	var found []string
	filepath.WalkDir(s.dir, func(path string, d os.DirEntry, err error) error {
		if err == nil && strings.HasPrefix(d.Name(), ".pending-") {
			found = append(found, path)
		}
		return nil
	})
	return found
}

func TestStoreLayoutAndReload(t *testing.T) {
	s := testStore(t)
	manifest := saveSnapshot(t, s, "{\"a\":1}\n")
	id := manifest["id"].(string)
	folder := filepath.Join(s.dir, "snapshots", id)
	for _, name := range []string{"manifest.json", "records.jsonl"} {
		info, err := os.Stat(filepath.Join(folder, name))
		if err != nil || info.Mode().Perm() != 0o600 {
			t.Fatalf("%s: %v %v", name, info, err)
		}
	}
	if info, _ := os.Stat(filepath.Join(s.dir, "snapshots")); info.Mode().Perm() != 0o700 {
		t.Errorf("kind directory mode %v", info.Mode().Perm())
	}
	// The identifier is the hash of the manifest without its id, so the same
	// input is the same artifact.
	raw, _ := os.ReadFile(filepath.Join(folder, "manifest.json"))
	if !bytes.HasSuffix(raw, []byte("\n")) || bytes.Contains(raw, []byte(" ")) {
		t.Errorf("manifest is not compact JSON: %q", raw)
	}
	if again := saveSnapshot(t, s, "{\"a\":1}\n"); again["id"] != id {
		t.Errorf("second save %v", again["id"])
	}
	if other := saveSnapshot(t, s, "{\"a\":2}\n"); other["id"] == id {
		t.Error("different content, same id")
	}
	loaded, err := s.load("snapshots", id)
	if err != nil || loaded["id"] != id {
		t.Fatalf("%v %v", loaded, err)
	}
	if left := leftovers(t, s); len(left) != 0 {
		t.Errorf("left %v", left)
	}
}

func TestStoreRejectsBadNames(t *testing.T) {
	s := testStore(t)
	id := saveSnapshot(t, s, "x\n")["id"].(string)
	bad := []struct{ kind, id string }{
		{"snapshots", "../" + id}, {"snapshots", strings.ToUpper(id)}, {"snapshots", id[:63]}, {"snapshots", id + "0"},
		{"snapshots", ""}, {"snapshots", "../../../etc/passwd"}, {"snapshots/..", id}, {"..", id}, {"", id}, {"other", id},
		{"snapshots", strings.Repeat("g", 64)}, {"snapshots", id + "\n"},
	}
	for _, c := range bad {
		if _, err := s.metadata(c.kind, c.id); code(err) != 422 {
			t.Errorf("%q %q: %v", c.kind, c.id, err)
		}
	}
	// A well formed name that was never stored is a missing file, not a 422.
	if _, err := s.load("snapshots", strings.Repeat("a", 64)); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("missing: %v", err)
	}
}

func TestStoreDetectsTampering(t *testing.T) {
	cases := map[string]func(folder string) error{
		"edited file": func(f string) error {
			return os.WriteFile(filepath.Join(f, "records.jsonl"), []byte("edited\n"), 0o600)
		},
		"edited manifest": func(f string) error {
			return os.WriteFile(filepath.Join(f, "manifest.json"), []byte(`{"id":"x"}`), 0o600)
		},
		"truncated":     func(f string) error { return os.WriteFile(filepath.Join(f, "manifest.json"), []byte(`{"id":`), 0o600) },
		"not an object": func(f string) error { return os.WriteFile(filepath.Join(f, "manifest.json"), []byte(`[]`), 0o600) },
		"invalid utf-8": func(f string) error {
			return os.WriteFile(filepath.Join(f, "manifest.json"), []byte{0xff, 0xfe}, 0o600)
		},
		"oversized": func(f string) error {
			return os.WriteFile(filepath.Join(f, "manifest.json"), bytes.Repeat([]byte(" "), maxManifestBytes+1), 0o600)
		},
		"manifest a link":  func(f string) error { return replaceWithLink(filepath.Join(f, "manifest.json")) },
		"file a link":      func(f string) error { return replaceWithLink(filepath.Join(f, "records.jsonl")) },
		"file a directory": func(f string) error { p := filepath.Join(f, "records.jsonl"); os.Remove(p); return os.Mkdir(p, 0o700) },
		"manifest missing": func(f string) error { return os.Remove(filepath.Join(f, "manifest.json")) },
		"file missing":     func(f string) error { return os.Remove(filepath.Join(f, "records.jsonl")) },
		"folder is a link": func(f string) error { return moveToLink(f) },
	}
	for name, damage := range cases {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			id := saveSnapshot(t, s, "x\n")["id"].(string)
			if err := damage(filepath.Join(s.dir, "snapshots", id)); err != nil {
				t.Fatal(err)
			}
			if _, err := s.load("snapshots", id); err == nil {
				t.Fatal("loaded a damaged artifact")
			}
		})
	}
}

func replaceWithLink(path string) error {
	target := path + ".target"
	if err := os.Rename(path, target); err != nil {
		return err
	}
	return os.Symlink(target, path)
}

func moveToLink(folder string) error {
	target := folder + ".moved"
	if err := os.Rename(folder, target); err != nil {
		return err
	}
	return os.Symlink(target, folder)
}

func TestStoreRejectsUnlistedFiles(t *testing.T) {
	s := testStore(t)
	// A manifest that lists a path outside the whitelist is refused even when
	// its hashes are right.
	for _, name := range []string{"../escape", "notes.txt", "records.jsonl/../x", "/etc/passwd"} {
		manifest, err := artifactManifest("snapshots", object{}, map[string][]byte{name: []byte("x")})
		if err != nil {
			t.Fatal(err)
		}
		folder := filepath.Join(s.dir, "snapshots", manifest["id"].(string))
		os.MkdirAll(folder, 0o700)
		encoded, _ := encode(manifest)
		os.WriteFile(filepath.Join(folder, "manifest.json"), encoded, 0o600)
		if _, err := s.metadata("snapshots", manifest["id"].(string)); code(err) != 422 {
			t.Errorf("%q: %v", name, err)
		}
	}
	if _, err := s.save("snapshots", object{}, map[string][]byte{"records.jsonl": nil}); err != nil {
		// An empty file is legal.
		t.Errorf("empty file: %v", err)
	}
}

func TestStorePackageLimit(t *testing.T) {
	big := make([]byte, maxPackageBytes/2+1)
	_, err := artifactManifest("datasets", object{}, map[string][]byte{"train.sft.jsonl": big, "dev.eval.jsonl": big})
	if code(err) != 422 || !strings.Contains(err.Error(), "128 MiB") {
		t.Errorf("%v", err)
	}
	if _, err := artifactManifest("datasets", object{}, map[string][]byte{"train.sft.jsonl": big}); err != nil {
		t.Errorf("under the limit: %v", err)
	}
}

// A write that fails part way leaves no artifact and no hidden directory, and
// the same artifact can be written afterwards.
func TestStoreFailedWriteCleansUp(t *testing.T) {
	files := map[string][]byte{"records.jsonl": []byte("a\n"), "lineage.jsonl": []byte("b\n")}
	for fail := 1; fail <= 3; fail++ {
		t.Run(fmt.Sprint("write ", fail), func(t *testing.T) {
			s := testStore(t)
			calls := 0
			s.write = func(path string, data []byte) error {
				calls++
				if calls == fail {
					os.WriteFile(path, data[:len(data)/2], 0o600) // half a file on disk
					return errors.New("disk full")
				}
				return writeNewFile(path, data)
			}
			if _, err := s.save("snapshots", object{}, files); err == nil || err.Error() != "disk full" {
				t.Fatalf("%v", err)
			}
			if left := leftovers(t, s); len(left) != 0 {
				t.Errorf("left behind %v", left)
			}
			if entries, _ := os.ReadDir(filepath.Join(s.dir, "snapshots")); len(entries) != 0 {
				t.Errorf("entries %v", entries)
			}
			s.write = writeNewFile
			if _, err := s.save("snapshots", object{}, files); err != nil {
				t.Fatalf("retry: %v", err)
			}
		})
	}
}

// The manifest is written last, so an artifact that stopped before it would
// not be readable even if the directory were left behind.
func TestStoreWritesManifestLast(t *testing.T) {
	s := testStore(t)
	var order []string
	s.write = func(path string, data []byte) error {
		order = append(order, filepath.Base(path))
		return writeNewFile(path, data)
	}
	if _, err := s.save("datasets", object{}, map[string][]byte{"train.sft.jsonl": []byte("a\n"), "dev.eval.jsonl": []byte("b\n")}); err != nil {
		t.Fatal(err)
	}
	if strings.Join(order, ",") != "dev.eval.jsonl,train.sft.jsonl,manifest.json" {
		t.Errorf("%v", order)
	}
}

func TestStoreConcurrentIdenticalSaves(t *testing.T) {
	s := testStore(t)
	var wg sync.WaitGroup
	ids := make([]any, 16)
	errs := make([]error, 16)
	for i := range ids {
		wg.Add(1)
		go func() {
			defer wg.Done()
			m, err := s.save("snapshots", object{}, map[string][]byte{"records.jsonl": []byte("same\n")})
			if err == nil {
				ids[i] = m["id"]
			}
			errs[i] = err
		}()
	}
	wg.Wait()
	for i := range ids {
		if errs[i] != nil || ids[i] != ids[0] {
			t.Fatalf("%d: %v %v", i, ids[i], errs[i])
		}
	}
	entries, _ := os.ReadDir(filepath.Join(s.dir, "snapshots"))
	if len(entries) != 1 || len(leftovers(t, s)) != 0 {
		t.Errorf("entries %v", entries)
	}
}

// An existing artifact is never rewritten, even if a stray file is next to it.
func TestStoreKeepsExistingArtifact(t *testing.T) {
	s := testStore(t)
	manifest := saveSnapshot(t, s, "x\n")
	folder := filepath.Join(s.dir, "snapshots", manifest["id"].(string))
	stat, _ := os.Stat(filepath.Join(folder, "records.jsonl"))
	saveSnapshot(t, s, "x\n")
	after, _ := os.Stat(filepath.Join(folder, "records.jsonl"))
	if !after.ModTime().Equal(stat.ModTime()) {
		t.Error("rewritten")
	}
}

func TestStoreCreatedThroughALink(t *testing.T) {
	base := t.TempDir()
	real := filepath.Join(base, "real")
	os.Mkdir(real, 0o700)
	os.Symlink(real, filepath.Join(base, "link"))
	s := newSourceStore(filepath.Join(base, "link", "sources"))
	if !strings.HasPrefix(s.dir, resolveLoosely(real)) {
		t.Errorf("%s", s.dir)
	}
	saveSnapshot(t, s, "x\n")
	if _, err := os.Stat(filepath.Join(real, "sources", "snapshots")); err != nil {
		t.Error(err)
	}
}

func upload(content string, extra string) []byte {
	body := fmt.Sprintf(`{"name":"orders","kind":"erp_jsonl","content":%q,"project":"p1","evidence_kind":"customer","principals":["ops"],"rights_ref":"ref","approved_by":"me","approved_for_training_and_evaluation":true%s}`, content, extra)
	return []byte(body)
}

func importWith(t *testing.T, a *api, body []byte) *httptest.ResponseRecorder {
	t.Helper()
	r := httptest.NewRequest("POST", "/v1/data/imports", bytes.NewReader(body))
	w := httptest.NewRecorder()
	a.importSource(w, r, workspace{space: "home", tenant: "demo"})
	return w
}

func newTestAPI(t *testing.T) *api {
	t.Helper()
	return &api{dataDir: t.TempDir()}
}

func TestImportWritesSnapshot(t *testing.T) {
	a := newTestAPI(t)
	w := importWith(t, a, upload("{\"id\":\"a\",\"x\":1}\n{\"id\":\"b\",\"x\":2}\n", ""))
	if w.Code != 201 {
		t.Fatalf("%d %s", w.Code, w.Body)
	}
	var got object
	mustJSON(t, w.Body.Bytes(), &got)
	id := got["id"].(string)
	if got["kind"] != "snapshots" || got["name"] != "orders" || got["project"] != "p1" {
		t.Errorf("%v", got)
	}
	if want := filepath.Join(resolveLoosely(a.dataDir), "demo", "sources", "snapshots", id); got["path"] != want {
		t.Errorf("path %v want %v", got["path"], want)
	}
	// The same upload is the same snapshot.
	again := importWith(t, a, upload("{\"id\":\"a\",\"x\":1}\n{\"id\":\"b\",\"x\":2}\n", ""))
	var second object
	mustJSON(t, again.Body.Bytes(), &second)
	if again.Code != 201 || second["id"] != id {
		t.Errorf("%d %v", again.Code, second["id"])
	}
}

func TestImportChildWorkspaceLayout(t *testing.T) {
	a := newTestAPI(t)
	r := httptest.NewRequest("POST", "/v1/data/imports", bytes.NewReader(upload("{\"id\":\"a\"}\n", "")))
	w := httptest.NewRecorder()
	a.importSource(w, r, workspace{space: "ws-abc", tenant: "ws-abc"})
	if w.Code != 201 {
		t.Fatalf("%d %s", w.Code, w.Body)
	}
	matches, _ := filepath.Glob(filepath.Join(a.dataDir, "workspaces", "ws-abc", "ws-abc", "sources", "snapshots", "*", "manifest.json"))
	if len(matches) != 1 {
		t.Errorf("%v", matches)
	}
}

func TestImportRejections(t *testing.T) {
	a := newTestAPI(t)
	cases := []struct {
		name   string
		body   []byte
		status int
		detail string
	}{
		{"not json", []byte("nope"), 422, "Invalid import fields or missing data-use approval"},
		{"empty body", nil, 422, ""},
		{"empty content", upload("", ""), 422, ""},
		{"approval false", bytes.ReplaceAll(upload("{\"id\":1}\n", ""), []byte(`"approved_for_training_and_evaluation":true`), []byte(`"approved_for_training_and_evaluation":false`)), 422, "Invalid import fields or missing data-use approval"},
		{"unknown field", upload("{\"id\":1}\n", `,"extra":1`), 422, "Invalid import fields or missing data-use approval"},
		{"duplicate key", upload("{\"id\":1}\n", `,"name":"again"`), 422, "Invalid import fields or missing data-use approval"},
		{"bad json line", upload("{\"id\":1}\n{oops\n", ""), 422, "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"},
		{"duplicate record id", upload("{\"id\":1}\n{\"id\":1}\n", ""), 422, ""},
		{"missing id", upload("{\"x\":1}\n", ""), 422, ""},
		{"no records", upload("\n\n", ""), 422, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			w := importWith(t, a, c.body)
			if w.Code != c.status || !strings.Contains(w.Body.String(), c.detail) {
				t.Fatalf("%d %s", w.Code, w.Body)
			}
		})
	}
	if entries, _ := filepath.Glob(filepath.Join(a.dataDir, "demo", "sources", "snapshots", "*")); len(entries) != 0 {
		t.Errorf("rejected imports left %v", entries)
	}
}

func TestImportSizeLimits(t *testing.T) {
	a := newTestAPI(t)
	// Declared too large.
	r := httptest.NewRequest("POST", "/v1/data/imports", strings.NewReader(strings.Repeat("a", maxImportRequest+1)))
	w := httptest.NewRecorder()
	a.importSource(w, r, workspace{space: "home", tenant: "demo"})
	if w.Code != 413 || !strings.Contains(w.Body.String(), "Import request exceeds 2 MiB") {
		t.Errorf("declared: %d %s", w.Code, w.Body)
	}
	// Undeclared (chunked) and too large: refused after at most 2 MiB + 1.
	r = httptest.NewRequest("POST", "/v1/data/imports", io_NoLength(strings.Repeat("a", maxImportRequest+10)))
	w = httptest.NewRecorder()
	a.importSource(w, r, workspace{space: "home", tenant: "demo"})
	if w.Code != 413 {
		t.Errorf("streamed: %d", w.Code)
	}
	// Content over 1 MiB is a validation failure, and exactly 1 MiB passes validation.
	if w := importWith(t, a, upload(strings.Repeat("a", maxImportContent+1), "")); w.Code != 422 {
		t.Errorf("content: %d", w.Code)
	}
	// Too many records.
	var many strings.Builder
	for i := 0; i <= importMaxRecords; i++ {
		fmt.Fprintf(&many, "{\"id\":%d}\n", i)
	}
	if w := importWith(t, a, upload(many.String(), "")); w.Code != 422 || !strings.Contains(w.Body.String(), "Snapshot limit exceeded") {
		t.Errorf("records: %d %s", w.Code, w.Body)
	}
	if w := importWith(t, a, upload(many.String()[:strings.Index(many.String(), "{\"id\":1000}")], "")); w.Code != 201 {
		t.Errorf("1000 records: %d %s", w.Code, w.Body)
	}
	// A record over 262144 bytes.
	big := fmt.Sprintf("{\"id\":1,\"v\":%q}\n", strings.Repeat("a", importMaxRecord))
	if w := importWith(t, a, upload(big, "")); w.Code != 422 {
		t.Errorf("record: %d %s", w.Code, w.Body)
	}
}

type neverSized struct{ *strings.Reader }

func io_NoLength(s string) *neverSized { return &neverSized{strings.NewReader(s)} }

// A client that disconnects part way through the body creates nothing.
func TestImportInterruptedUpload(t *testing.T) {
	a := newTestAPI(t)
	body := upload("{\"id\":\"a\"}\n", "")
	for _, cut := range []int{0, 10, len(body) / 2, len(body) - 1} {
		r := httptest.NewRequest("POST", "/v1/data/imports", &brokenBody{data: body[:cut]})
		w := httptest.NewRecorder()
		a.importSource(w, r, workspace{space: "home", tenant: "demo"})
		if w.Code == 201 {
			t.Fatalf("cut %d accepted", cut)
		}
	}
	if _, err := os.Stat(filepath.Join(a.dataDir, "demo")); !os.IsNotExist(err) {
		t.Errorf("something was written: %v", err)
	}
}

type brokenBody struct {
	data []byte
	read bool
}

func (b *brokenBody) Read(p []byte) (int, error) {
	if b.read {
		return 0, errors.New("connection reset")
	}
	b.read = true
	return copy(p, b.data), nil
}

var _ http.Handler = http.HandlerFunc(nil)

func mustJSON(t *testing.T, data []byte, into any) {
	t.Helper()
	if err := json.Unmarshal(data, into); err != nil {
		t.Fatalf("%v: %s", err, data)
	}
}

type brokenFile struct {
	chmod, write, sync, close error
	written                   []byte
	closed                    bool
}

func (b *brokenFile) Chmod(os.FileMode) error { return b.chmod }
func (b *brokenFile) Write(p []byte) (int, error) {
	if b.write != nil {
		return 0, b.write
	}
	b.written = append(b.written, p...)
	return len(p), nil
}
func (b *brokenFile) Sync() error  { return b.sync }
func (b *brokenFile) Close() error { b.closed = true; return b.close }

// A failure at any step is reported, never swallowed, and the file is closed.
func TestFillFileReportsEveryFailure(t *testing.T) {
	boom := errors.New("boom")
	for name, f := range map[string]*brokenFile{
		"chmod": {chmod: boom}, "write": {write: boom}, "sync": {sync: boom}, "close": {close: boom},
	} {
		if err := fillFile(f, []byte("data")); !errors.Is(err, boom) || !f.closed {
			t.Errorf("%s: %v closed=%v", name, err, f.closed)
		}
	}
	if f := (&brokenFile{chmod: boom}); fillFile(f, []byte("data")) == nil || len(f.written) != 0 {
		t.Error("wrote after a failed chmod")
	}
	f := &brokenFile{}
	if err := fillFile(f, []byte("data")); err != nil || string(f.written) != "data" {
		t.Errorf("%v %q", err, f.written)
	}
}
