package staging

import (
	"archive/tar"
	"bufio"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"syscall"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
)

// ErrArchive means the checkpoint archive cannot be proven to hold exactly the
// verified checkpoint.
var ErrArchive = errors.New("checkpoint archive does not match the verified checkpoint")

// Archiver implements runs.Archiver. It publishes a verified checkpoint as one
// private archive and proves it by reading the archive back.
//
// The archive holds the training receipt and the adapter files, nothing else:
// training-artifact.json and adapter/<name>. Each adapter file is hashed again
// while it is written, so a file that changed after the run was verified is
// refused. The archive is deterministic: sorted names, no timestamps or owners.
//
// An archive that already exists is accepted only after it is read back and
// every member matches, so a repeat after a crash, from any worker, publishes
// the same checkpoint once.
type Archiver struct {
	Store ObjectStore
	Owner string
	// Root is the directory that holds each run's output (<Root>/<run>/output),
	// the same root FolderVerifier reads.
	Root string
	// TempDir holds the archive while it is built. Default os.TempDir.
	TempDir string
	// MaxBytes bounds both the unpacked and stored archive. Default 16 GiB.
	MaxBytes int64
}

const (
	receiptMember = "training-artifact.json"
	archiveName   = "adapter.tar.gz"
	receiptName   = "receipt.json"
)

// MaxStoredBytes is the per-run ceiling the operator reserves before training.
func (a *Archiver) MaxStoredBytes() int64 {
	if a.MaxBytes > 0 {
		return a.MaxBytes
	}
	return 16 << 30
}

// ArchiveKey is where the archive of a run's checkpoint is published.
func ArchiveKey(runID, artifactSHA string) string {
	return "runs/" + runID + "/checkpoint/" + artifactSHA + "/" + archiveName
}

func receiptKey(runID, artifactSHA string) string {
	return "runs/" + runID + "/checkpoint/" + artifactSHA + "/" + receiptName
}

// published is the receipt stored beside the archive. It is written last.
type published struct {
	SchemaVersion int          `json:"schema_version"`
	RunID         string       `json:"run_id"`
	ArtifactSHA   string       `json:"artifact_sha256"`
	AdapterSHA    string       `json:"adapter_sha256"`
	Kind          string       `json:"kind"`
	Archive       runs.Archive `json:"archive"`
}

func (a *Archiver) Archive(ctx context.Context, o runs.Order, art runs.Artifact) (runs.Archive, error) {
	return a.ArchiveWithGuard(ctx, o, art, nil)
}

// ArchiveWithGuard calls beforePut only when a new object is about to be
// written. An existing verified object can be recovered without a new upload.
func (a *Archiver) ArchiveWithGuard(ctx context.Context, o runs.Order, art runs.Artifact, beforePut func() error) (runs.Archive, error) {
	out, err := a.archive(ctx, o, art, beforePut)
	return out, classify(ctx, err)
}

func (a *Archiver) archive(ctx context.Context, o runs.Order, art runs.Artifact, beforePut func() error) (runs.Archive, error) {
	if len(art.Files) == 0 || art.SHA256 == "" {
		return runs.Archive{}, fmt.Errorf("%w: there is no verified checkpoint", ErrArchive)
	}
	if err := requirePosture(ctx, a.Store, a.Owner); err != nil {
		return runs.Archive{}, err
	}
	folder := filepath.Join(a.Root, o.ID, "output")
	receipt, receiptSHA, err := runs.ReadReceipt(folder)
	if err != nil {
		if errors.Is(err, runs.ErrTransient) {
			return runs.Archive{}, err
		}
		return runs.Archive{}, fmt.Errorf("%w: %v", ErrArchive, err)
	}
	if receiptSHA != art.SHA256 {
		return runs.Archive{}, fmt.Errorf("%w: the training receipt changed", ErrArchive)
	}

	// A published archive that reads back correctly is the answer.
	if got, ok, err := a.existing(ctx, o.ID, art, receipt); err != nil || ok {
		return got, err
	}

	file, err := os.CreateTemp(a.TempDir, "checkpoint-*.tar.gz")
	if err != nil {
		return runs.Archive{}, err
	}
	defer os.Remove(file.Name())
	defer file.Close()
	sum := sha256.New()
	members, err := a.build(io.MultiWriter(file, sum), filepath.Join(folder, "adapter"), receipt, art)
	if err != nil {
		return runs.Archive{}, err
	}
	size, err := file.Seek(0, io.SeekCurrent)
	if err != nil {
		return runs.Archive{}, err
	}
	if size <= 0 || size > a.MaxStoredBytes() {
		return runs.Archive{}, fmt.Errorf("%w: stored checkpoint exceeds the approved archive limit", ErrArchive)
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		return runs.Archive{}, err
	}
	out := runs.Archive{Key: ArchiveKey(o.ID, art.SHA256), SHA256: hex.EncodeToString(sum.Sum(nil)), Bytes: size, Members: members}
	if beforePut != nil {
		if err := beforePut(); err != nil {
			return runs.Archive{}, err
		}
	}
	if err := a.Store.Put(ctx, out.Key, file, out.Bytes, out.SHA256); err != nil {
		return runs.Archive{}, err
	}
	head, err := a.Store.Head(ctx, out.Key)
	if err != nil {
		return runs.Archive{}, err
	}
	if head == nil || head.SHA256 != out.SHA256 || head.Bytes != out.Bytes {
		_ = a.Store.Delete(context.WithoutCancel(ctx), out.Key)
		return runs.Archive{}, fmt.Errorf("%w: the archive did not verify after it was written", ErrArchive)
	}
	if err := a.readBack(ctx, out, art, receipt); err != nil {
		// Only an archive that was read and found wrong is removed. A read that
		// failed says nothing about the object; it is kept and tried again.
		if errors.Is(err, ErrArchive) {
			_ = a.Store.Delete(context.WithoutCancel(ctx), out.Key)
		}
		return runs.Archive{}, err
	}
	return out, a.record(ctx, o.ID, art, out)
}

