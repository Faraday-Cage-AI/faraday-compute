package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// The saved-model reads of managed_api: the run journal, the stored compute
// profile, source approval (artifact_access), the training artifact receipt
// (training_artifact.verify*) and governed downloads of verified weights.
//
// Go only reads. Runs, profiles and the files a worker wrote are created by the
// Python operator; every read checks the same digests Python checks.

var (
	managedAdapterRoute  = regexp.MustCompile(`^/v1/managed-runs/([^/]+)/adapter(?:/([^/]+))?$`)
	managedArtifactRoute = regexp.MustCompile(`^/v1/managed-runs/([^/]+)/artifact$`)
	managedFileRoute     = regexp.MustCompile(`^/v1/managed-runs/([^/]+)/files/(.+)$`)
	hexDigest            = regexp.MustCompile(`^[a-f0-9]{64}$`)
	modelFileName        = regexp.MustCompile(`^[a-zA-Z0-9_-][a-zA-Z0-9._-]*$`)
	adapterFiles         = []string{"adapter_config.json", "adapter_model.safetensors"}
)

const (
	receiptName      = "training-artifact.json"
	maxModelFiles    = 4096
	maxModelBytes    = int64(4) << 40
	downloadChunk    = 1 << 20
	storageTrouble   = "Could not confirm the operation. Check this run before retrying"
	runIntegrity     = "Managed run integrity check failed"
	profileIntegrity = "Stored compute profile integrity check failed"
)

// notFound is Python's KeyError, which the operator reports as a 404.
var notFound = apiError{404, "Resource not found"}

func notAvailable(err error) bool {
	var denied apiError
	return err != nil && !errors.As(err, &denied)
}

// managedError maps what the Python handlers raise to their responses. A
// ValueError is 422 and a Conflict is 409, both carried by apiError. A
// filesystem or database failure is the 503 that managed_api.call reports.
func managedError(w http.ResponseWriter, err error) {
	var e apiError
	switch {
	case errors.As(err, &e):
		reject(w, e.code, e.message)
	case errors.Is(err, context.Canceled):
		http.Error(w, "Internal Server Error", 500)
	default:
		reject(w, 503, storageTrouble)
	}
}

// managedReads serves the verified-weights routes. It reports whether it handled the path.
func (a *api) managedReads(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path := r.URL.Path
	adapter, artifact, files := managedAdapterRoute.FindStringSubmatch(path), managedArtifactRoute.FindStringSubmatch(path), managedFileRoute.FindStringSubmatch(path)
	var id string
	switch {
	case adapter != nil:
		id = adapter[1]
	case artifact != nil:
		id = artifact[1]
	case files != nil:
		id = files[1]
	default:
		return false
	}
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return true
	}
	identifier := traceUUID(id)
	if identifier == "" {
		traceValidation(w, "identifier", "invalid", "Check this value and its related fields.")
		return true
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return true
	}
	identifier = strings.ReplaceAll(identifier, "-", "")
	switch {
	case adapter != nil && adapter[2] == "":
		a.adapterManifest(w, r, ws, identifier)
	case adapter != nil:
		if !slices.Contains(adapterFiles, adapter[2]) {
			reject(w, 404, "Adapter file not found")
			return true
		}
		a.adapterDownload(w, r, ws, p, identifier, adapter[2])
	case artifact != nil:
		a.artifactManifest(w, r, ws, identifier)
	default:
		a.weightsDownload(w, r, ws, p, identifier, files[2])
	}
	return true
}

// loadRun is ManagedStore.get without the compute holds, which no read here needs.
func loadRun(ctx context.Context, q database.Queries, tenant, identifier string) (object, error) {
	var phase, profile, text string
	var revision int64
	err := q.QueryRow(ctx, "SELECT phase, profile, revision, body FROM managed_runs WHERE id=$1 AND tenant=$2", identifier, tenant).Scan(&phase, &profile, &revision, &text)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, notFound
	}
	if err != nil {
		return nil, err
	}
	parsed, ok := strictJSON(text)
	body, isObject := parsed.(object)
	if !ok || !isObject {
		return nil, conflict(runIntegrity)
	}
	stored, ok := body["digest"].(string)
	delete(body, "digest")
	encoded, err := encode(body)
	if err != nil || !ok || sha(encoded) != stored ||
		body["id"] != identifier || body["tenant"] != tenant || body["phase"] != phase ||
		body["profile"] != profile || !isInteger(body["revision"], revision) {
		return nil, conflict(runIntegrity)
	}
	body["digest"] = stored
	return body, nil
}

