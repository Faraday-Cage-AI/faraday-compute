package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strconv"
	"testing"
	"time"
)

func TestTraceRetryMatchesCapacity(t *testing.T) {
	c := credential{
		policy: map[string]any{"max_records": json.Number("10"), "records_per_minute": json.Number("1")},
		used:   1, windowUsed: 1, window: "2026-12-31T23:59",
	}
	now := time.Date(2026, 12, 31, 23, 59, 0, 990000000, time.UTC)
	a := api{traceClock: func() time.Time { return now }}
	for elapsed := 0; elapsed <= 60; elapsed++ {
		status := httptest.NewRecorder()
		a.traceStatus(status, principal{trace: &c})
		var report struct {
			Remaining int `json:"minute_remaining"`
			Retry     int `json:"retry_after_seconds"`
		}
		if err := json.Unmarshal(status.Body.Bytes(), &report); err != nil {
			t.Fatal(err)
		}
		if status.Code != http.StatusOK || report.Retry != 60-elapsed {
			t.Fatalf("second %d, unexpected access report %s", elapsed, status.Body)
		}
		if elapsed == 60 {
			if report.Remaining != 1 {
				t.Fatal("quota did not reset at the start of the new UTC minute")
			}
			break
		}
		// A denied request must never reach the database write.
		var denial *ingestError
		if err := a.consumeTrace(t.Context(), nil, c); !errors.As(err, &denial) {
			t.Fatalf("expected a quota error, got %v", err)
		}
		response := httptest.NewRecorder()
		writeAPIError(response, denial)
		if response.Code != http.StatusTooManyRequests || response.Header().Get("Retry-After") != strconv.Itoa(report.Retry) {
			t.Fatalf("second %d, unexpected retry response %d %v", elapsed, response.Code, response.Header())
		}
		now = now.Add(time.Second)
	}
}
