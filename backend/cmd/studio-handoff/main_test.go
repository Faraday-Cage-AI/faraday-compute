package main

import (
	"bufio"
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

func fixture(t *testing.T, handler http.HandlerFunc) (*origin, *httptest.Server) {
	t.Helper()
	dir := t.TempDir()
	for _, name := range []string{"admission", "inflight"} {
		if err := os.WriteFile(filepath.Join(dir, name), nil, 0600); err != nil {
			t.Fatal(err)
		}
	}
	up := httptest.NewServer(handler)
	t.Cleanup(up.Close)
	o := newOrigin(dir, up.Listener.Addr().String())
	o.wait = time.Second
	o.poll = 5 * time.Millisecond
	public := httptest.NewServer(o)
	public.Client().Timeout = 8 * time.Second
	t.Cleanup(public.Close)
	return o, public
}

func exclusive(t *testing.T, o *origin, name string) *os.File {
	t.Helper()
	f, err := os.Open(filepath.Join(o.dir, name))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { f.Close() })
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		t.Fatal(err)
	}
	return f
}

func requireBusy(t *testing.T, o *origin, stage string) {
	t.Helper()
	f, err := os.Open(filepath.Join(o.dir, "inflight"))
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); !errors.Is(err, syscall.EWOULDBLOCK) {
		t.Fatalf("%s: active stream did not block restart (in flight %d): %v", stage, len(o.slots), err)
	}
}

func waitFor(t *testing.T, ok func() bool) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for !ok() {
		if time.Now().After(deadline) {
			t.Fatal("timed out waiting for handoff")
		}
		time.Sleep(time.Millisecond)
	}
}

func checkRejected(t *testing.T, r *http.Response) {
	t.Helper()
	defer r.Body.Close()
	if r.StatusCode != 503 || r.Header.Get("Retry-After") == "" || r.Header.Get("X-Faraday-Request-Accepted") != "false" || r.Header.Get("Cache-Control") != "no-store" {
		t.Fatalf("missing explicit non-acceptance: %d %v", r.StatusCode, r.Header)
	}
}

func TestReadSpansRestartAndKeepsWorkspace(t *testing.T) {
	var calls atomic.Int64
	o, p := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Host != "studio.example" || r.URL.RequestURI() != "/w/ws-0123456789abcdef/v1/data/workspace?name=a%2Bb" || r.Header.Get("Cf-Access-Jwt-Assertion") != "test-assertion" || r.Header.Get("Cookie") != "session=example" || r.Header.Get("Authorization") != "Bearer example" {
			t.Error("request identity, host or workspace changed")
		}
		w.Header().Set("X-Faraday-Authentication", "company")
		w.WriteHeader(403)
	})
	gate := exclusive(t, o, "admission")
	stop := exclusive(t, o, "inflight")
	req, err := http.NewRequest("GET", p.URL+"/w/ws-0123456789abcdef/v1/data/workspace?name=a%2Bb", nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Host = "studio.example"
	req.Header.Set("Cf-Access-Jwt-Assertion", "test-assertion")
	req.Header.Set("Cookie", "session=example")
	req.Header.Set("Authorization", "Bearer example")
	done := make(chan *http.Response, 1)
	go func() {
		r, err := p.Client().Do(req)
		if err != nil {
			t.Error(err)
		}
		done <- r
	}()
	waitFor(t, func() bool { return len(o.slots) == 1 })
	gate.Close() // Even if the launcher exits mid-release, both locks must be free.
	if lease, err := o.acquire(); !errors.Is(err, syscall.EWOULDBLOCK) || lease != nil {
		t.Fatal("crossed the exclusive lock")
	}
	if calls.Load() != 0 {
		t.Fatal("request forwarded before readiness")
	}
	stop.Close()
	r := <-done
	if r == nil {
		t.Fatal("missing response")
	}
	defer r.Body.Close()
	if r.StatusCode != 403 || r.Header.Get("X-Faraday-Authentication") != "company" || calls.Load() != 1 {
		t.Error("operator denial changed or repeated")
	}
}

