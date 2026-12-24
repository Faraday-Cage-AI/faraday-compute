package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"
)

// Expected values come from Python's repr and json.dumps.
func TestPythonFloatFormat(t *testing.T) {
	for raw, want := range map[string]string{
		"100.0": "100.0", "1.5": "1.5", "1e16": "1e+16", "1e-5": "1e-05",
		"123456789012345680.0": "1.2345678901234568e+17", "0.0001": "0.0001",
		"1e22": "1e+22", "5e-324": "5e-324", "-0.0": "-0.0",
		"1.7976931348623157e308": "1.7976931348623157e+308", "0.1": "0.1",
		"12345.678": "12345.678", "1e15": "1000000000000000.0",
		"9999999999999998.0": "9999999999999998.0", "1E2": "100.0", "-2.50e-3": "-0.0025",
	} {
		f, err := strconv.ParseFloat(raw, 64)
		if err != nil {
			t.Fatal(err)
		}
		if got := formatFloat(f); got != want {
			t.Errorf("%s: got %s, want %s", raw, got, want)
		}
	}
}

func TestCanonicalJSON(t *testing.T) {
	value, ok := strictJSON(`{"b":[1,2.50,"é\u2028<>&"],"a":null,"c":1e2,"d":-0}`)
	if !ok {
		t.Fatal("rejected valid JSON")
	}
	got, err := canonicalJSON(value)
	if err != nil {
		t.Fatal(err)
	}
	want := "{\"a\":null,\"b\":[1,2.5,\"é\u2028<>&\"],\"c\":100.0,\"d\":0}"
	if got != want {
		t.Fatalf("got %s, want %s", got, want)
	}
	for _, bad := range []string{`{"a":1,"a":2}`, `{"a":NaN}`, `[1,]`, ``, `{} x`, `{"a":1e999}`} {
		value, ok := strictJSON(bad)
		if ok {
			if _, err := canonicalJSON(value); err == nil {
				t.Errorf("accepted %q", bad)
			}
		}
	}
}

func TestUUID5MatchesPython(t *testing.T) {
	if got := uuid5("faraday-traces:abc"); got != "827df706-7cb2-505e-b65e-9f73f112e56a" {
		t.Fatal(got)
	}
}

func TestSecretScan(t *testing.T) {
	for text, want := range map[string]bool{
		"The answer is 4": false, "password=hunter2": true, "Bearer abc.def": true,
		"sk-abcdefghijklmnop": true, "AKIAABCDEFGHIJKLMNOP": true,
		"-----BEGIN PRIVATE KEY-----":                                 false,
		"-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----": true,
	} {
		if got := redactions(text) > 0; got != want {
			t.Errorf("%q: got %v", text, got)
		}
	}
	if redactions(object{"api_key": "x"}) == 0 || redactions([]any{object{"note": "ok"}}) != 0 {
		t.Error("keys are scanned as Python does")
	}
}

func TestReviewValidation(t *testing.T) {
	digest := strings.Repeat("a", 64)
	for name, test := range map[string]struct {
		body   object
		failed []string
	}{
		"approve":              {object{"digest": digest, "decision": "approve", "expected": "ok", "group": "g", "review_ref": "r"}, nil},
		"reject":               {object{"digest": digest, "decision": "reject", "expected": nil, "review_ref": "r"}, nil},
		"approve needs answer": {object{"digest": digest, "decision": "approve", "review_ref": "r"}, []string{"value_error"}},
		"reject has answer":    {object{"digest": digest, "decision": "reject", "expected": "x", "review_ref": "r"}, []string{"value_error"}},
		"bad fields": {object{"digest": "x", "decision": "maybe", "extra": 1, "metric": "fuzzy", "review_ref": 3},
			[]string{"string_pattern_mismatch", "literal_error", "literal_error", "string_type", "extra_forbidden"}},
		"missing":  {object{}, []string{"missing", "missing", "missing"}},
		"stripped": {object{"digest": digest, "decision": "reject", "review_ref": "  r  "}, nil},
	} {
		t.Run(name, func(t *testing.T) {
			_, errs := parseReview(test.body)
			var got []string
			for _, e := range errs {
				got = append(got, e.kind)
			}
			if strings.Join(got, ",") != strings.Join(test.failed, ",") {
				t.Fatalf("got %v, want %v", got, test.failed)
			}
		})
	}
	review, _ := parseReview(object{"digest": digest, "decision": "reject", "review_ref": "  r  "})
	if review.reviewRef != "r" || review.metric != "exact_match" {
		t.Fatal("whitespace is stripped and the metric defaults")
	}
}

