package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestConfig(t *testing.T) {
	t.Setenv("PORT", "8081")
	t.Setenv("FARADAY_DRAIN_DELAY", "0s")
	t.Setenv("FARADAY_SHUTDOWN_TIMEOUT", "1s")
	if c, err := loadConfig(); err != nil || c.addr != ":8081" || c.drainDelay != 0 || c.shutdownTimeout != time.Second {
		t.Fatalf("%+v %v", c, err)
	}
	for key, values := range map[string][]string{"PORT": {"", "0", "65536", "abc"}, "FARADAY_DRAIN_DELAY": {"-1s", "bad"}, "FARADAY_SHUTDOWN_TIMEOUT": {"0", "-1s"}} {
		for _, v := range values {
			t.Run(key+"="+v, func(t *testing.T) {
				t.Setenv(key, v)
				if _, err := loadConfig(); err == nil {
					t.Fatal("accepted invalid config")
				}
			})
		}
	}
}

func TestDrain(t *testing.T) {
	started, release := make(chan struct{}), make(chan struct{})
	o := &operator{work: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/active" {
			t.Error("new work reached handler")
			return
		}
		close(started)
		<-release
		io.WriteString(w, r.Header.Get("X-Faraday-Request-ID"))
	})}
	s := httptest.NewServer(o)
	defer s.Close()
	unblock := func() {
		select {
		case <-release:
		default:
			close(release)
		}
	}
	defer unblock()
	client := s.Client()
	client.Timeout = 5 * time.Second
	check := func(path string, want int) string {
		t.Helper()
		resp, err := client.Get(s.URL + path)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		if _, err := io.Copy(io.Discard, resp.Body); err != nil {
			t.Fatal(err)
		}
		id := resp.Header.Get("X-Faraday-Request-ID")
		if resp.StatusCode != want || id == "" {
			t.Fatalf("%s: %d id=%q", path, resp.StatusCode, id)
		}
		if want == 503 && resp.Header.Get("X-Faraday-Request-Accepted") != "false" {
			t.Fatal("missing rejection header")
		}
		return id
	}
	if check("/readyz", 200) == check("/healthz", 200) {
		t.Fatal("reused request ID")
	}
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		resp, err := client.Get(s.URL + "/active")
		if err != nil {
			t.Error(err)
			return
		}
		defer resp.Body.Close()
		body, err := io.ReadAll(resp.Body)
		if err != nil || resp.StatusCode != 200 || len(body) != 32 || string(body) != resp.Header.Get("X-Faraday-Request-ID") {
			t.Errorf("active request failed: %q %v", body, err)
		}
	}()
	select {
	case <-started:
	case <-time.After(3 * time.Second):
		t.Fatal("request never started")
	}
	shutdown := make(chan error, 1)
	closing := make(chan struct{})
	s.Config.RegisterOnShutdown(func() { close(closing) })
	delay := make(chan time.Time)
	go func() { shutdown <- o.drain(s.Config, delay, 3*time.Second) }()
	deadline := time.Now().Add(time.Second)
	for !o.draining.Load() {
		if time.Now().After(deadline) {
			t.Fatal("drain never started")
		}
		time.Sleep(time.Millisecond)
	}
	check("/readyz", 503)
	check("/healthz", 503)
	check("/livez", 200)
	check("/new", 503)
	close(delay)
	select {
	case <-closing:
	case <-time.After(time.Second):
		t.Fatal("shutdown never started")
	}
	unblock()
	<-finished
	if err := <-shutdown; err != nil {
		t.Fatal(err)
	}
}