func TestDrainWaitsForStreamAndRejectsNewWrites(t *testing.T) {
	// Cover the usual inference path as well as an upstream that starts its
	// response immediately. Both must hold the lease through the final chunk.
	t.Run("after request body", func(t *testing.T) { checkStreamDrain(t, true) })
	t.Run("early reply", func(t *testing.T) { checkStreamDrain(t, false) })
}

func checkStreamDrain(t *testing.T, consume bool) {
	t.Helper()
	var calls atomic.Int64
	finish := make(chan struct{})
	resume := sync.OnceFunc(func() { close(finish) })
	defer resume()
	o, p := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Method != "POST" || r.Header.Get("Idempotency-Key") != "once" || r.Header.Get("X-Faraday-CSRF") != "1" {
			t.Error("submission headers lost")
		}
		if consume {
			if body, err := io.ReadAll(r.Body); err != nil || string(body) != "{}" {
				t.Error("submission body lost")
				return
			}
		}
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "first")
		w.(http.Flusher).Flush()
		select {
		case <-finish:
		case <-r.Context().Done():
			t.Error("upstream context canceled before the final chunk")
			return
		case <-time.After(6 * time.Second):
			t.Error("stream never resumed")
			return
		}
		io.WriteString(w, "last")
	})
	req, err := http.NewRequest("POST", p.URL+"/v1/chat/completions", strings.NewReader("{}"))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Idempotency-Key", "once")
	req.Header.Set("X-Faraday-CSRF", "1")
	res, err := p.Client().Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		resume()
		if t.Failed() {
			body, err := io.ReadAll(res.Body)
			t.Logf("remaining stream bytes %d, read error %v", len(body), err)
		}
		res.Body.Close()
	}()
	first := make([]byte, 5)
	if _, err = io.ReadFull(res.Body, first); err != nil || string(first) != "first" {
		t.Fatal("stream was buffered")
	}
	gate := exclusive(t, o, "admission")
	requireBusy(t, o, "first chunk")
	for _, method := range []string{"POST", "PUT", "PATCH", "DELETE", "GET"} {
		next, err := http.NewRequest(method, p.URL+"/v1/jobs", strings.NewReader("sensitive"))
		if err != nil {
			t.Fatal(err)
		}
		resp, err := p.Client().Do(next)
		if err != nil {
			t.Fatal(err)
		}
		checkRejected(t, resp)
	}
	requireBusy(t, o, "writes rejected")
	resume()
	body, err := io.ReadAll(res.Body)
	if err != nil || string(body) != "last" {
		t.Fatal("stream interrupted")
	}
	waitFor(t, func() bool { return len(o.slots) == 0 })
	lock := exclusive(t, o, "inflight")
	lock.Close()
	gate.Close()
	if calls.Load() != 1 {
		t.Fatal("a rejected write reached the operator")
	}
}

func TestUnknownSubmissionIsNeverReplayed(t *testing.T) {
	var calls atomic.Int64
	_, p := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "GET" {
			w.WriteHeader(200)
			return
		}
		calls.Add(1)
		if data, err := io.ReadAll(r.Body); err != nil || string(data) != "upload" {
			t.Error("lost upload")
		}
		c, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Error(err)
			return
		}
		c.Close() // Lost acknowledgement after the upstream consumed a write.
	})
	warm, err := p.Client().Get(p.URL + "/healthz")
	if err != nil {
		t.Fatal(err)
	}
	warm.Body.Close()
	req, err := http.NewRequest("POST", p.URL+"/v1/jobs", strings.NewReader("upload"))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Idempotency-Key", "one-job")
	r, err := p.Client().Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer r.Body.Close()
	if calls.Load() != 1 || r.StatusCode != 502 || r.Header.Get("X-Faraday-Request-Accepted") != "" {
		t.Fatal("uncertain submission was replayed or marked safe to repeat")
	}
}