func isInteger(v any, want int64) bool {
	n, ok := v.(interface{ Int64() (int64, error) })
	if !ok {
		return false
	}
	got, err := n.Int64()
	return err == nil && got == want
}

// loadProfile is ManagedStore.saved_profile. Only the fields access checks read are interpreted.
func loadProfile(ctx context.Context, q database.Queries, tenant string, run object) (object, error) {
	var digestColumn, text string
	err := q.QueryRow(ctx, "SELECT digest, body FROM managed_profiles WHERE name=$1 AND tenant=$2", str(run["profile"]), tenant).Scan(&digestColumn, &text)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, conflict("The saved model's storage configuration is unavailable")
	}
	if err != nil {
		return nil, err
	}
	parsed, ok := strictJSON(text)
	body, isObject := parsed.(object)
	if !ok || !isObject {
		return nil, conflict(profileIntegrity)
	}
	encoded, err := encode(body)
	if err != nil || digestColumn != str(run["profile_digest"]) || sha(encoded) != digestColumn {
		return nil, conflict(profileIntegrity)
	}
	if body["tenant"] != tenant || body["name"] != run["profile"] {
		return nil, conflict("Saved model storage belongs to another workspace")
	}
	if !validText(body["project"], 63) || !validText(obj(body["compute"])["shared_root"], 4096) {
		return nil, conflict(profileIntegrity)
	}
	return body, nil
}

var trainingFiles = map[string]string{
	"sft": "train.sft.jsonl", "sft_env": "train.grpo.jsonl", "dpo": "train.dpo.jsonl",
	"reward": "train.dpo.jsonl", "grpo": "train.rl.jsonl", "grpo_env": "train.grpo.jsonl",
}

// approvedSource is TrainingDrafts._source: the data version the run named,
// with the policies and counts it holds today.
func approvedSource(ctx context.Context, q database.Queries, ws workspace, store sourceStore, run object, verify bool) (object, error) {
	request := obj(run["request"])
	reference := obj(request["source"])
	kind, id, method := str(reference["kind"]), str(reference["id"]), str(obj(request["recipe"])["method"])
	filename, known := trainingFiles[method]
	if (kind != "datasets" && kind != "environments") || !known {
		return nil, conflict("Source permissions or the approved data version changed")
	}
	var manifest object
	var err error
	if verify {
		manifest, err = store.load(kind, id)
	} else {
		manifest, err = store.metadata(kind, id)
	}
	if err != nil {
		return nil, err
	}
	status := inspectSource(ctx, q, ws.tenant, store, manifest)
	if truthy(manifest["trace_source"]) {
		status = inspectTraceSource(ctx, q, ws.tenant, manifest)
	}
	if status["usable"] != true {
		return nil, conflict(str(status["reason"]))
	}
	var raw []any
	if kind == "environments" {
		raw = []any{manifest["policy"]}
	} else {
		sources, ok := manifest["sources"].([]any)
		if !ok {
			return nil, conflict("Source permissions or the approved data version changed")
		}
		for _, source := range sources {
			raw = append(raw, obj(source)["policy"])
		}
	}
	policies := make([]any, 0, len(raw))
	for _, item := range raw {
		policy, ok := item.(object)
		if !ok {
			return nil, conflict("Source permissions or the approved data version changed")
		}
		normal := object{}
		for _, key := range []string{"tenant", "project", "principals", "allowed_uses", "rights_ref", "approved_by"} {
			normal[key] = policy[key]
		}
		for _, key := range []string{"principals", "allowed_uses"} {
			list, _ := normal[key].([]any)
			names := make([]string, 0, len(list))
			for _, value := range list {
				names = append(names, str(value))
			}
			sort.Strings(names)
			sorted := make([]any, len(names))
			for i, name := range names {
				sorted[i] = name
			}
			normal[key] = sorted
		}
		policies = append(policies, normal)
	}
	projects := map[string]bool{}
	for _, item := range policies {
		policy := item.(object)
		uses := []string{}
		for _, use := range policy["allowed_uses"].([]any) {
			uses = append(uses, use.(string))
		}
		if policy["tenant"] != ws.tenant || !slices.Contains(uses, "training") || !slices.Contains(uses, "evaluation") {
			return nil, conflict("Use this workspace's data with explicit training and evaluation approval")
		}
		projects[str(policy["project"])] = true
	}
	if len(policies) == 0 {
		return nil, conflict("Use this workspace's data with explicit training and evaluation approval")
	}
	if len(projects) != 1 {
		return nil, conflict("Keep a learning draft within one approved project")
	}
	if method == "sft_env" || method == "grpo_env" {
		if kind != "environments" {
			return nil, conflict("Choose a workflow environment for this training method")
		}
	}
	files, _ := manifest["files"].(object)
	if _, present := files[filename]; !present {
		return nil, conflict("This data does not contain the training examples required by this method")
	}
	counts, _ := manifest["counts"].(object)
	for _, split := range []string{"train", "dev", "test"} {
		if n, ok := counts[split].(interface{ Int64() (int64, error) }); !ok || !positive(n) {
			return nil, conflict("Use reviewed data with separate training, development and test partitions")
		}
	}
	return object{
		"id": manifest["id"], "kind": kind, "name": obj(manifest["spec"])["name"],
		"evidence_kind": manifest["evidence_kind"], "policies": policies,
		"counts": manifest["counts"], "group_counts": manifest["group_counts"],
		"file": filename, "sha256": files[filename], "trace_source": manifest["trace_source"],
	}, nil
}

