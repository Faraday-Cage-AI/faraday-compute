package main

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

func writeTree(t *testing.T, root string, files map[string]string) {
	t.Helper()
	for name, content := range files {
		path := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

func realTemp(t *testing.T) string {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return dir
}

var tinyModel = map[string]string{
	"config.json": "{}", "tokenizer_config.json": "{}", "tokenizer.json": "{}",
	"model.safetensors": "weights",
}

func TestInspectModelDigestsEveryFile(t *testing.T) {
	root := realTemp(t)
	writeTree(t, root, tinyModel)
	model, err := inspectModel(root)
	if err != nil {
		t.Fatal(err)
	}
	files := model["files"].(object)
	if len(files) != 4 || model["file_count"].(interface{ String() string }).String() != "4" {
		t.Fatalf("%v", model)
	}
	body := object{"schema_version": jsonInt(1), "format": "transformers-safetensors", "files": files}
	encoded, _ := encode(body)
	if model["sha256"] != sha(encoded) {
		t.Fatal("the model identity is not the digest of its file inventory")
	}
	// Sharded weights and nested directories are part of the same identity.
	writeTree(t, root, map[string]string{"extra/shard.bin": "x"})
	again, err := inspectModel(root)
	if err != nil || again["sha256"] == model["sha256"] {
		t.Fatalf("%v %v", again, err)
	}
}

func TestInspectModelRefusals(t *testing.T) {
	cases := map[string]struct {
		prepare func(root string)
		message string
	}{
		"missing weights": {func(root string) { os.Remove(filepath.Join(root, "model.safetensors")) }, "Use a complete model with config, tokenizer and safetensors weights"},
		"missing config":  {func(root string) { os.Remove(filepath.Join(root, "config.json")) }, "Use a complete model with config, tokenizer and safetensors weights"},
		"nested weights only": {func(root string) {
			os.Remove(filepath.Join(root, "model.safetensors"))
			writeTree(t, root, map[string]string{"sub/model.safetensors": "x"})
		}, "Use a complete model with config, tokenizer and safetensors weights"},
		"odd name":  {func(root string) { writeTree(t, root, map[string]string{"bad name": "x"}) }, "Model snapshot contains an unsupported filename"},
		"dot start": {func(root string) { writeTree(t, root, map[string]string{".hidden": "x"}) }, "Model snapshot contains an unsupported filename"},
		"link": {func(root string) {
			os.Symlink(filepath.Join(root, "config.json"), filepath.Join(root, "link.json"))
		}, "Model snapshots cannot contain symbolic links"},
		"linked directory": {func(root string) {
			os.Mkdir(filepath.Join(root+"-other"), 0o700)
			os.Symlink(root+"-other", filepath.Join(root, "dir"))
		}, "Model snapshots cannot contain symbolic links"},
		"fifo": {func(root string) { syscall.Mkfifo(filepath.Join(root, "pipe"), 0o600) }, "Model inputs must be regular files"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			root := realTemp(t)
			writeTree(t, root, tinyModel)
			c.prepare(root)
			_, err := inspectModel(root)
			var e apiError
			if !errors.As(err, &e) || e.code != 422 || e.message != c.message {
				t.Fatalf("got %v", err)
			}
		})
	}
	if _, err := inspectModel(filepath.Join(realTemp(t), "absent")); code(err) != 422 || !strings.Contains(err.Error(), "Choose a complete local model directory") {
		t.Fatalf("%v", err)
	}
}

func TestInspectModelFileLimit(t *testing.T) {
	root := realTemp(t)
	writeTree(t, root, tinyModel)
	for i := 0; i < maxModelFiles; i++ {
		os.WriteFile(filepath.Join(root, "f"+strings.Repeat("x", 1)+string(rune('a'+i%26))+string(rune('a'+i/26%26))+string(rune('a'+i/676))), nil, 0o600)
	}
	if _, err := inspectModel(root); err == nil || !strings.Contains(err.Error(), "exceeds 4096 files") {
		t.Fatalf("%v", err)
	}
}

func TestAdapterSnapshotRules(t *testing.T) {
	good := map[string]string{"adapter_config.json": "{}", "adapter_model.safetensors": "tensors"}
	root := realTemp(t)
	writeTree(t, root, good)
	snapshot, err := adapterSnapshot(root)
	if err != nil || snapshot["format"] != "peft-safetensors" {
		t.Fatalf("%v %v", snapshot, err)
	}
	// A README is allowed and listed. Anything else, or a missing file, is not.
	writeTree(t, root, map[string]string{"README.md": "notes"})
	withReadme, err := adapterSnapshot(root)
	if err != nil || len(withReadme["files"].(object)) != 3 || withReadme["sha256"] == snapshot["sha256"] {
		t.Fatalf("%v %v", withReadme, err)
	}
	for name, change := range map[string]func(string){
		"extra":   func(r string) { writeTree(t, r, map[string]string{"extra.bin": "x"}) },
		"missing": func(r string) { os.Remove(filepath.Join(r, "adapter_config.json")) },
		"nested":  func(r string) { os.Mkdir(filepath.Join(r, "sub"), 0o700) },
	} {
		t.Run(name, func(t *testing.T) {
			r := realTemp(t)
			writeTree(t, r, good)
			change(r)
			if _, err := adapterSnapshot(r); code(err) != 422 {
				t.Fatalf("%v", err)
			}
		})
	}
	// A link in place of a file is an I/O failure, never an identity.
	r := realTemp(t)
	writeTree(t, r, good)
	os.Remove(filepath.Join(r, "adapter_model.safetensors"))
	os.Symlink(filepath.Join(root, "adapter_model.safetensors"), filepath.Join(r, "adapter_model.safetensors"))
	if _, err := adapterSnapshot(r); err == nil || code(err) != 0 {
		t.Fatalf("%v", err)
	}
}

func TestReceiptIsBoundedAndPinned(t *testing.T) {
	body := object{"schema_version": jsonInt(1), "kind": "causal-lm", "state": "requires_evaluation",
		"binding": object{}, "training": object{}, "model": object{}, "adapter": object{}}
	encoded, _ := encode(body)
	digest := sha(encoded)
	body["sha256"] = digest
	stored, _ := encode(body)
	root := realTemp(t)
	writeTree(t, root, map[string]string{receiptName: string(stored)})
	if _, err := readReceipt(root, digest); err != nil {
		t.Fatal(err)
	}
	for name, run := range map[string]func() error{
		"another digest": func() error { _, err := readReceipt(root, strings.Repeat("0", 64)); return err },
		"not a digest":   func() error { _, err := readReceipt(root, "ABC"); return err },
		"oversized": func() error {
			r := realTemp(t)
			writeTree(t, r, map[string]string{receiptName: strings.Repeat(" ", maxManifestBytes+1)})
			_, err := readReceipt(r, digest)
			return err
		},
		"duplicate keys": func() error {
			r := realTemp(t)
			writeTree(t, r, map[string]string{receiptName: `{"a":1,"a":2}`})
			_, err := readReceipt(r, digest)
			return err
		},
		"extra key": func() error {
			r := realTemp(t)
			extra := body
			extra["more"] = true
			text, _ := encode(extra)
			delete(extra, "more")
			writeTree(t, r, map[string]string{receiptName: string(text)})
			_, err := readReceipt(r, digest)
			return err
		},
		"fifo": func() error {
			r := realTemp(t)
			syscall.Mkfifo(filepath.Join(r, receiptName), 0o600)
			_, err := readReceipt(r, digest)
			return err
		},
	} {
		if err := run(); code(err) != 422 {
			t.Errorf("%s: %v", name, err)
		}
	}
	// A link, or a missing file, is storage trouble: 503 through managedError.
	linked := realTemp(t)
	os.Symlink(filepath.Join(root, receiptName), filepath.Join(linked, receiptName))
	if _, err := readReceipt(linked, digest); err == nil || code(err) != 0 {
		t.Errorf("link: %v", err)
	}
	if _, err := readReceipt(realTemp(t), digest); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("missing: %v", err)
	}
}

