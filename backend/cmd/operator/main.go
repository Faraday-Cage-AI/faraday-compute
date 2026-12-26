package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

type config struct {
	addr                        string
	drainDelay, shutdownTimeout time.Duration
}

func loadConfig() (config, error) {
	port := 8080
	if raw, ok := os.LookupEnv("PORT"); ok {
		p, err := strconv.ParseUint(raw, 10, 16)
		if err != nil || p == 0 {
			return config{}, errors.New("PORT must be 1–65535")
		}
		port = int(p)
	}
	c := config{fmt.Sprintf(":%d", port), 5 * time.Second, 30 * time.Second}
	for key, dst := range map[string]*time.Duration{"FARADAY_DRAIN_DELAY": &c.drainDelay, "FARADAY_SHUTDOWN_TIMEOUT": &c.shutdownTimeout} {
		if raw, ok := os.LookupEnv(key); ok {
			d, err := time.ParseDuration(raw)
			if err != nil || d < 0 || (d == 0 && dst == &c.shutdownTimeout) {
				return config{}, fmt.Errorf("invalid %s", key)
			}
			*dst = d
		}
	}
	return c, nil
}

type operator struct {
	draining      atomic.Bool
	work          http.Handler
	protectProbes bool
}

func (o *operator) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	start := time.Now()
	var b [16]byte
	rand.Read(b[:])
	id := hex.EncodeToString(b[:])
	w.Header().Set("X-Faraday-Request-ID", id)
	w.Header().Set("X-Content-Type-Options", "nosniff")
	r.Header.Set("X-Faraday-Request-ID", id)
	defer func() {
		slog.Info("request", "request_id", id, "method", r.Method, "route", r.Pattern, "duration_ms", time.Since(start).Milliseconds())
	}()

	probe := r.Method == "GET" || r.Method == "HEAD"
	live := probe && r.URL.Path == "/livez"
	isProbe := probe && (live || r.URL.Path == "/healthz" || r.URL.Path == "/readyz")
	if isProbe {
		r.Pattern = r.URL.Path
	}
	if !live && o.draining.Load() {
		w.Header().Set("Retry-After", "5")
		w.Header().Set("X-Faraday-Request-Accepted", "false")
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusServiceUnavailable)
		fmt.Fprintln(w, `{"status":"draining"}`)
		return
	}
	if isProbe && (!o.protectProbes || r.URL.Path == "/readyz") {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintln(w, `{"status":"ok"}`)
		return
	}
	o.work.ServeHTTP(w, r)
}

func (o *operator) drain(s *http.Server, delay <-chan time.Time, timeout time.Duration) error {
	o.draining.Store(true)
	slog.Info("draining")
	// Keep serving probes while load balancers remove this replica.
	<-delay
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	if err := s.Shutdown(ctx); err != nil {
		s.Close()
		return err
	}
	return nil
}

func run() error {
	if len(os.Args) > 1 && os.Args[1] == "benchmark" {
		return benchmarkCLI(os.Args[2:])
	}
	c, err := loadConfig()
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	startup, cancel := context.WithTimeout(ctx, 30*time.Second)
	db, err := database.FromEnv(startup)
	defer cancel()
	if err != nil {
		return err
	}
	if db != nil {
		defer db.Close()
	}
	api, err := newAPI(db)
	if err != nil {
		return err
	}
	if db != nil {
		if err := api.bootstrap(startup); err != nil {
			return err
		}
	}
	cancel()
	api.startRetention(ctx)
	api.startManaged(ctx)
	o := &operator{work: api, protectProbes: api.token != ""}
	s := &http.Server{Addr: c.addr, Handler: o, ReadHeaderTimeout: 5 * time.Second, IdleTimeout: time.Minute}
	done := make(chan error, 1)
	go func() { done <- s.ListenAndServe() }()
	slog.Info("starting operator", "addr", c.addr)
	select {
	case err := <-done:
		return err
	case <-ctx.Done():
		return o.drain(s, time.After(c.drainDelay), c.shutdownTimeout)
	}
}

func main() {
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stdout, nil)))
	if err := run(); err != nil {
		slog.Error("operator stopped", "error", err)
		os.Exit(1)
	}
}
