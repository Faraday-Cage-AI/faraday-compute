package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"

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
	op := &operator{work: http.NewServeMux()}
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
