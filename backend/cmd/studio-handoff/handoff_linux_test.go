package main

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// Exercise the actual Bash hooks and kernel flock semantics on the Linux host.
// The fixture substitutes the lock directory, systemd lookup and private origin.
func TestMaintenanceHooks(t *testing.T) {
	var calls atomic.Int64
	o, p := fixture(t, func(w http.ResponseWriter, r *http.Request) { calls.Add(1); io.WriteString(w, "new") })
	script, err := os.ReadFile("../../../deploy/aws/studio/handoff/handoff.sh")
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "test-hook")
	if strings.Count(string(script), lockDir) != 1 {
		t.Fatal("unexpected hook path")
	}
	if err = os.WriteFile(path, []byte(strings.Replace(string(script), lockDir, o.dir, 1)), 0600); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 15*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "bash", "-euc", `
		systemctl(){ [[ $1 == is-active && $2 == --quiet && $3 == faraday-studio-handoff.service ]]; }
		# The private loopback is covered by rehearse.sh on a systemd host.
		curl(){
			[[ ${!#} == http://127.0.0.1:718/v1/session ]] || exit 1
			printf '%s' "$mock_status"
			return "$mock_result"
		}
		source "$1"
		# A missing or shared lock cannot safely exclude new work.
		cd "$2"
		mv inflight saved
		if studio_drain; then exit 1; fi
		ln admission inflight
		if studio_drain; then exit 1; fi
		mv -f saved inflight
		studio_drain
		mock_status=401
		mock_result=28
		if studio_resume; then exit 1; fi
		mock_result=0
		mock_status=200
		if studio_resume; then exit 1; fi
		echo drained
		read -r line
		mock_status=401
		studio_resume
	`, "handoff", path, o.dir)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	defer stdin.Close()
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	cmd.Stderr = os.Stderr
	if err = cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		if cmd.ProcessState == nil {
			cancel()
			_ = cmd.Wait()
		}
	}()
	line, err := bufio.NewReader(stdout).ReadString('\n')
	if err != nil || line != "drained\n" {
		t.Fatalf("hook failed: %q %v", line, err)
	}
	r, err := p.Client().Post(p.URL+"/v1/managed-runs", "application/json", strings.NewReader("{}"))
	if err != nil {
		t.Fatal(err)
	}
	checkRejected(t, r)
	done := make(chan string, 1)
	go func() {
		res, err := p.Client().Get(p.URL + "/studio/_app/version.json")
		if err != nil {
			done <- err.Error()
			return
		}
		defer res.Body.Close()
		body, _ := io.ReadAll(res.Body)
		done <- string(body)
	}()
	waitFor(t, func() bool { return len(o.slots) == 1 })
	if calls.Load() != 0 {
		t.Fatal("forwarded during maintenance")
	}
	if _, err = fmt.Fprintln(stdin, "resume"); err != nil {
		t.Fatal(err)
	}
	if err = cmd.Wait(); err != nil {
		t.Fatal(err)
	}
	if got := <-done; got != "new" || calls.Load() != 1 {
		t.Fatalf("handoff failed: %q", got)
	}
}