func TestQueueBoundDeadlineAndCancellation(t *testing.T) {
	o, p := fixture(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected operator call") })
	o.slots = make(chan struct{}, 1)
	gate := exclusive(t, o, "admission")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() {
		req, _ := http.NewRequestWithContext(ctx, "GET", p.URL+"/v1/workspaces", nil)
		r, err := p.Client().Do(req)
		if r != nil {
			r.Body.Close()
		}
		done <- err
	}()
	waitFor(t, func() bool { return len(o.slots) == 1 })
	full, err := p.Client().Get(p.URL + "/healthz")
	if err != nil {
		t.Fatal(err)
	}
	checkRejected(t, full)
	cancel()
	if !errors.Is(<-done, context.Canceled) {
		t.Error("request was not canceled")
	}
	waitFor(t, func() bool { return len(o.slots) == 0 })
	r, err := p.Client().Head(p.URL + "/v1/session")
	if err != nil {
		t.Fatal(err)
	}
	checkRejected(t, r)
	gate.Close()
}

func TestLocksFailClosedAndNoForwardProxy(t *testing.T) {
	o, p := fixture(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected operator call") })
	if err := os.Remove(filepath.Join(o.dir, "inflight")); err != nil {
		t.Fatal(err)
	}
	r, err := p.Client().Get(p.URL + "/healthz")
	if err != nil {
		t.Fatal(err)
	}
	checkRejected(t, r)
	f, err := net.Dial("tcp", p.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	f.SetDeadline(time.Now().Add(time.Second))
	io.WriteString(f, "GET http://example.invalid/ HTTP/1.1\r\nHost: example.invalid\r\nConnection: close\r\n\r\n")
	raw, err := io.ReadAll(f)
	if err != nil || !strings.HasPrefix(string(raw), "HTTP/1.1 400") {
		t.Fatal("unexpected request target accepted")
	}
}

// Shorten the server's initial deadline to prove an active download can
// outlive it. Check every byte, not just the successful response headers.
func TestDownloadCanOutliveWriteDeadline(t *testing.T) {
	const chunk = 32 << 10
	const count = 10
	data := strings.Repeat("a", chunk)
	o, _ := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Length", strconv.Itoa(chunk*count))
		for i := 0; i < count; i++ {
			if _, err := io.WriteString(w, data); err != nil {
				return
			}
			if i+1 < count {
				time.Sleep(100 * time.Millisecond)
			}
		}
	})
	s := httptest.NewUnstartedServer(o)
	o.writeIdle = 400 * time.Millisecond
	s.Config.WriteTimeout = o.writeIdle
	s.Start()
	s.Client().Timeout = 8 * time.Second
	defer s.Close()
	resp, err := s.Client().Get(s.URL + "/v1/managed-runs/example/files/adapter.safetensors")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	got, err := io.ReadAll(resp.Body)
	if err != nil || string(got) != strings.Repeat(data, count) {
		t.Fatalf("download cut off at %d bytes: %v", len(got), err)
	}
}

// Control the order on the wire. The server sends the first event before
// the upload finishes, then reads the body and returns the final event.
func TestProgressBeforeUploadCompletes(t *testing.T) {
	var calls atomic.Int64
	o, p := fixture(t, func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		controller := http.NewResponseController(w)
		if err := controller.EnableFullDuplex(); err != nil {
			t.Error(err)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "first")
		if err := controller.Flush(); err != nil {
			t.Error(err)
			return
		}
		body, err := io.ReadAll(r.Body)
		if err != nil || string(body) != "{}" {
			t.Error("upload lost after the first response chunk")
			return
		}
		io.WriteString(w, "last")
	})
	conn, err := net.DialTimeout("tcp", p.Listener.Addr().String(), time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(3 * time.Second))
	if _, err = io.WriteString(conn, "POST /upload HTTP/1.1\r\nHost: studio.example\r\nContent-Length: 2\r\n\r\n"); err != nil {
		t.Fatal(err)
	}
	response, err := http.ReadResponse(bufio.NewReader(conn), &http.Request{Method: http.MethodPost})
	if err != nil {
		t.Fatal("progress stalled during upload:", err)
	}
	defer response.Body.Close()
	first := make([]byte, 5)
	if _, err := io.ReadFull(response.Body, first); err != nil || string(first) != "first" {
		t.Fatal("first chunk lost", err)
	}
	gate := exclusive(t, o, "admission")
	defer gate.Close()
	requireBusy(t, o, "upload pending")
	if _, err := io.WriteString(conn, "{}"); err != nil {
		t.Fatal(err)
	}
	body, err := io.ReadAll(response.Body)
	if err != nil || string(body) != "last" || calls.Load() != 1 {
		t.Fatalf("incomplete upload or response, calls %d, err %v", calls.Load(), err)
	}
}
