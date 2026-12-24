package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// datasetFixture is one entry of testdata/dataset_cases.json, which
// gen_dataset_cases.py produced with Python's own SourceStore.
type datasetFixture struct {
	Name          string `json:"name"`
	Content       string `json:"content"`
	Snapshot      string `json:"snapshot"`
	SnapshotError string `json:"snapshot_error"`
	Builds        []struct {
		Body          object            `json:"body"`
		Error         string            `json:"error"`
		ID            string            `json:"id"`
		Counts        map[string]int    `json:"counts"`
		GroupCounts   map[string]int    `json:"group_counts"`
		Files         map[string]string `json:"files"`
		SplitSeed     string            `json:"split_seed"`
		TrainFraction json.Number       `json:"train_fraction"`
	} `json:"builds"`
}

func loadDatasetFixtures(t *testing.T) []datasetFixture {
	t.Helper()
	raw, err := os.ReadFile("testdata/dataset_cases.json")
	if err != nil {
		t.Fatal(err)
	}
	var fixtures []datasetFixture
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if err := dec.Decode(&fixtures); err != nil {
		t.Fatal(err)
	}
	return fixtures
}

func fixtureUpload(content string) *uploadSource {
	return &uploadSource{
		name: "orders", kind: "erp_jsonl", content: content, project: "claims",
		evidenceKind: "synthetic", idField: "id", principals: []string{"ops"},
		rightsRef: "contract-7", approvedBy: "legal",
	}
}

// Every dataset Python builds from these records is the same artifact in Go:
// the identifier covers the spec, the sources, the counts, every file and the
// lineage that records each case's split.
func TestDatasetBuildsMatchPython(t *testing.T) {
	fixtures := loadDatasetFixtures(t)
	var built, refused int
	for _, fixture := range fixtures {
		store := newSourceStore(t.TempDir())
		upload := fixtureUpload(fixture.Content)
		records, err := readUploadedRecords(upload)
		if err == nil {
			var snapshot object
			if snapshot, err = store.snapshot(upload, "demo", records); err == nil && snapshot["id"] != fixture.Snapshot {
				t.Fatalf("%s: snapshot %v, Python %s", fixture.Name, snapshot["id"], fixture.Snapshot)
			}
		}
		if fixture.SnapshotError != "" {
			if err == nil || err.Error() != fixture.SnapshotError {
				t.Fatalf("%s: snapshot error %v, Python %q", fixture.Name, err, fixture.SnapshotError)
			}
			continue
		}
		if err != nil {
			t.Fatalf("%s: %v", fixture.Name, err)
		}
		for _, c := range fixture.Builds {
			body := c.Body
			spec, errs := parseDatasetSpec(body)
			if len(errs) > 0 {
				t.Fatalf("%s %v: rejected a valid spec: %v", fixture.Name, body, errs)
			}
			manifest, err := store.build(spec, !spec.seedGiven)
			if c.Error != "" {
				var e apiError
				if !errors.As(err, &e) || e.code != 422 || e.message != c.Error {
					t.Errorf("%s %v:\n got    %v\n Python %q", fixture.Name, body, err, c.Error)
				}
				refused++
				continue
			}
			if err != nil {
				t.Errorf("%s %v: %v, Python built %s", fixture.Name, body, err, c.ID)
				continue
			}
			built++
			if manifest["id"] != c.ID {
				t.Errorf("%s %v: dataset %v, Python %s", fixture.Name, body, manifest["id"], c.ID)
				continue
			}
			spec2 := obj(manifest["spec"])
			if spec2["split_seed"] != c.SplitSeed || string(spec2["train_fraction"].(json.Number)) != string(c.TrainFraction) {
				t.Errorf("%s %v: spec %v", fixture.Name, body, spec2)
			}
			if got := toIntMap(obj(manifest["counts"])); !reflect.DeepEqual(got, c.Counts) {
				t.Errorf("%s %v: counts %v, Python %v", fixture.Name, body, got, c.Counts)
			}
			if got := toIntMap(obj(manifest["group_counts"])); !reflect.DeepEqual(got, c.GroupCounts) {
				t.Errorf("%s %v: group counts %v, Python %v", fixture.Name, body, got, c.GroupCounts)
			}
			files := map[string]string{}
			for name, digest := range obj(manifest["files"]) {
				files[name] = str(digest)
			}
			if !reflect.DeepEqual(files, c.Files) {
				t.Errorf("%s %v: files %v, Python %v", fixture.Name, body, files, c.Files)
			}
		}
	}
	// The fixtures must exercise both outcomes, or they prove little.
	if built < 150 || refused < 50 {
		t.Fatalf("only %d datasets built and %d refused", built, refused)
	}
}

func toIntMap(in object) map[string]int {
	out := map[string]int{}
	for key, value := range in {
		out[key] = number(value)
	}
	return out
}

