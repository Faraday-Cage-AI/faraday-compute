// Package staging prepares a managed run's inputs on private storage before
// any paid compute exists, and publishes the finished checkpoint as one private,
// verified archive.
//
// It owns no money and allocates no compute. It is called by internal/runs at
// two points: Stager before the provider is asked for anything, and Archiver
// after the provider's resources are confirmed gone. Both are safe to repeat
// from any worker after any crash, because every object is named by what it
// holds (the run, the input digest, the file name) and a step is done only when
// its completion marker verifies.
//
// The object store is a seam, like the providers in internal/compute: S3 or a
// shared volume implement ObjectStore. DirStore is the volume implementation
// and the one the tests use.
package staging

import (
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
	"strings"
	"syscall"
)

// Errors a caller can act on. A store error that is none of these says nothing
// about the data (the network, the disk) and is retried.
var (
	// ErrDigest means bytes do not hash to the digest or size they were declared
	// with. Nothing was stored.
	ErrDigest = errors.New("bytes do not match their declared digest")
	// ErrNotFound means the object does not exist.
	ErrNotFound = errors.New("object not found")
	// ErrPosture means the store is not private, encrypted and owned as required.
	ErrPosture = errors.New("storage is not private, encrypted and owned by the expected account")
)

// ObjectInfo is what a store can prove about one object without reading it: its
// size and the SHA-256 it was verified against when it was written. An empty
// SHA256 means the object has no verified digest and must be written again.
type ObjectInfo struct {
	Key    string
	Bytes  int64
	SHA256 string
}

// Posture is the security state of the whole store.
type Posture struct {
	// Private means no public access of any kind.
	Private bool
	// Encrypted means objects are encrypted at rest.
	Encrypted bool
	// Owner is the account or volume owner that controls the store.
	Owner string
}

// ObjectStore is private storage for staged inputs and archives.
type ObjectStore interface {
	// Location names where the store keeps objects, in the form a provider
	// reads them from ("s3://bucket"). Empty means it does not say.
	Location() string
	Posture(ctx context.Context) (Posture, error)
	// Head returns nil, nil for an object that does not exist.
	Head(ctx context.Context, key string) (*ObjectInfo, error)
	// Put stores exactly size bytes that hash to sha256, or stores nothing and
	// returns ErrDigest. An existing object of the same key is replaced whole.
	Put(ctx context.Context, key string, body io.Reader, size int64, sha256 string) error
	Get(ctx context.Context, key string) (io.ReadCloser, error)
	Delete(ctx context.Context, key string) error
}

var keyPart = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)

func checkKey(key string) error {
	parts := strings.Split(key, "/")
	if len(parts) == 0 || len(parts) > 12 || len(key) > 512 {
		return fmt.Errorf("object key %q is not valid", key)
	}
	for _, p := range parts {
		if !keyPart.MatchString(p) || p == "." || p == ".." {
			return fmt.Errorf("object key %q is not valid", key)
		}
	}
	return nil
}

// DirStore keeps objects under a private directory, with a sidecar that holds
// the digest each object was verified against. It serves a shared volume and
// the tests. Writes go to a hidden pending directory and are renamed into place,
// so a reader never sees a partial object.
type DirStore struct {
	Root string
	// Owner names who controls the directory.
	Owner string
	// AtRestEncrypted is the operator's declaration that the volume is encrypted.
	// A directory cannot prove it, so the store reports exactly this.
	AtRestEncrypted bool
	// Bucket is the bucket this directory stands for. A provider reads staged
	// inputs from "s3://<Bucket>"; leave it empty for a store no provider reads.
	Bucket string
}

// Location is the bucket the directory stands for, as a provider names it.
func (d *DirStore) Location() string {
	if d.Bucket == "" {
		return ""
	}
	return "s3://" + d.Bucket
}