func positive(n interface{ Int64() (int64, error) }) bool {
	v, err := n.Int64()
	return err == nil && v > 0
}

// sameValue compares two parsed documents the way Python's == does for JSON.
func sameValue(a, b any) bool {
	left, errLeft := encode(a)
	right, errRight := encode(b)
	return errLeft == nil && errRight == nil && string(left) == string(right)
}

// artifactAccess is ManagedRuns.artifact_access: source consent is checked again
// even when the run's compute profile is no longer active.
func (a *api) artifactAccess(ctx context.Context, q database.Queries, ws workspace, run object, verify bool) (object, error) {
	profile, err := loadProfile(ctx, q, ws.tenant, run)
	if err != nil {
		return nil, err
	}
	source, err := approvedSource(ctx, q, ws, a.sources(ws), run, verify)
	if err != nil {
		return nil, err
	}
	if !sameValue(source, run["source"]) {
		return nil, conflict("Source permissions or the approved data version changed")
	}
	for _, policy := range source["policies"].([]any) {
		if policy.(object)["project"] != profile["project"] {
			return nil, conflict("Source permissions or the approved data version changed")
		}
	}
	return profile, nil
}

// plainPath is model_snapshot.plain_path: an absolute path with no link in any existing component.
func plainPath(path string) (string, error) {
	if strings.HasPrefix(path, "~") {
		path = expandUser(path)
	}
	abs, err := filepath.Abs(path)
	if err != nil {
		return "", err
	}
	for current := abs; ; current = filepath.Dir(current) {
		if isSymlink(current) {
			return "", valueError("Use real directories and files, not symbolic links")
		}
		if current == filepath.Dir(current) {
			return abs, nil
		}
	}
}

// regularDigest is model_snapshot.regular_digest.
func regularDigest(path string) (string, int64, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return "", 0, err
	}
	defer f.Close()
	before, err := f.Stat()
	if err != nil {
		return "", 0, err
	}
	if !before.Mode().IsRegular() {
		return "", 0, valueError("Model inputs must be regular files")
	}
	sum := sha256.New()
	if _, err := io.Copy(sum, f); err != nil {
		return "", 0, err
	}
	after, err := f.Stat()
	if err != nil {
		return "", 0, err
	}
	if before.Size() != after.Size() || !before.ModTime().Equal(after.ModTime()) {
		return "", 0, valueError("Model changed while it was being read; retry with a stable snapshot")
	}
	return hex.EncodeToString(sum.Sum(nil)), after.Size(), nil
}

func fileEntry(digest string, size int64) object {
	return object{"sha256": digest, "bytes": jsonInt(size)}
}

