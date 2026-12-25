package main

import (
	"io"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// The Python driver owns stdin and closes it to stop the loopback server.
func TestContractServer(t *testing.T) {
	ready := os.Getenv("CONTRACT_READY_FILE")
	if ready == "" {
		t.Skip("started by tests/operator_contract.py")
	}
	db, err := database.FromEnv(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if db == nil {
		t.Fatal("missing contract database")
	}
	defer db.Close()
	api, err := newAPI(db)
	if err != nil {
		t.Fatal(err)
	}
	if raw := os.Getenv("CONTRACT_TRACE_TIME"); raw != "" {
		fixed, err := time.Parse(time.RFC3339Nano, raw)
		if err != nil {
			t.Fatal(err)
		}
		api.traceClock = func() time.Time { return fixed }
	}
	if err := api.bootstrap(t.Context()); err != nil {
		t.Fatal(err)
	}
	if key := os.Getenv("CONTRACT_PUBLIC_KEY"); key != "" {
		if err := api.company.decodeKeys(strings.NewReader(`{"keys":[` + key + `]}`)); err != nil {
			t.Fatal(err)
		}
	}
	if os.Getenv("CONTRACT_RETENTION") == "1" {
		api.startRetention(t.Context())
	}
	op := &operator{work: api, protectProbes: api.token != ""}
	op.draining.Store(os.Getenv("CONTRACT_DRAINING") == "1")
	server := httptest.NewServer(op)
	defer server.Close()
	if err := os.WriteFile(ready+".tmp", []byte(server.URL), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(ready+".tmp", ready); err != nil {
		t.Fatal(err)
	}
	io.Copy(io.Discard, os.Stdin)
}