// existing returns the archive a previous attempt published, if the receipt is
// there and the archive reads back as exactly this checkpoint.
func (a *Archiver) existing(ctx context.Context, runID string, art runs.Artifact, receipt []byte) (runs.Archive, bool, error) {
	r, err := a.Store.Get(ctx, receiptKey(runID, art.SHA256))
	if errors.Is(err, ErrNotFound) {
		return runs.Archive{}, false, nil
	}
	if err != nil {
		return runs.Archive{}, false, err
	}
	raw, err := io.ReadAll(io.LimitReader(r, maxManifestBytes+1))
	r.Close()
	if err != nil {
		return runs.Archive{}, false, err
	}
	var p published
	if len(raw) > maxManifestBytes || json.Unmarshal(raw, &p) != nil || p.SchemaVersion != 1 ||
		p.RunID != runID || p.ArtifactSHA != art.SHA256 || p.AdapterSHA != art.AdapterSHA256 ||
		p.Archive.Key != ArchiveKey(runID, art.SHA256) {
		return runs.Archive{}, false, nil // not ours or damaged: publish again
	}
	head, err := a.Store.Head(ctx, p.Archive.Key)
	if err != nil {
		return runs.Archive{}, false, err
	}
	if head == nil || head.SHA256 != p.Archive.SHA256 || head.Bytes != p.Archive.Bytes {
		return runs.Archive{}, false, nil
	}
	if head.Bytes <= 0 || head.Bytes > a.MaxStoredBytes() {
		return runs.Archive{}, false, fmt.Errorf("%w: existing checkpoint exceeds the approved archive limit", ErrArchive)
	}
	if err := a.readBack(ctx, p.Archive, art, receipt); err != nil {
		if errors.Is(err, ErrArchive) {
			return runs.Archive{}, false, nil // damaged: replace it
		}
		return runs.Archive{}, false, err
	}
	return p.Archive, true, nil
}

func (a *Archiver) record(ctx context.Context, runID string, art runs.Artifact, out runs.Archive) error {
	body, err := json.Marshal(published{SchemaVersion: 1, RunID: runID, ArtifactSHA: art.SHA256, AdapterSHA: art.AdapterSHA256, Kind: art.Kind, Archive: out})
	if err != nil {
		return err
	}
	return putBytes(ctx, a.Store, receiptKey(runID, art.SHA256), body)
}

// build writes the deterministic archive and returns how many files it holds.
func (a *Archiver) build(w io.Writer, adapterDir string, receipt []byte, art runs.Artifact) (int, error) {
	var total int64 = int64(len(receipt))
	names := make([]string, 0, len(art.Files))
	for n, f := range art.Files {
		if f.Bytes < 0 {
			return 0, fmt.Errorf("%w: a file has a negative size", ErrArchive)
		}
		total += f.Bytes
		names = append(names, n)
	}
	if total > a.MaxStoredBytes() {
		return 0, fmt.Errorf("%w: the checkpoint is larger than the archive limit", ErrArchive)
	}
	sort.Strings(names)
	// Fixed header and level: the same checkpoint makes the same bytes.
	gz, err := gzip.NewWriterLevel(w, gzip.BestCompression)
	if err != nil {
		return 0, err
	}
	gz.Header = gzip.Header{OS: 255}
	tw := tar.NewWriter(gz)
	header := func(name string, size int64) *tar.Header {
		return &tar.Header{Typeflag: tar.TypeReg, Name: name, Size: size, Mode: 0o644, ModTime: time.Unix(0, 0), Format: tar.FormatUSTAR}
	}
	if err := tw.WriteHeader(header(receiptMember, int64(len(receipt)))); err != nil {
		return 0, err
	}
	if _, err := tw.Write(receipt); err != nil {
		return 0, err
	}
	for _, name := range names {
		want := art.Files[name]
		path := filepath.Join(adapterDir, name)
		f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
		if err != nil {
			if errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ELOOP) {
				return 0, fmt.Errorf("%w: adapter file %s is missing or a link", ErrArchive, name)
			}
			return 0, err
		}
		info, err := f.Stat()
		if err != nil || !info.Mode().IsRegular() || info.Size() != want.Bytes {
			f.Close()
			if err != nil {
				return 0, err
			}
			return 0, fmt.Errorf("%w: adapter file %s changed", ErrArchive, name)
		}
		if err := tw.WriteHeader(header("adapter/"+name, want.Bytes)); err != nil {
			f.Close()
			return 0, err
		}
		h := sha256.New()
		n, err := io.Copy(io.MultiWriter(tw, h), f)
		f.Close()
		if err != nil {
			return 0, err
		}
		if n != want.Bytes || hex.EncodeToString(h.Sum(nil)) != want.SHA256 {
			return 0, fmt.Errorf("%w: adapter file %s changed after it was verified", ErrArchive, name)
		}
	}
	if err := tw.Close(); err != nil {
		return 0, err
	}
	if err := gz.Close(); err != nil {
		return 0, err
	}
	return len(names) + 1, nil
}

