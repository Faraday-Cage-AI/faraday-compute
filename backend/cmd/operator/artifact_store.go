package main

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"syscall"
	"unicode/utf8"
)

// The content-addressed artifact store from source_data.SourceStore. Layout:
//
//	<data dir>/<tenant>/sources/<kind>/<sha256 of the manifest>/{manifest.json, files…}
//
// A workspace other than home keeps its tenant under <data dir>/workspaces/<id>.
// Files and manifests stay byte for byte what Python writes, so either
// operator can read what the other saved.

const (
	maxPackageBytes  = 128 << 20
	maxSnapshotBytes = 32 << 20
	maxManifestBytes = 1 << 20
)

var packageFiles = map[string]bool{
	"records.jsonl": true, "train.sft.jsonl": true, "train.dpo.jsonl": true,
	"train.rl.jsonl": true, "dev.eval.jsonl": true, "test.eval.jsonl": true,
	"lineage.jsonl": true, "train.grpo.jsonl": true, "train.tasks.jsonl": true,
	"dev.tasks.jsonl": true, "test.tasks.jsonl": true, "environment.py": true,
}

var artifactKinds = []string{"snapshots", "datasets", "environments"}

// valueError is Python's ValueError, which the operator reports as a 422.
func valueError(format string, args ...any) error {
	return apiError{422, fmt.Sprintf(format, args...)}
}

func sha(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// encode is source_data.encode: sorted keys, no spaces, UTF-8 not ASCII.
func encode(value any) ([]byte, error) {
	text, err := canonicalJSON(value)
	if err != nil {
		return nil, valueError("%s", errNonFinite.message)
	}
	return []byte(text), nil
}

type sourceStore struct {
	dir string
	// write saves one file. Tests replace it to fail part way through.
	write func(path string, data []byte) error
}

// newSourceStore resolves the directory once, as SourceStore.__init__ does, so
// the paths in responses are the real ones.
func newSourceStore(dir string) sourceStore {
	return sourceStore{dir: resolveLoosely(expandUser(dir)), write: writeNewFile}
}

func expandUser(path string) string {
	if path == "~" || strings.HasPrefix(path, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			return filepath.Join(home, path[1:])
		}
	}
	return path
}

// resolveLoosely is Path.resolve(): symbolic links are followed as far as the
// path exists, and the rest is kept.
func resolveLoosely(path string) string {
	abs, err := filepath.Abs(path)
	if err != nil {
		return filepath.Clean(path)
	}
	rest := ""
	for current := abs; ; current = filepath.Dir(current) {
		if real, err := filepath.EvalSymlinks(current); err == nil {
			return filepath.Join(real, rest)
		}
		if filepath.Dir(current) == current {
			return abs
		}
		rest = filepath.Join(filepath.Base(current), rest)
	}
}

func writeNewFile(path string, data []byte) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return err
	}
	return fillFile(f, data)
}

// openFile is the part of *os.File that fillFile uses, so tests can fail each step.
type openFile interface {
	Chmod(os.FileMode) error
	Write([]byte) (int, error)
	Sync() error
	Close() error
}

// fillFile makes the file private, writes and syncs it, and closes it. The
// first failure is the one reported, and the file is closed either way.
func fillFile(f openFile, data []byte) error {
	err := f.Chmod(0o600)
	if err == nil {
		_, err = f.Write(data)
	}
	if err == nil {
		err = f.Sync()
	}
	if closed := f.Close(); err == nil {
		err = closed
	}
	return err
}

// folder is _folder: only a known kind and a lowercase SHA-256 name a path.
func (s sourceStore) folder(kind, identifier string) (string, error) {
	if !slices.Contains(artifactKinds, kind) || !policyHash.MatchString(identifier) {
		return "", valueError("Use a valid artifact kind and SHA-256 identifier")
	}
	return filepath.Join(s.dir, kind, identifier), nil
}

func isSymlink(path string) bool {
	info, err := os.Lstat(path)
	return err == nil && info.Mode()&fs.ModeSymlink != 0
}

// readManifest reads at most 1 MiB without following links or blocking on a
// special file.
func readManifest(path string) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() > maxManifestBytes {
		return nil, valueError("Invalid artifact manifest")
	}
	content, err := io.ReadAll(io.LimitReader(f, maxManifestBytes+1))
	if err != nil {
		return nil, err
	}
	if len(content) > maxManifestBytes {
		return nil, valueError("Invalid artifact manifest")
	}
	return content, nil
}

// isOne is `value == 1` for a parsed JSON value, where Python also counts 1.0 and true.
func isOne(value any) bool {
	switch v := value.(type) {
	case bool:
		return v
	case interface{ String() string }:
		text := v.String()
		return text == "1" || text == "1.0"
	}
	return false
}