func TestReceiptMustMatchTheAuthorizedRun(t *testing.T) {
	binding := object{"run_id": strings.Repeat("a", 32), "method": "sft", "dataset_sha256": strings.Repeat("1", 64),
		"base_model_sha256": strings.Repeat("2", 64), "max_steps": jsonInt(2), "tenant": "demo", "contract_sha256": strings.Repeat("3", 64)}
	training := func(changes object) object {
		t := object{"method": "sft", "dataset_sha256": binding["dataset_sha256"], "base_model_sha256": binding["base_model_sha256"], "steps": jsonInt(2)}
		for key, value := range changes {
			t[key] = value
		}
		return t
	}
	write := func(t *testing.T, manifest object) (string, string) {
		body := object{}
		for k, v := range manifest {
			body[k] = v
		}
		encoded, _ := encode(body)
		body["sha256"] = sha(encoded)
		stored, _ := encode(body)
		root := realTemp(t)
		writeTree(t, root, map[string]string{receiptName: string(stored)})
		return root, sha(encoded)
	}
	base := func(changes object) object {
		m := object{"schema_version": jsonInt(1), "kind": "causal-lm", "state": "requires_evaluation",
			"binding": binding, "training": training(nil), "model": object{}, "adapter": object{}}
		for key, value := range changes {
			m[key] = value
		}
		return m
	}
	root, digest := write(t, base(nil))
	if _, err := verifyReceipt(root, binding, digest); err != nil {
		t.Fatal(err)
	}
	for name, changes := range map[string]object{
		"steps over the limit": {"training": training(object{"steps": jsonInt(3)})},
		"other dataset":        {"training": training(object{"dataset_sha256": strings.Repeat("9", 64)})},
		"other base":           {"training": training(object{"base_model_sha256": strings.Repeat("9", 64)})},
		"other method":         {"training": training(object{"method": "dpo"})},
		"other binding":        {"binding": object{"run_id": strings.Repeat("b", 32)}},
		"wrong state":          {"state": "approved"},
		"wrong kind":           {"kind": "reward-model"},
		"wrong schema":         {"schema_version": jsonInt(2)},
	} {
		root, digest := write(t, base(changes))
		if _, err := verifyReceipt(root, binding, digest); code(err) != 422 {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestPlainPathRefusesLinks(t *testing.T) {
	root := realTemp(t)
	os.Mkdir(filepath.Join(root, "real"), 0o700)
	os.Symlink(filepath.Join(root, "real"), filepath.Join(root, "alias"))
	if _, err := plainPath(filepath.Join(root, "real", "file")); err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{filepath.Join(root, "alias"), filepath.Join(root, "alias", "file")} {
		if _, err := plainPath(path); code(err) != 422 {
			t.Errorf("%s: %v", path, err)
		}
	}
}

func TestRunFolderOnlyTakesRunIdentifiers(t *testing.T) {
	root := realTemp(t)
	profile := object{"compute": object{"shared_root": root}}
	id := strings.Repeat("a1", 16)
	folder, err := runFolder(profile, id)
	if err != nil || folder != filepath.Join(root, "runs", id) {
		t.Fatalf("%v %v", folder, err)
	}
	for _, bad := range []string{"", "../etc", strings.Repeat("A", 32), strings.Repeat("a", 31), id + "/x"} {
		if _, err := runFolder(profile, bad); code(err) != 422 {
			t.Errorf("%q: %v", bad, err)
		}
	}
}

func TestManagedErrorsFollowPython(t *testing.T) {
	for _, c := range []struct {
		err    error
		status int
		body   string
	}{
		{conflict("Consent was withdrawn"), 409, "Consent was withdrawn"},
		{valueError("Exported model files changed"), 422, "Exported model files changed"},
		{notFound, 404, "Resource not found"},
		{os.ErrNotExist, 503, storageTrouble},
		{syscall.ELOOP, 503, storageTrouble},
	} {
		w := httptest.NewRecorder()
		managedError(w, c.err)
		if w.Code != c.status || !strings.Contains(w.Body.String(), c.body) {
			t.Errorf("%v: %d %s", c.err, w.Code, w.Body)
		}
	}
}

func TestManagedRoutesValidateBeforeStorage(t *testing.T) {
	a := &api{}
	for path, status := range map[string]int{
		"/v1/managed-runs/nope/artifact":                           422,
		"/v1/managed-runs/nope/files/merged/config.json":           422,
		"/v1/managed-runs/nope/adapter":                            422,
		"/v1/managed-runs/" + strings.Repeat("a", 32) + "/adapter": 503,
	} {
		w := httptest.NewRecorder()
		if !a.managedReads(w, httptest.NewRequest("GET", path, nil), workspace{"home", "home", "demo"}, principal{}) || w.Code != status {
			t.Errorf("%s: %d %s", path, w.Code, w.Body)
		}
	}
	w := httptest.NewRecorder()
	a.managedReads(w, httptest.NewRequest("POST", "/v1/managed-runs/"+strings.Repeat("a", 32)+"/artifact", nil), workspace{}, principal{})
	if w.Code != http.StatusMethodNotAllowed || w.Header().Get("Allow") != "GET" {
		t.Errorf("%d %v", w.Code, w.Header())
	}
	if a.managedReads(httptest.NewRecorder(), httptest.NewRequest("GET", "/v1/managed-runs/catalog", nil), workspace{}, principal{}) {
		t.Error("another managed route was taken")
	}
}
