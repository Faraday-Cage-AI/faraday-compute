package main

import (
	"net/http/httptest"
	"strings"
	"testing"
)

func TestBeforeCursorMatchesFastAPI(t *testing.T) {
	for query, want := range map[string]int64{
		"":                           maxCursor,
		"before=7":                   7,
		"before=7.0":                 7,
		"before=%207%20":             7,
		"before=9223372036854775807": maxCursor,
		"before=x&before=9":          9,
		"other=1":                    maxCursor,
	} {
		w := httptest.NewRecorder()
		if got, ok := beforeCursor(w, query); !ok || got != want {
			t.Errorf("%q: %d %v %s", query, got, ok, w.Body)
		}
	}
	for query, kind := range map[string]string{
		"before=0":                     "greater_than_equal",
		"before=-3":                    "greater_than_equal",
		"before=-99999999999999999999": "greater_than_equal",
		"before=abc":                   "int_parsing",
		"before=":                      "int_parsing",
		"before=1.5":                   "int_parsing",
		"before=9223372036854775808":   "less_than_equal",
		"before=9&before=x":            "int_parsing",
	} {
		w := httptest.NewRecorder()
		if _, ok := beforeCursor(w, query); ok || w.Code != 422 || !strings.Contains(w.Body.String(), kind) || !strings.Contains(w.Body.String(), `"loc":["field"]`) {
			t.Errorf("%q: %d %s", query, w.Code, w.Body)
		}
	}
}

func TestShareRoutesAreHomeOnly(t *testing.T) {
	a := &api{}
	home := workspace{"home", "home", "demo"}
	id := strings.Repeat("a", 32)
	for _, c := range []struct {
		method, path string
		ws           workspace
		taken        bool
		status       int
	}{
		{"GET", "/v1/managed-runs/" + id + "/shares", home, true, 503},
		{"GET", "/v1/checkpoint-grants/" + id + "/history", home, true, 503},
		{"GET", "/v1/managed-runs/nope/shares", home, true, 422},
		{"GET", "/v1/checkpoint-grants/nope/history?before=1", home, true, 422},
		{"GET", "/v1/managed-runs/" + id + "/shares?before=0", home, true, 422},
		{"POST", "/v1/managed-runs/" + id + "/shares", home, true, 503},
		{"POST", "/v1/managed-runs/nope/shares", home, true, 422},
		{"DELETE", "/v1/checkpoint-grants/" + id, home, true, 503},
		{"DELETE", "/v1/checkpoint-grants/nope", home, true, 422},
		{"POST", "/v1/managed-runs/" + id + "/shares", workspace{"ws-" + strings.Repeat("1", 16), "ws_x", "x"}, false, 0},
		{"DELETE", "/v1/checkpoint-grants/" + id, workspace{"ws-" + strings.Repeat("1", 16), "ws_x", "x"}, false, 0},
		{"GET", "/v1/managed-runs/" + id + "/shares", workspace{"ws-" + strings.Repeat("1", 16), "ws_x", "x"}, false, 0},
		{"GET", "/v1/checkpoint-grants/" + id + "/other", home, false, 0},
	} {
		w := httptest.NewRecorder()
		taken := a.checkpointShares(w, httptest.NewRequest(c.method, c.path, nil), c.ws, principal{})
		if taken != c.taken || taken && w.Code != c.status {
			t.Errorf("%s %s: %v %d %s", c.method, c.path, taken, w.Code, w.Body)
		}
	}
}

func TestOnlySignedInAdministratorsMayLook(t *testing.T) {
	for _, p := range []principal{{}, {method: "operator_token", role: "admin"}, {method: "cloudflare_access", email: "a@example.com"}} {
		w := httptest.NewRecorder()
		shareError(w, func() error { _, err := (&api{}).shareOwner(nil, nil, p); return err }())
		if w.Code != 403 || w.Header().Get("X-Faraday-Permission") != "role" || !strings.Contains(w.Body.String(), shareDenied) {
			t.Errorf("%+v: %d %v %s", p, w.Code, w.Header(), w.Body)
		}
	}
	w := httptest.NewRecorder()
	shareError(w, errBoom)
	if w.Code != 503 || !strings.Contains(w.Body.String(), shareUnverified) {
		t.Errorf("%d %s", w.Code, w.Body)
	}
}

var errBoom = &boom{}

type boom struct{}

func (*boom) Error() string { return "boom" }