// metadata verifies the manifest's identity. Payload bytes still need load.
func (s sourceStore) metadata(kind, identifier string) (object, error) {
	folder, err := s.folder(kind, identifier)
	if err != nil {
		return nil, err
	}
	if isSymlink(folder) {
		return nil, valueError("Artifact directories cannot be symbolic links")
	}
	path := filepath.Join(folder, "manifest.json")
	if isSymlink(path) {
		return nil, valueError("Invalid artifact manifest")
	}
	content, err := readManifest(path)
	if err != nil {
		return nil, err
	}
	if !utf8.Valid(content) {
		return nil, valueError("Invalid artifact manifest")
	}
	if message := pyJSONMessage(string(content)); message != "" {
		return nil, valueError("%s", message)
	}
	parsed, ok := strictJSON(string(content))
	if !ok {
		return nil, valueError("Invalid artifact manifest")
	}
	manifest, ok := parsed.(object)
	if !ok {
		return nil, valueError("Invalid artifact manifest")
	}
	payload := object{}
	for key, value := range manifest {
		if key != "id" {
			payload[key] = value
		}
	}
	encoded, err := encode(payload)
	if err != nil {
		return nil, err
	}
	if manifest["id"] != identifier || sha(encoded) != identifier || !isOne(manifest["schema_version"]) || manifest["kind"] != kind {
		return nil, valueError("Artifact manifest integrity check failed")
	}
	files, _ := manifest["files"].(object)
	if len(files) == 0 {
		return nil, valueError("Invalid artifact file inventory")
	}
	for name := range files {
		if !packageFiles[name] {
			return nil, valueError("Invalid artifact file inventory")
		}
	}
	return manifest, nil
}

// manifestFiles returns the inventory in the order Python reads it.
func manifestFiles(manifest object) ([]string, object) {
	files, _ := manifest["files"].(object)
	names := make([]string, 0, len(files))
	for name := range files {
		names = append(names, name)
	}
	sort.Strings(names)
	return names, files
}

// load verifies the manifest and then every file's size budget and digest.
func (s sourceStore) load(kind, identifier string) (object, error) {
	manifest, err := s.metadata(kind, identifier)
	if err != nil {
		return nil, err
	}
	folder, _ := s.folder(kind, identifier)
	names, files := manifestFiles(manifest)
	var total int64
	for _, name := range names {
		path := filepath.Join(folder, name)
		if isSymlink(path) {
			return nil, valueError("Artifact files cannot be symbolic links")
		}
		info, err := os.Stat(path)
		if err != nil {
			return nil, err
		}
		if !info.Mode().IsRegular() {
			return nil, fmt.Errorf("artifact file %s is not a regular file", name)
		}
		total += info.Size()
		if total > maxPackageBytes {
			return nil, valueError("Artifact file integrity check failed")
		}
		sum, err := fileDigest(path)
		if err != nil {
			return nil, err
		}
		if files[name] != sum {
			return nil, valueError("Artifact file integrity check failed")
		}
	}
	return manifest, nil
}

// fileDigest hashes a regular file without following a link swapped in after
// the check. A file that grew past the package limit is not read to the end.
func fileDigest(path string) (string, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return "", err
	}
	defer f.Close()
	hash := sha256.New()
	n, err := io.Copy(hash, io.LimitReader(f, maxPackageBytes+1))
	if err != nil {
		return "", err
	}
	if n > maxPackageBytes {
		return "", valueError("Artifact file integrity check failed")
	}
	return hex.EncodeToString(hash.Sum(nil)), nil
}

// artifactManifest is SourceStore.manifest.
func artifactManifest(kind string, metadata object, files map[string][]byte) (object, error) {
	var total int
	for _, data := range files {
		total += len(data)
	}
	if total > maxPackageBytes {
		return nil, valueError("Artifact exceeds 128 MiB; use a smaller input")
	}
	inventory := object{}
	for name, data := range files {
		inventory[name] = sha(data)
	}
	payload := object{"schema_version": jsonNumber(1), "kind": kind, "files": inventory}
	for key, value := range metadata {
		if key != "files" {
			payload[key] = value
		}
	}
	encoded, err := encode(payload)
	if err != nil {
		return nil, err
	}
	manifest := object{"id": sha(encoded)}
	for key, value := range payload {
		manifest[key] = value
	}
	return manifest, nil
}

// save writes an artifact, or returns the identical one already stored. The
// files are written to a hidden directory and renamed into place, so a reader
// never sees half of an artifact, and a failed write leaves nothing behind.
func (s sourceStore) save(kind string, metadata object, files map[string][]byte) (object, error) {
	manifest, err := artifactManifest(kind, metadata, files)
	if err != nil {
		return nil, err
	}
	identifier := manifest["id"].(string)
	folder, err := s.folder(kind, identifier)
	if err != nil {
		return nil, err
	}
	if _, err := os.Stat(folder); err == nil {
		return s.load(kind, identifier)
	}
	parent := filepath.Dir(folder)
	if err := mkdirPrivate(s.dir); err != nil {
		return nil, err
	}
	if err := mkdirPrivate(parent); err != nil {
		return nil, err
	}
	pending, err := os.MkdirTemp(parent, ".pending-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(pending) // gone already after a successful rename
	encoded, err := encode(manifest)
	if err != nil {
		return nil, err
	}
	names := make([]string, 0, len(files)+1)
	for name := range files {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		if err := s.write(filepath.Join(pending, name), files[name]); err != nil {
			return nil, err
		}
	}
	if err := s.write(filepath.Join(pending, "manifest.json"), append(encoded, '\n')); err != nil {
		return nil, err
	}
	if err := os.Rename(pending, folder); err != nil {
		// A concurrent identical import may have won. Never replace its contents.
		if _, statErr := os.Stat(folder); statErr != nil {
			return nil, err
		}
	}
	syncDirectory(parent)
	return s.load(kind, identifier)
}

// mkdirPrivate creates a missing directory with mode 0700 and any missing
// parents with the default mode, as Path.mkdir(mode=0o700, parents=True) does.
func mkdirPrivate(path string) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o777); err != nil {
		return err
	}
	if err := os.Mkdir(path, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return err
	}
	return nil
}

func syncDirectory(path string) {
	if d, err := os.Open(path); err == nil {
		d.Sync()
		d.Close()
	}
}