// snapshotFiles is model_snapshot.snapshot_files, sorted by directory.
func snapshotFiles(directory string) (map[string]string, error) {
	directory, err := plainPath(directory)
	if err != nil {
		return nil, err
	}
	if info, err := os.Stat(directory); err != nil || !info.IsDir() {
		return nil, valueError("Choose a complete local model directory")
	}
	found := map[string]string{}
	var walk func(string) error
	walk = func(folder string) error {
		entries, err := os.ReadDir(folder)
		if err != nil {
			return err
		}
		for _, entry := range entries {
			if !modelFileName.MatchString(entry.Name()) {
				return valueError("Model snapshot contains an unsupported filename")
			}
			if entry.Type()&fs.ModeSymlink != 0 {
				return valueError("Model snapshots cannot contain symbolic links")
			}
		}
		for _, entry := range entries {
			if entry.IsDir() {
				if err := walk(filepath.Join(folder, entry.Name())); err != nil {
					return err
				}
			}
		}
		for _, entry := range entries {
			if entry.IsDir() {
				continue
			}
			if len(found)+1 > maxModelFiles {
				return valueError("Model snapshot exceeds 4096 files")
			}
			path := filepath.Join(folder, entry.Name())
			relative, _ := filepath.Rel(directory, path)
			found[filepath.ToSlash(relative)] = path
		}
		return nil
	}
	return found, walk(directory)
}

// inspectModel is model_snapshot.inspect_model: the digest of every file in a Transformers snapshot.
func inspectModel(directory string) (object, error) {
	paths, err := snapshotFiles(directory)
	if err != nil {
		return nil, err
	}
	names := make([]string, 0, len(paths))
	for name := range paths {
		names = append(names, name)
	}
	sort.Strings(names)
	files, total := object{}, int64(0)
	for _, name := range names {
		digest, size, err := regularDigest(paths[name])
		if err != nil {
			return nil, err
		}
		if total += size; total > maxModelBytes {
			return nil, valueError("Model snapshot exceeds 4 TiB")
		}
		files[name] = fileEntry(digest, size)
	}
	has := map[string]bool{}
	topLevelWeights := false
	for _, name := range names {
		has[name] = true
		topLevelWeights = topLevelWeights || !strings.Contains(name, "/") && strings.HasSuffix(name, ".safetensors")
	}
	if !has["config.json"] || !has["tokenizer_config.json"] ||
		!(has["tokenizer.json"] || has["tokenizer.model"] || has["spiece.model"] || has["vocab.json"]) || !topLevelWeights {
		return nil, valueError("Use a complete model with config, tokenizer and safetensors weights")
	}
	body := object{"schema_version": jsonInt(1), "format": "transformers-safetensors", "files": files}
	encoded, err := encode(body)
	if err != nil {
		return nil, err
	}
	body["sha256"], body["file_count"], body["bytes"] = sha(encoded), jsonInt(int64(len(files))), jsonInt(total)
	return body, nil
}

// adapterSnapshot is training_artifact._adapter_snapshot.
func adapterSnapshot(directory string) (object, error) {
	directory, err := plainPath(directory)
	if err != nil {
		return nil, err
	}
	entries, err := os.ReadDir(directory)
	if err != nil {
		return nil, err
	}
	names := map[string]bool{}
	for _, entry := range entries {
		names[entry.Name()] = true
	}
	for name := range names {
		if !slices.Contains(adapterFiles, name) && name != "README.md" {
			return nil, valueError("Use one complete LoRA adapter with safetensors weights")
		}
	}
	for _, name := range adapterFiles {
		if !names[name] {
			return nil, valueError("Use one complete LoRA adapter with safetensors weights")
		}
	}
	sorted := make([]string, 0, len(names))
	for name := range names {
		sorted = append(sorted, name)
	}
	sort.Strings(sorted)
	files := object{}
	for _, name := range sorted {
		digest, size, err := regularDigest(filepath.Join(directory, name))
		if err != nil {
			return nil, err
		}
		files[name] = fileEntry(digest, size)
	}
	body := object{"format": "peft-safetensors", "files": files}
	encoded, err := encode(body)
	if err != nil {
		return nil, err
	}
	body["sha256"] = sha(encoded)
	return body, nil
}

