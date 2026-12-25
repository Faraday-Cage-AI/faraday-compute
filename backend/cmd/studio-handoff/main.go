// Command studio-handoff keeps the loopback origin available while the single
// Studio operator gives up its volume lock. It never runs a second operator.
package main

import (
	"context"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"
)

const (
	listenAddr   = "127.0.0.1:8080"
	operatorAddr = "127.0.0.1:718"
	lockDir      = "/usr/local/share/faraday-studio"
)

type origin struct {
	dir       string
	proxy     http.Handler
	wait      time.Duration
	writeIdle time.Duration
	poll      time.Duration
	slots     chan struct{}
}

// Keep the original Host, path, query, cookies and company assertion. The
// destination is constant, independent of the HTTP request and proxy variables.
func newOrigin(dir, upstream string) *origin {
	transport := &http.Transport{
		DialContext: (&net.Dialer{Timeout: 2 * time.Second}).DialContext,
		// Go can replay requests with an idempotency key on a reused
		// connection. Give each submission its own connection.
		DisableKeepAlives:     true,
		ResponseHeaderTimeout: 240 * time.Second,
	}
	p := &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			r.Out.URL.Scheme = "http"
			r.Out.URL.Host = upstream
			r.Out.Host = r.In.Host
		},
		Transport: transport,
		// No credential, URL, query string, request body or upstream error logs.
		ErrorLog: log.New(io.Discard, "", 0),
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			// Once handed to the transport we cannot promise a write failed.
			w.Header().Set("Cache-Control", "no-store")
			http.Error(w, "Studio connection interrupted.", http.StatusBadGateway)
		},
	}
	return &origin{dir: dir, proxy: p, wait: 25 * time.Second, writeIdle: 5 * time.Minute, poll: 100 * time.Millisecond, slots: make(chan struct{}, 128)}
}

// Each request needs its own open file description. Never replace a lock
// inode while the service is running. Closing the fd releases the lock.
func shared(dir, name string) (*os.File, error) {
	f, err := os.OpenFile(filepath.Join(dir, name), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_NB|syscall.LOCK_SH); err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}

// Maintenance locks admission first, then waits for every response (including
// streams) to finish. An arriving request cannot slip between the two locks.
func (o *origin) acquire() (*os.File, error) {
	entrance, err := shared(o.dir, "admission")
	if err != nil {
		return nil, err
	}
	defer entrance.Close()
	return shared(o.dir, "inflight")
}

func unavailable(w http.ResponseWriter) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Retry-After", "2")
	w.Header().Set("X-Faraday-Request-Accepted", "false")
	w.WriteHeader(http.StatusServiceUnavailable)
	io.WriteString(w, `{"detail":"Studio is restarting. This request was not submitted. Try again shortly."}`)
}

// Keep a bounded wait on a stalled client without imposing a maximum size
// or total duration on weight downloads or event streams.
type progressWriter struct {
	http.ResponseWriter
	idle time.Duration
}

func (w progressWriter) Unwrap() http.ResponseWriter { return w.ResponseWriter }

func (w progressWriter) refresh() {
	// The production HTTP/1 server supports deadlines. Test recorders may not.
	_ = http.NewResponseController(w.ResponseWriter).SetWriteDeadline(time.Now().Add(w.idle))
}

func (w progressWriter) WriteHeader(status int) {
	w.refresh()
	w.ResponseWriter.WriteHeader(status)
}

func (w progressWriter) Write(data []byte) (int, error) {
	w.refresh()
	return w.ResponseWriter.Write(data)
}

func (w progressWriter) FlushError() error {
	w.refresh()
	return http.NewResponseController(w.ResponseWriter).Flush()
}

func (o *origin) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.IsAbs() || r.Method == http.MethodConnect || r.Header.Get("Upgrade") != "" {
		http.Error(w, "Unsupported request.", http.StatusBadRequest)
		return
	}
	select {
	case o.slots <- struct{}{}:
		defer func() { <-o.slots }()
	default:
		unavailable(w)
		return
	}
	lease, err := o.acquire()
	if errors.Is(err, syscall.EWOULDBLOCK) && (r.Method == http.MethodGet || r.Method == http.MethodHead) && r.Body == http.NoBody {
		// Park only bodyless reads. Do not hold uploads, queue writes, or
		// dispatch a job after the submitting client has given up.
		timer := time.NewTimer(o.wait)
		defer timer.Stop()
		ticker := time.NewTicker(o.poll)
		defer ticker.Stop()
		for errors.Is(err, syscall.EWOULDBLOCK) {
			select {
			case <-r.Context().Done():
				return
			case <-timer.C:
				unavailable(w)
				return
			case <-ticker.C:
				lease, err = o.acquire()
			}
		}
	}
	if err != nil {
		unavailable(w)
		return
	}
	defer lease.Close()
	if r.Context().Err() != nil {
		return
	}
	// A streaming operator can reply while the transport is still copying
	// the upload. The HTTP/1 server must not drain that same request body
	// to prepare its first response, or the transport can lose the upload.
	if r.ProtoMajor == 1 && r.Body != nil && r.Body != http.NoBody {
		if err := http.NewResponseController(w).EnableFullDuplex(); err != nil {
			unavailable(w)
			return
		}
	}
	o.proxy.ServeHTTP(progressWriter{ResponseWriter: w, idle: o.writeIdle}, r)
}

func main() {
	o := newOrigin(lockDir, operatorAddr)
	for _, name := range []string{"admission", "inflight"} {
		st, err := os.Lstat(filepath.Join(lockDir, name))
		if err != nil || !st.Mode().IsRegular() {
			log.Fatal("Studio handoff locks unavailable")
		}
	}
	s := &http.Server{Addr: listenAddr, Handler: o, ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout: 65 * time.Second, ReadTimeout: 90 * time.Second, WriteTimeout: o.writeIdle,
		MaxHeaderBytes: 64 << 10, ErrorLog: log.New(io.Discard, "", 0)}
	stop, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer cancel()
	done := make(chan struct{})
	go func() {
		defer close(done)
		<-stop.Done()
		ctx, release := context.WithTimeout(context.Background(), 230*time.Second)
		defer release()
		if s.Shutdown(ctx) != nil {
			s.Close()
		}
	}()
	if err := s.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
		log.Fatal("Cannot serve Studio loopback")
	}
	<-done
}