// Building is a pure function of the stored snapshots: it writes the artifact
// and nothing else, and building again changes nothing.
func TestDatasetBuildWritesOnlyTheArtifact(t *testing.T) {
	dir := t.TempDir()
	store := newSourceStore(dir)
	var lines []string
	for n := range 30 {
		lines = append(lines, fmt.Sprintf(`{"id": "r%02d", "q": "Question %d?", "a": "yes", "g": "entity-%d"}`, n, n, n%9))
	}
	upload := fixtureUpload(strings.Join(lines, "\n") + "\n")
	records, err := readUploadedRecords(upload)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.snapshot(upload, "demo", records); err != nil {
		t.Fatal(err)
	}
	snapshots := func() []string {
		var names []string
		filepath.WalkDir(dir, func(path string, d os.DirEntry, err error) error {
			if err == nil && !d.IsDir() {
				rel, _ := filepath.Rel(dir, path)
				names = append(names, rel)
			}
			return nil
		})
		return names
	}
	before := snapshots()
	id := store.listSnapshots(t)[0]
	spec, errs := parseDatasetSpec(object{
		"name": "orders-split", "snapshot_ids": []any{id},
		"input_field": "q", "target_field": "a", "group_field": "g",
	})
	if len(errs) > 0 {
		t.Fatal(errs)
	}
	first, err := store.build(spec, true)
	if err != nil {
		t.Fatal(err)
	}
	after := snapshots()
	added := len(after) - len(before)
	// The manifest, train.sft, train.rl, dev.eval, test.eval and lineage files.
	if added != 6 {
		t.Errorf("a build added %d files: %v", added, after)
	}
	again, err := store.build(spec, true)
	if err != nil || again["id"] != first["id"] || len(snapshots()) != len(after) {
		t.Errorf("a repeated build changed storage: %v %v", err, again["id"])
	}
	for _, name := range after {
		if strings.Contains(name, ".pending-") {
			t.Errorf("pending directory left behind: %s", name)
		}
	}
}

func (s sourceStore) listSnapshots(t *testing.T) []string {
	t.Helper()
	entries, err := os.ReadDir(filepath.Join(s.dir, "snapshots"))
	if err != nil {
		t.Fatal(err)
	}
	var ids []string
	for _, e := range entries {
		ids = append(ids, e.Name())
	}
	return ids
}

// The model-level rules report Python's own words, and nothing else does.
func TestDatasetSpecValidation(t *testing.T) {
	digest := strings.Repeat("a", 64)
	valid := func(change object) object {
		body := object{
			"name": "orders", "snapshot_ids": []any{digest},
			"input_field": "q", "target_field": "a", "group_field": "g",
		}
		for key, value := range change {
			body[key] = value
		}
		return body
	}
	cases := []struct {
		name   string
		change object
		want   string // "type loc msg" of the first error, empty when valid
	}{
		{"valid", object{}, ""},
		{"fractions fill the data", object{"train_fraction": json.Number("0.9"), "dev_fraction": json.Number("0.1")}, "invalid [] Reserve a nonempty test fraction"},
		{"repeated snapshots", object{"snapshot_ids": []any{digest, digest}}, "invalid [] Check this value and its related fields."},
		{"repeated fields", object{"target_field": "q"}, "invalid [] Input, target, group and rejected fields must be distinct"},
		{"huge integer", object{"train_fraction": json.Number(strings.Repeat("9", 400))}, "float_type [train_fraction] Enter a number."},
		{"infinite text", object{"train_fraction": "Infinity"}, "finite_number [train_fraction] Enter a finite number."},
		{"too many snapshots", object{"snapshot_ids": make([]any, 21)}, "too_long [snapshot_ids] Remove entries above the allowed limit."},
		{"unknown field", object{"nope": 1}, "extra_forbidden [field] Remove the unsupported field."},
	}
	for _, c := range cases {
		spec, errs := parseDatasetSpec(valid(c.change))
		if c.want == "" {
			if len(errs) > 0 || spec == nil || spec.trainFraction != 0.6 || spec.splitSeed != "faraday-v1" || spec.seedGiven {
				t.Errorf("%s: %v %+v", c.name, errs, spec)
			}
			continue
		}
		if len(errs) == 0 {
			t.Errorf("%s: accepted", c.name)
			continue
		}
		rec := httptest.NewRecorder()
		respondValidation(rec, errs)
		var got struct {
			Detail []struct {
				Loc  []any
				Msg  string
				Type string
			}
		}
		if err := json.Unmarshal(rec.Body.Bytes(), &got); err != nil || len(got.Detail) == 0 {
			t.Fatalf("%s: %s", c.name, rec.Body.String())
		}
		d := got.Detail[0]
		if line := fmt.Sprintf("%s %v %s", d.Type, d.Loc, d.Msg); line != c.want {
			t.Errorf("%s: %q, want %q", c.name, line, c.want)
		}
	}
}