// readReceipt is training_artifact._receipt: a bounded manifest whose own digest is the expected one.
func readReceipt(directory, expected string) (object, error) {
	if !hexDigest.MatchString(expected) {
		return nil, valueError("Use the exact recorded training artifact SHA-256")
	}
	directory, err := plainPath(directory)
	if err != nil {
		return nil, err
	}
	f, err := os.OpenFile(filepath.Join(directory, receiptName), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() {
		return nil, valueError("Training artifact manifest must be a regular file")
	}
	content, err := io.ReadAll(io.LimitReader(f, maxManifestBytes+1))
	if err != nil {
		return nil, err
	}
	if len(content) > maxManifestBytes {
		return nil, valueError("Training artifact manifest exceeds 1 MiB")
	}
	if !utf8.Valid(content) {
		return nil, valueError("Invalid training artifact manifest")
	}
	if message := pyJSONMessage(string(content)); message != "" {
		return nil, valueError("%s", message)
	}
	parsed, ok := strictJSON(string(content))
	manifest, isObject := parsed.(object)
	if !ok || !isObject || len(manifest) != 8 {
		return nil, valueError("Invalid training artifact manifest")
	}
	for _, key := range []string{"schema_version", "kind", "state", "binding", "training", "model", "adapter", "sha256"} {
		if _, present := manifest[key]; !present {
			return nil, valueError("Invalid training artifact manifest")
		}
	}
	body := object{}
	for key, value := range manifest {
		if key != "sha256" {
			body[key] = value
		}
	}
	encoded, err := encode(body)
	if err != nil {
		return nil, err
	}
	if manifest["sha256"] != expected || sha(encoded) != expected {
		return nil, valueError("Training artifact identity mismatch")
	}
	return manifest, nil
}

// trainingBinding is TrainingBinding.model_dump: order_balance is left out when unset.
func trainingBinding(run object) (object, error) {
	binding, ok := obj(obj(run["result"])["training_input"])["binding"].(object)
	if !ok {
		return nil, conflict("The saved checkpoint does not match the original training run")
	}
	out := object{}
	for key, value := range binding {
		if key != "order_balance" || value != nil {
			out[key] = value
		}
	}
	return out, nil
}

// verifyReceipt is training_artifact.verify_receipt, for a manifest whose bytes were already hashed.
func verifyReceipt(directory string, binding object, expected string) (object, error) {
	manifest, err := readReceipt(directory, expected)
	if err != nil {
		return nil, err
	}
	training, ok := manifest["training"].(object)
	if !ok {
		return nil, valueError("Invalid training artifact manifest")
	}
	steps, stepsOK := training["steps"].(interface{ Int64() (int64, error) })
	limit, limitOK := binding["max_steps"].(interface{ Int64() (int64, error) })
	used, usedErr := int64(0), error(nil)
	if stepsOK {
		used, usedErr = steps.Int64()
	}
	allowed, allowedErr := int64(0), error(nil)
	if limitOK {
		allowed, allowedErr = limit.Int64()
	}
	if !stepsOK || !limitOK || usedErr != nil || allowedErr != nil || used > allowed ||
		training["method"] != binding["method"] || training["dataset_sha256"] != binding["dataset_sha256"] ||
		training["base_model_sha256"] != binding["base_model_sha256"] ||
		!sameValue(training["order_balance"], binding["order_balance"]) {
		return nil, valueError("Training evidence does not match the authorized inputs and step limit")
	}
	kind := "causal-lm"
	if binding["method"] == "reward" {
		kind = "reward-model"
	}
	if !isInteger(manifest["schema_version"], 1) || !sameValue(manifest["binding"], binding) ||
		manifest["state"] != "requires_evaluation" || manifest["kind"] != kind {
		return nil, valueError("Training artifact does not match the authorized run")
	}
	return manifest, nil
}

// verifyArtifact is training_artifact.verify_adapter, and verify when merged is set.
func verifyArtifact(directory string, binding object, expected string, merged bool) (object, error) {
	manifest, err := verifyReceipt(directory, binding, expected)
	if err != nil {
		return nil, err
	}
	directory, err = plainPath(directory)
	if err != nil {
		return nil, err
	}
	adapter, err := adapterSnapshot(filepath.Join(directory, "adapter"))
	if err != nil {
		return nil, err
	}
	if !sameValue(adapter, manifest["adapter"]) {
		return nil, valueError("Exported adapter files changed")
	}
	if merged {
		model, err := inspectModel(filepath.Join(directory, "merged"))
		if err != nil {
			return nil, err
		}
		if !sameValue(model, manifest["model"]) {
			return nil, valueError("Exported model files changed")
		}
	}
	return manifest, nil
}

// runFolder is ManagedFiles.folder: the shared root of the saved profile plus the run's directory.
func runFolder(profile object, identifier string) (string, error) {
	root, err := plainPath(str(obj(profile["compute"])["shared_root"]))
	if err != nil {
		return "", err
	}
	if len(identifier) != 32 || strings.Trim(identifier, "0123456789abcdef") != "" {
		return "", valueError("Use the managed run identifier")
	}
	return plainPath(filepath.Join(root, "runs", identifier))
}

// export is ManagedRuns.export (adapterOnly false) and export_adapter (true): the
// verified manifest, and the folder holding the files it lists. Hashing the
// files takes no transaction, and a withdrawal while it runs is caught by the
// second source check.
func (a *api) export(ctx context.Context, ws workspace, identifier string, adapterOnly bool) (object, string, error) {
	var run, profile object
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		var err error
		if run, err = loadRun(ctx, q, ws.tenant, identifier); err != nil {
			return err
		}
		result := obj(run["result"])
		link := obj(run["serving_from"])
		if adapterOnly {
			if run["serving_from"] != nil || obj(run["source"])["evidence_kind"] != "synthetic" || obj(result["artifact"])["kind"] != "causal-lm" || obj(result["evaluation"])["gate_passed"] != true {
				return conflict("Choose an evaluated synthetic language model training run")
			}
		} else {
			if link["evaluation_only"] == "base" {
				return conflict("Base checks do not produce an export")
			}
			if _, present := result["artifact"]; !present {
				return conflict("This run has no verified exported model yet")
			}
		}
		if profile, err = a.artifactAccess(ctx, q, ws, run, true); err != nil {
			return err
		}
		if adapterOnly || run["serving_from"] == nil {
			return nil
		}
		// A serving session exports the saved weights of the run it was started from.
		parent, err := loadRun(ctx, q, ws.tenant, str(link["run_id"]))
		if err != nil {
			return err
		}
		saved, present := obj(parent["result"])["artifact"]
		if !present {
			return notFound
		}
		if parent["serving_from"] != nil || !sameValue(saved, result["artifact"]) {
			return conflict("Saved weights no longer match this session")
		}
		if profile, err = a.artifactAccess(ctx, q, ws, parent, true); err != nil {
			return err
		}
		run = parent
		return nil
	})
	if err != nil {
		return nil, "", err
	}
	folder, err := runFolder(profile, str(run["id"]))
	if err != nil {
		return nil, "", err
	}
	binding, err := trainingBinding(run)
	if err != nil {
		return nil, "", err
	}
	output := filepath.Join(folder, "output")
	manifest, err := verifyArtifact(output, binding, str(obj(obj(run["result"])["artifact"])["sha256"]), !adapterOnly)
	if err != nil {
		return nil, "", err
	}
	err = a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		current, err := loadRun(ctx, q, ws.tenant, str(run["id"]))
		if err != nil {
			return err
		}
		_, err = a.artifactAccess(ctx, q, ws, current, false)
		return err
	})
	if err != nil {
		return nil, "", err
	}
	if adapterOnly {
		output = filepath.Join(output, "adapter")
	}
	return manifest, output, nil
}

