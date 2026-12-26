package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/evaluation"
)

func TestBenchmarkProviderRejectsWrongModel(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var request evaluation.Request
		if err := json.NewDecoder(r.Body).Decode(&request); err != nil {
			t.Error(err)
		}
		if request.Model != "pinned" {
			t.Error("missing model")
		}
		_ = json.NewEncoder(w).Encode(map[string]string{"model": "alias"})
	}))
	defer server.Close()
	if _, err := benchmarkProvider(server.URL)(t.Context(), []evaluation.Request{{Model: "pinned"}}); err == nil {
		t.Fatal("accepted response for a different checkpoint")
	}
}
