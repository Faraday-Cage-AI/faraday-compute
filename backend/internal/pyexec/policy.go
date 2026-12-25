package pyexec

import (
	"errors"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"strings"
)

// homeDir is where the host's cloud-only marker lives; tests replace it.
var homeDir = func() (string, error) {
	if u, err := user.Current(); err == nil && u.HomeDir != "" {
		return u.HomeDir, nil
	}
	return os.UserHomeDir()
}

// cloudOnly reports the host's placement policy the way Python's
// compute_policy.cloud_only does: either the FARADAY_CLOUD_ONLY flag or a marker
// file under the account's home is enough, and a marker that cannot be read
// counts as set. A worker is started with a scrubbed environment and its own
// HOME, so the adapter has to carry this setting across.
func cloudOnly() bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv("FARADAY_CLOUD_ONLY"))) {
	case "", "0", "false":
	default:
		return true
	}
	home, err := homeDir()
	if err != nil || home == "" {
		return true
	}
	_, err = os.Lstat(filepath.Join(home, ".config", "faraday-compute", "cloud-only"))
	return err == nil || !errors.Is(err, fs.ErrNotExist)
}