func (a *api) adapterManifest(w http.ResponseWriter, r *http.Request, ws workspace, identifier string) {
	manifest, _, err := a.export(r.Context(), ws, identifier, true)
	if err != nil {
		managedError(w, err)
		return
	}
	respond(w, 200, manifest)
}

func (a *api) artifactManifest(w http.ResponseWriter, r *http.Request, ws workspace, identifier string) {
	manifest, _, err := a.export(r.Context(), ws, identifier, false)
	if err != nil {
		managedError(w, err)
		return
	}
	respond(w, 200, manifest)
}

func (a *api) adapterDownload(w http.ResponseWriter, r *http.Request, ws workspace, p principal, identifier, filename string) {
	manifest, folder, err := a.export(r.Context(), ws, identifier, true)
	if err != nil {
		managedError(w, err)
		return
	}
	allowed, _ := obj(manifest["adapter"])["files"].(object)
	a.sendModelFile(w, r, ws, p, identifier, filename, folder, allowed)
}

func (a *api) weightsDownload(w http.ResponseWriter, r *http.Request, ws workspace, p principal, identifier, filename string) {
	manifest, folder, err := a.export(r.Context(), ws, identifier, false)
	if err != nil {
		managedError(w, err)
		return
	}
	allowed := object{}
	for prefix, key := range map[string]string{"merged": "model", "adapter": "adapter"} {
		files, _ := obj(manifest[key])["files"].(object)
		for name, info := range files {
			allowed[prefix+"/"+name] = info
		}
	}
	a.sendModelFile(w, r, ws, p, identifier, filename, folder, allowed)
}