// readBack downloads the archive and proves it: its own digest, its members,
// and every member's digest against the verified checkpoint. A missing, extra,
// duplicate, linked or mislabeled member, or trailing data, is refused.
func (a *Archiver) readBack(ctx context.Context, arch runs.Archive, art runs.Artifact, receipt []byte) error {
	r, err := a.Store.Get(ctx, arch.Key)
	if errors.Is(err, ErrNotFound) {
		return fmt.Errorf("%w: the archive is missing", ErrArchive)
	}
	if err != nil {
		return err
	}
	defer r.Close()
	whole := sha256.New()
	counted := &countReader{r: io.TeeReader(&ctxReader{ctx, r}, whole)}
	// damaged is the verdict for content that does not parse or match. If the
	// store itself failed while reading, that failure is what happened, not a
	// bad archive: it is returned as it is so the step is retried.
	damaged := func(format string, args ...any) error {
		if counted.err != nil {
			return counted.err
		}
		return fmt.Errorf("%w: "+format, append([]any{ErrArchive}, args...)...)
	}
	// A buffered reader that gzip reads exactly: it takes no more than the one
	// stream, so anything left behind it is data after the archive.
	br := bufio.NewReader(counted)
	gz, err := gzip.NewReader(br)
	if err != nil {
		return damaged("the archive is not readable")
	}
	gz.Multistream(false)
	tr := tar.NewReader(gz)
	want := map[string]runs.File{}
	for n, f := range art.Files {
		want["adapter/"+n] = f
	}
	seen := map[string]bool{}
	var unpacked int64
	for {
		h, err := tr.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return damaged("the archive is damaged")
		}
		if h.Typeflag != tar.TypeReg || seen[h.Name] {
			return fmt.Errorf("%w: the archive holds a link, a special file or a duplicate", ErrArchive)
		}
		seen[h.Name] = true
		if unpacked += h.Size; unpacked > a.MaxStoredBytes() {
			return fmt.Errorf("%w: the archive unpacks past its limit", ErrArchive)
		}
		if h.Name == receiptMember {
			got, err := io.ReadAll(io.LimitReader(tr, int64(len(receipt))+1))
			if err != nil {
				return damaged("the archive is damaged")
			}
			if !bytes.Equal(got, receipt) {
				return fmt.Errorf("%w: the receipt in the archive differs", ErrArchive)
			}
			continue
		}
		f, ok := want[h.Name]
		if !ok || h.Size != f.Bytes {
			return fmt.Errorf("%w: the archive holds a file the checkpoint does not", ErrArchive)
		}
		h2 := sha256.New()
		n, err := io.Copy(h2, tr)
		if err != nil {
			return damaged("the archive is damaged")
		}
		if n != f.Bytes || hex.EncodeToString(h2.Sum(nil)) != f.SHA256 {
			return fmt.Errorf("%w: %s differs from the verified file", ErrArchive, h.Name)
		}
	}
	if len(seen) != len(want)+1 || !seen[receiptMember] {
		return fmt.Errorf("%w: the archive is missing files", ErrArchive)
	}
	// Whatever follows the last member must be padding, and the stream must end.
	tail, err := io.ReadAll(io.LimitReader(gz, 1<<20+1))
	if err != nil || len(tail) > 1<<20 || len(bytes.Trim(tail, "\x00")) != 0 {
		return damaged("the archive has data after its last file")
	}
	if _, err := br.Peek(1); !errors.Is(err, io.EOF) {
		if err != nil {
			return err
		}
		return fmt.Errorf("%w: the object holds data after the archive", ErrArchive)
	}
	if counted.n != arch.Bytes || hex.EncodeToString(whole.Sum(nil)) != arch.SHA256 {
		return fmt.Errorf("%w: the stored bytes are not the bytes that were published", ErrArchive)
	}
	return nil
}

type countReader struct {
	r   io.Reader
	n   int64
	err error // the first read failure other than the end of the object
}

func (c *countReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	c.n += int64(n)
	if err != nil && err != io.EOF && c.err == nil {
		c.err = err
	}
	return n, err
}