func (d *DirStore) path(key string) (string, error) {
	if err := checkKey(key); err != nil {
		return "", err
	}
	if strings.HasSuffix(key, ".faraday-meta") {
		return "", fmt.Errorf("object key %q is not valid", key)
	}
	return filepath.Join(d.Root, filepath.FromSlash(key)), nil
}

func (d *DirStore) Posture(ctx context.Context) (Posture, error) {
	info, err := os.Lstat(d.Root)
	if err != nil {
		return Posture{}, err
	}
	return Posture{
		Private:   info.IsDir() && info.Mode()&fs.ModeSymlink == 0 && info.Mode().Perm()&0o077 == 0,
		Encrypted: d.AtRestEncrypted,
		Owner:     d.Owner,
	}, nil
}

type sidecar struct {
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
}

func (d *DirStore) Head(ctx context.Context, key string) (*ObjectInfo, error) {
	p, err := d.path(key)
	if err != nil {
		return nil, err
	}
	info, err := os.Lstat(p)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() {
		return &ObjectInfo{Key: key, Bytes: info.Size()}, nil // not an object we wrote
	}
	out := &ObjectInfo{Key: key, Bytes: info.Size()}
	raw, err := os.ReadFile(p + ".faraday-meta")
	if err != nil {
		return out, nil // data without a verified digest
	}
	var m sidecar
	if json.Unmarshal(raw, &m) == nil && m.Bytes == info.Size() {
		out.SHA256 = m.SHA256
	}
	return out, nil
}

func (d *DirStore) Put(ctx context.Context, key string, body io.Reader, size int64, want string) error {
	p, err := d.path(key)
	if err != nil {
		return err
	}
	pending := filepath.Join(d.Root, ".pending")
	if err := os.MkdirAll(pending, 0o700); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(pending, "put-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	sum := sha256.New()
	n, err := io.Copy(io.MultiWriter(tmp, sum), io.LimitReader(&ctxReader{ctx, body}, size+1))
	if err != nil {
		tmp.Close()
		return err
	}
	if n != size || hex.EncodeToString(sum.Sum(nil)) != want {
		tmp.Close()
		return ErrDigest
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	// Remove the old digest first: while the data is being replaced, an object
	// with no digest is "not verified", never "verified as something else".
	_ = os.Remove(p + ".faraday-meta")
	if err := os.Rename(tmp.Name(), p); err != nil {
		return err
	}
	meta, err := json.Marshal(sidecar{SHA256: want, Bytes: size})
	if err != nil {
		return err
	}
	return writeFileAtomic(pending, p+".faraday-meta", meta)
}

func writeFileAtomic(pending, path string, data []byte) error {
	tmp, err := os.CreateTemp(pending, "meta-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}

func (d *DirStore) Get(ctx context.Context, key string) (io.ReadCloser, error) {
	p, err := d.path(key)
	if err != nil {
		return nil, err
	}
	f, err := os.OpenFile(p, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	if info, err := f.Stat(); err != nil || !info.Mode().IsRegular() {
		f.Close()
		return nil, fmt.Errorf("object %q is not a regular file", key)
	}
	return f, nil
}

func (d *DirStore) Delete(ctx context.Context, key string) error {
	p, err := d.path(key)
	if err != nil {
		return err
	}
	_ = os.Remove(p + ".faraday-meta")
	if err := os.Remove(p); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}

// ctxReader stops a copy when its context ends.
type ctxReader struct {
	ctx context.Context
	r   io.Reader
}

func (c *ctxReader) Read(p []byte) (int, error) {
	if err := c.ctx.Err(); err != nil {
		return 0, err
	}
	return c.r.Read(p)
}

// requirePosture refuses a store that is not private, encrypted and owned by
// the expected account. It is checked before every staging and archive step,
// not once at startup, so a store changed underneath is never written into.
func requirePosture(ctx context.Context, s ObjectStore, owner string) error {
	p, err := s.Posture(ctx)
	if err != nil {
		return err
	}
	if !p.Private || !p.Encrypted || (owner != "" && p.Owner != owner) {
		return ErrPosture
	}
	return nil
}
