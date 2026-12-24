package main

import (
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestOperatorSecrets(t *testing.T) {
	for _, key := range []string{"ACCESS_TEAM", "ACCESS_EMAILS", "ACCESS_AUDIENCE", "STUDIO_ORIGIN", "API_TOKEN_FILE", "API_TOKEN", "DATABASE_SCHEMA"} {
		t.Setenv("FARADAY_"+key, "")
	}
	file := filepath.Join(t.TempDir(), "token")
	t.Setenv("FARADAY_API_TOKEN_FILE", file)
	for _, secret := range []string{"", "short", strings.Repeat("x", 4097), string([]byte{255})} {
		if err := os.WriteFile(file, []byte(secret), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := newAPI(nil); err == nil {
			t.Fatal("invalid token file accepted")
		}
	}
	token := strings.Repeat("x", 32)
	if err := os.WriteFile(file, []byte(token+"\n"), 0600); err != nil {
		t.Fatal(err)
	}
	a, err := newAPI(nil)
	if err != nil {
		t.Fatal(err)
	}
	r := httptest.NewRequest("GET", "/v1/session", nil)
	r.Header.Set("Authorization", "bearer "+token)
	if p, d := a.authenticate(r, workspace{}); d != nil || p.method != "operator_token" {
		t.Fatal("file token rejected")
	}
	r.Header.Add("Authorization", "Bearer "+token)
	if _, d := a.authenticate(r, workspace{}); d != required {
		t.Fatal("ambiguous authorization accepted")
	}
	t.Setenv("FARADAY_API_TOKEN", token)
	if _, err := newAPI(nil); err == nil {
		t.Fatal("ambiguous configuration accepted")
	}
	t.Setenv("FARADAY_API_TOKEN_FILE", "")
	for _, schema := range []string{"control", "public", "ws_invalid"} {
		t.Setenv("FARADAY_DATABASE_SCHEMA", schema)
		if _, err := newAPI(nil); err == nil {
			t.Fatalf("accepted invalid workspace schema %q", schema)
		}
	}
	t.Setenv("FARADAY_DATABASE_SCHEMA", " ws_0123456789abcdef ")
	if a, err := newAPI(nil); err != nil || a.rootSchema != "ws_0123456789abcdef" {
		t.Fatal("valid workspace schema rejected")
	}
	t.Setenv("FARADAY_ACCESS_TEAM", "example")
	if _, err := newAPI(nil); err == nil {
		t.Fatal("partial company configuration accepted")
	}
}

func TestInferenceRoutes(t *testing.T) {
	for _, tc := range []struct {
		method, path string
		allowed      bool
	}{
		{"POST", "/v1/chat/completions", true},
		{"GET", "/v1/chat/completions", false},
		{"GET", "/v1/models", true},
		{"GET", "/v1/inference/requests/00000000-0000-0000-0000-000000000000", true},
		{"GET", "/v1/inference/requests/other", false},
		{"GET", "/v1/inference/credentials/self/extra", false},
		{"POST", "/v1/inference/credentials", false},
	} {
		if inferenceAllowed(tc.method, tc.path) != tc.allowed {
			t.Errorf("%s %s", tc.method, tc.path)
		}
	}
}