func TestExportValidation(t *testing.T) {
	a, b := "2a333938-e730-4277-95cc-0155f5158d70", "ff52003c-55e1-4f60-bcc2-4f94feccac24"
	spec, errs := parseExport(object{"name": "set", "trace_ids": []any{b, strings.ToUpper(a)}})
	if len(errs) != 0 || spec.ids[0] != a || spec.ids[1] != b {
		t.Fatalf("ids are normalized and sorted: %v %v", spec.ids, errs)
	}
	for name, body := range map[string]object{
		"duplicate": {"name": "set", "trace_ids": []any{a, a}},
		"empty":     {"name": "set", "trace_ids": []any{}},
		"name":      {"name": "Set", "trace_ids": []any{a}},
		"not uuid":  {"name": "set", "trace_ids": []any{"x"}},
		"not list":  {"name": "set", "trace_ids": "x"},
	} {
		if _, errs := parseExport(body); len(errs) == 0 {
			t.Errorf("%s was accepted", name)
		}
	}
	over := make([]any, 101)
	for i := range over {
		over[i] = a
	}
	if _, errs := parseExport(object{"name": "set", "trace_ids": over}); len(errs) != 1 || errs[0].kind != "too_long" {
		t.Fatalf("limit: %v", errs)
	}
}

func TestBodyContentType(t *testing.T) {
	for contentType, want := range map[string]string{
		"": "model_attributes_type", "text/plain": "model_attributes_type",
		"application/json": "", "Application/JSON; charset=utf-8": "", "application/vnd.x+json": "",
		"text/json": "model_attributes_type",
	} {
		r := httptest.NewRequest("POST", "/", strings.NewReader(`{"a":1}`))
		if contentType != "" {
			r.Header.Set("Content-Type", contentType)
		}
		_, errs, ok := decodeJSONObject(httptest.NewRecorder(), r)
		got := ""
		if len(errs) > 0 {
			got = errs[0].kind
		}
		if !ok || got != want {
			t.Errorf("%q: got %q", contentType, got)
		}
	}
	for body, want := range map[string]int{"{": 1, `{"a": }`: 6, "{}  x": 4} {
		r := httptest.NewRequest("POST", "/", strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		_, errs, _ := decodeJSONObject(httptest.NewRecorder(), r)
		if len(errs) != 1 || errs[0].kind != "json_invalid" || errs[0].loc[0] != want {
			t.Errorf("%q: %v", body, errs)
		}
	}
}

func TestValidationResponseHidesValues(t *testing.T) {
	w := httptest.NewRecorder()
	respondValidation(w, validationErrors{{[]any{"digest"}, "string_pattern_mismatch"}, {[]any{"zzz_unknown"}, "extra_forbidden"}, {[]any{"trace_ids", 3}, "uuid_parsing"}})
	if w.Code != http.StatusUnprocessableEntity {
		t.Fatal(w.Code)
	}
	var got struct{ Detail []object }
	if err := json.Unmarshal(w.Body.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	want := `[{"loc":["digest"],"msg":"Use the format shown for this field.","type":"string_pattern_mismatch"},{"loc":["field"],"msg":"Remove the unsupported field.","type":"extra_forbidden"},{"loc":["trace_ids",3],"msg":"Check this value and its related fields.","type":"invalid"}]`
	raw, _ := json.Marshal(got.Detail)
	if string(raw) != want {
		t.Fatalf("got %s", raw)
	}
}
