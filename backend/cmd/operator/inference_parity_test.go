package main

import (
	"encoding/json"
	"net/http/httptest"
	"os"
	"reflect"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// These tables are recorded from the Python operator by
// testdata/gen_inference_cases.py. The Go port must give the same answer.

var repeatMarker = regexp.MustCompile(`\{\{(\d+)\*(.*?)\}\}`)

func expandRepeats(text string) string {
	return repeatMarker.ReplaceAllStringFunc(text, func(m string) string {
		parts := repeatMarker.FindStringSubmatch(m)
		n, _ := strconv.Atoi(parts[1])
		return strings.Repeat(parts[2], n)
	})
}

func TestChatValidationMatchesPython(t *testing.T) {
	raw, err := os.ReadFile("testdata/chat_validation.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Body   string `json:"body"`
		Detail any    `json:"detail"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	a, _ := budgetAPI(t)
	for _, c := range cases {
		body := expandRepeats(c.Body)
		r := httptest.NewRequest("POST", "/v1/chat/completions", strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("Authorization", "Bearer "+a.token)
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		label := c.Body
		if len(label) > 200 {
			label = label[:200] + "..."
		}
		if c.Detail == nil {
			if w.Code == 422 {
				t.Errorf("valid body refused: %s\n got %s", label, w.Body.String())
			}
			continue
		}
		var got struct{ Detail any }
		if err := json.Unmarshal(w.Body.Bytes(), &got); err != nil || w.Code != 422 || !reflect.DeepEqual(got.Detail, c.Detail) {
			want, _ := json.Marshal(c.Detail)
			gotText := w.Body.String()
			if len(gotText) > 600 {
				gotText = gotText[:600]
			}
			t.Errorf("%s:\n got  %d %s\n want 422 %.600s", label, w.Code, gotText, want)
		}
	}
	t.Logf("%d bodies compared", len(cases))
}

func TestTokenCostMatchesPython(t *testing.T) {
	raw, err := os.ReadFile("testdata/token_costs.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Input, Output string
		Cached        *string
		Prompt        int64
		Completion    int64
		CachedTokens  *int64 `json:"cached_tokens"`
		Basis         string
		Cost, Float   *string
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	for _, c := range cases {
		cfg := endpointConfig{Pricing: &endpointPricing{Input: json.Number(c.Input), Output: json.Number(c.Output)}}
		if c.Cached != nil {
			n := json.Number(*c.Cached)
			cfg.Pricing.Cached = &n
		}
		done := &completion{usageReported: true, promptTokens: c.Prompt, completionTokens: c.Completion, cachedPromptTokens: c.CachedTokens}
		cost, basis := tokenCost(cfg, done)
		label := c.Input + "/" + c.Output + "/" + deref(c.Cached) + " " + strconv.FormatInt(c.Prompt, 10) + "+" + strconv.FormatInt(c.Completion, 10)
		if basis != c.Basis {
			t.Errorf("%s: basis %s, Python %s", label, basis, c.Basis)
			continue
		}
		if c.Cost == nil {
			if cost != nil {
				t.Errorf("%s: cost %s, Python none", label, cost.String())
			}
			continue
		}
		if cost == nil {
			t.Errorf("%s: no cost, Python %s", label, *c.Cost)
			continue
		}
		if cost.String() != *c.Cost {
			t.Errorf("%s: cost %s, Python %s", label, cost.String(), *c.Cost)
		}
		if got := formatFloat(cost.float()); got != *c.Float {
			t.Errorf("%s: float %s, Python %s", label, got, *c.Float)
		}
	}
	t.Logf("%d costs compared", len(cases))
}