// sendModelFile hashes the file once more, records the download in the same
// transaction that rechecks source approval, then streams it, rechecking
// approval after every chunk like Python's generator.
func (a *api) sendModelFile(w http.ResponseWriter, r *http.Request, ws workspace, p principal, identifier, filename, folder string, allowed object) {
	expected, ok := allowed[filename].(object)
	if !ok {
		reject(w, 404, "Model file not found")
		return
	}
	ctx := r.Context()
	path, err := plainPath(filepath.Join(folder, filename))
	if err != nil {
		managedError(w, err)
		return
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		managedError(w, err)
		return
	}
	defer f.Close()
	before, err := f.Stat()
	if err != nil {
		managedError(w, err)
		return
	}
	size, sizeOK := expected["bytes"].(interface{ Int64() (int64, error) })
	want, sizeErr := int64(0), error(nil)
	if sizeOK {
		want, sizeErr = size.Int64()
	}
	changed := valueError("Exported model file changed")
	if !before.Mode().IsRegular() || !sizeOK || sizeErr != nil || before.Size() != want {
		managedError(w, changed)
		return
	}
	sum := sha256.New()
	if _, err := io.Copy(sum, f); err != nil {
		managedError(w, err)
		return
	}
	after, err := f.Stat()
	if err != nil {
		managedError(w, err)
		return
	}
	digest := hex.EncodeToString(sum.Sum(nil))
	if digest != expected["sha256"] || !before.ModTime().Equal(after.ModTime()) {
		managedError(w, changed)
		return
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		managedError(w, err)
		return
	}
	err = a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		run, err := loadRun(ctx, q, ws.tenant, identifier)
		if err != nil {
			return err
		}
		if _, err := a.artifactAccess(ctx, q, ws, run, false); err != nil {
			return err
		}
		_, err = q.Exec(ctx, "INSERT INTO download_authorizations(tenant,kind,artifact_id,filename,actor,authorized_at) VALUES($1,$2,$3,$4,$5,$6)",
			ws.tenant, "models", identifier, filename, actorOf(p), timestamp(time.Now()))
		return err
	})
	if err != nil {
		managedError(w, err)
		return
	}
	header := w.Header()
	header.Set("Content-Type", "application/octet-stream")
	header.Set("Content-Disposition", fmt.Sprintf(`attachment; filename="%s"`, filepath.Base(filename)))
	header.Set("Content-Length", fmt.Sprint(after.Size()))
	header.Set("X-Faraday-SHA256", digest)
	w.WriteHeader(200)
	buffer := make([]byte, downloadChunk)
	for {
		n, readErr := io.ReadFull(f, buffer)
		if n > 0 {
			if err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
				run, err := loadRun(ctx, q, ws.tenant, identifier)
				if err != nil {
					return err
				}
				_, err = a.artifactAccess(ctx, q, ws, run, false)
				return err
			}); err != nil {
				// The headers are sent. Cutting the stream is the only way to refuse the rest.
				panic(http.ErrAbortHandler)
			}
			if _, err := w.Write(buffer[:n]); err != nil {
				return
			}
		}
		if readErr != nil {
			return
		}
	}
}

func jsonInt(n int64) json.Number { return json.Number(strconv.FormatInt(n, 10)) }
