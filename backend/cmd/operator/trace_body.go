package main

import (
	"bytes"
	"encoding/json"
	"io"
	"math"
	"math/big"
	"mime"
	"net/http"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Request validation that matches the Python operator's 422 responses: a
// fixed message per error type, locations limited to known schema fields, and
// never the submitted value. See src/faraday_compute/validation.py.
var validationMessages = map[string]string{
	"missing":                 "Fill in this field.",
	"extra_forbidden":         "Remove the unsupported field.",
	"string_type":             "Enter text.",
	"string_too_short":        "Enter a longer value.",
	"string_too_long":         "Shorten this value.",
	"string_pattern_mismatch": "Use the format shown for this field.",
	"literal_error":           "Choose one of the supported options.",
	"list_type":               "Provide a list.",
	"too_short":               "Add the required entries.",
	"too_long":                "Remove entries above the allowed limit.",
	"json_invalid":            "Use valid JSON.",
	"int_parsing":             "Enter a whole number.",
	"int_type":                "Enter a whole number.",
	"int_from_float":          "Enter a whole number.",
	"float_parsing":           "Enter a number.",
	"float_type":              "Enter a number.",
	"finite_number":           "Enter a finite number.",
	"decimal_parsing":         "Enter a USD amount.",
	"decimal_type":            "Enter a USD amount.",
	"decimal_max_places":      "Use at most six decimal places for USD amounts.",
	"greater_than":            "Increase this value to the allowed range.",
	"greater_than_equal":      "Increase this value to the allowed range.",
	"less_than":               "Reduce this value to the allowed range.",
	"less_than_equal":         "Reduce this value to the allowed range.",
	"dict_type":               "Provide an object.",
}

// safeMessages are the application-written value errors validation.py keeps
// word for word. Any other custom validator text gets the fallback.
var safeMessages = map[string]bool{
	"Input, target, group and rejected fields must be distinct":           true,
	"Use a positive reservation within a budget of at most USD 1,000,000": true,
	"Reserve a nonempty test fraction":                                    true,
	"Put system instructions first":                                       true,
}

// valueFailure is a value_error that carries its application message.
func valueFailure(message string) string { return "value_error:" + message }

const validationFallback = "Check this value and its related fields."

type fieldError struct {
	loc  []any
	kind string
}

type validationErrors []fieldError

func (v *validationErrors) add(kind string, loc ...any) {
	*v = append(*v, fieldError{loc, kind})
}

func respondValidation(w http.ResponseWriter, errs validationErrors) {
	details := []object{}
	for _, e := range errs[:min(len(errs), 20)] {
		msg, known := validationMessages[e.kind]
		kind := e.kind
		if !known {
			msg, kind = validationFallback, "invalid"
			if text, ok := strings.CutPrefix(e.kind, "value_error:"); ok && safeMessages[text] {
				msg = text
			}
		}
		loc := []any{}
		for _, part := range e.loc[:min(len(e.loc), 12)] {
			switch p := part.(type) {
			case int:
				if p >= 0 && p <= 10000 {
					loc = append(loc, p)
				} else {
					loc = append(loc, "field")
				}
			case string:
				if schemaFields[p] {
					loc = append(loc, p)
				} else {
					loc = append(loc, "field")
				}
			}
		}
		details = append(details, object{"loc": loc, "msg": msg, "type": kind})
	}
	respond(w, 422, object{"detail": details})
}

// decodeJSONObject reads a request body as FastAPI would for a Pydantic
// model: any JSON object, with numbers kept exact. Everything else is a
// validation error that the caller reports.
func decodeJSONObject(w http.ResponseWriter, r *http.Request) (object, validationErrors, bool) {
	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1<<20))
	if err != nil {
		respondValidation(w, validationErrors{{[]any{}, "json_invalid"}})
		return nil, nil, false
	}
	if len(raw) == 0 {
		return nil, validationErrors{{[]any{}, "missing"}}, true
	}
	// Like FastAPI, only a JSON content type is parsed. Anything else arrives
	// as raw bytes and fails model validation.
	media, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || !strings.HasPrefix(media, "application/") || media != "application/json" && !strings.HasSuffix(media, "+json") {
		return nil, validationErrors{{[]any{}, "model_attributes_type"}}, true
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	var value any
	err = dec.Decode(&value)
	if err == nil {
		end := int(dec.InputOffset())
		rest := bytes.TrimLeft(raw[end:], " \t\r\n")
		if len(rest) > 0 {
			err = &json.SyntaxError{}
			return nil, validationErrors{{[]any{len(raw) - len(rest)}, "json_invalid"}}, true
		}
	} else {
		// Python reports where decoding stopped; Go reports the offset after it.
		position := len(raw)
		if syntax, ok := err.(*json.SyntaxError); ok {
			position = max(int(syntax.Offset)-1, 0)
		}
		return nil, validationErrors{{[]any{position}, "json_invalid"}}, true
	}
	body, ok := value.(object)
	if !ok {
		return nil, validationErrors{{[]any{}, "model_attributes_type"}}, true
	}
	return body, nil, true
}

var (
	digestPattern = regexp.MustCompile(`^[a-f0-9]{64}$`)
	nameShape     = regexp.MustCompile(`^[a-z][a-z0-9-]{0,62}$`)
)

// text validates a string field the way Pydantic does with
// str_strip_whitespace: strip, then check the bounds in code points.
func text(errs *validationErrors, body object, field string, required bool, min, max int, pattern *regexp.Regexp) (string, bool) {
	raw, present := body[field]
	if !present {
		if required {
			errs.add("missing", field)
		}
		return "", false
	}
	s, ok := raw.(string)
	if !ok {
		errs.add("string_type", field)
		return "", false
	}
	s = strings.TrimSpace(s)
	switch n := utf8.RuneCountInString(s); {
	case n < min:
		errs.add("string_too_short", field)
		return "", false
	case n > max:
		errs.add("string_too_long", field)
		return "", false
	}
	if pattern != nil && !pattern.MatchString(s) {
		errs.add("string_pattern_mismatch", field)
		return "", false
	}
	return s, true
}

func literal(errs *validationErrors, body object, field string, required bool, allowed ...string) (string, bool) {
	raw, present := body[field]
	if !present {
		if required {
			errs.add("missing", field)
		}
		return "", false
	}
	s, ok := raw.(string)
	if !ok || !slices.Contains(allowed, s) {
		errs.add("literal_error", field)
		return "", false
	}
	return s, true
}

func extras(errs *validationErrors, body object, allowed ...string) {
	var names []string
	for key := range body {
		if !slices.Contains(allowed, key) {
			names = append(names, key)
		}
	}
	sort.Strings(names)
	for _, key := range names {
		errs.add("extra_forbidden", key)
	}
}

// nullable reports an explicit null for an optional field.
func nullable(body object, field string) bool {
	v, present := body[field]
	return present && v == nil
}

// --- Python-compatible canonical JSON ------------------------------------

func leftPad(s string, n int) string {
	if len(s) >= n {
		return s
	}
	return strings.Repeat("0", n-len(s)) + s
}

var errNonFinite = apiError{422, "Out of range float values are not JSON compliant"}

// canonicalJSON matches json.dumps(value, sort_keys=True, ensure_ascii=False,
// allow_nan=False, separators=(",", ":")) for a value Python parsed from JSON.
func canonicalJSON(value any) (string, error) {
	var b strings.Builder
	if err := writeCanonical(&b, value); err != nil {
		return "", err
	}
	return b.String(), nil
}

func writeCanonical(b *strings.Builder, value any) error {
	switch v := value.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		b.WriteString(strconv.FormatBool(v))
	case json.Number:
		s := string(v)
		if !strings.ContainsAny(s, ".eE") {
			n, ok := new(big.Int).SetString(s, 10)
			if !ok {
				return errNonFinite
			}
			b.WriteString(n.String())
			return nil
		}
		f, err := strconv.ParseFloat(s, 64)
		if err != nil || math.IsInf(f, 0) {
			return errNonFinite
		}
		b.WriteString(formatFloat(f))
	case string:
		quoted, _ := jsonString(v)
		b.WriteString(quoted)
	case []any:
		b.WriteByte('[')
		for i, item := range v {
			if i > 0 {
				b.WriteByte(',')
			}
			if err := writeCanonical(b, item); err != nil {
				return err
			}
		}
		b.WriteByte(']')
	case object:
		keys := make([]string, 0, len(v))
		for key := range v {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		b.WriteByte('{')
		for i, key := range keys {
			if i > 0 {
				b.WriteByte(',')
			}
			quoted, _ := jsonString(key)
			b.WriteString(quoted)
			b.WriteByte(':')
			if err := writeCanonical(b, v[key]); err != nil {
				return err
			}
		}
		b.WriteByte('}')
	default:
		return errNonFinite
	}
	return nil
}

// jsonString escapes like Python with ensure_ascii=False: only control
// characters, quotes and backslashes, and no HTML escaping.
func jsonString(s string) (string, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(s); err != nil {
		return "", err
	}
	out := strings.TrimSuffix(buf.String(), "\n")
	// Go also escapes U+2028 and U+2029; Python leaves them as characters.
	return digestEscapes.Replace(out), nil
}

// strictJSON rejects what connectors.strict_json rejects: duplicate keys and
// non-finite constants. Python's own error text is not reproduced.
func strictJSON(raw string) (any, bool) {
	dec := json.NewDecoder(strings.NewReader(raw))
	dec.UseNumber()
	value, ok := strictValue(dec)
	if !ok || dec.More() {
		return nil, false
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, false
	}
	return value, true
}

func strictValue(dec *json.Decoder) (any, bool) {
	tok, err := dec.Token()
	if err != nil {
		return nil, false
	}
	switch t := tok.(type) {
	case json.Delim:
		switch t {
		case '{':
			out := object{}
			for dec.More() {
				key, err := dec.Token()
				name, isString := key.(string)
				if err != nil || !isString {
					return nil, false
				}
				if _, dup := out[name]; dup {
					return nil, false
				}
				value, ok := strictValue(dec)
				if !ok {
					return nil, false
				}
				out[name] = value
			}
			_, err := dec.Token()
			return out, err == nil
		case '[':
			out := []any{}
			for dec.More() {
				value, ok := strictValue(dec)
				if !ok {
					return nil, false
				}
				out = append(out, value)
			}
			_, err := dec.Token()
			return out, err == nil
		}
		return nil, false
	default:
		return tok, true
	}
}

// --- Secret scan -----------------------------------------------------------

var secretKey = regexp.MustCompile(`(?i)password|passwd|secret|token|authorization|cookie|credential|api.?key`)

var secretPatterns = []*regexp.Regexp{
	regexp.MustCompile(`\bfc[ti]_[a-f0-9]{32}\.[A-Za-z0-9_-]{43}\b`),
	regexp.MustCompile(`-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----`),
	regexp.MustCompile(`(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+`),
	regexp.MustCompile(`\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b`),
	regexp.MustCompile(`\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AKIA[A-Z0-9]{16})\b`),
	regexp.MustCompile(`(?i)(?:password|passwd|api[_-]?key|secret|access[_-]?token)["']?\s*[=:]\s*["']?[^\s,;}]+`),
}

// redactions counts what trace_redaction.redact would replace.
func redactions(value any) int {
	count := 0
	switch v := value.(type) {
	case string:
		for _, pattern := range secretPatterns {
			count += len(pattern.FindAllStringIndex(v, -1))
		}
	case object:
		for key, item := range v {
			count += redactions(key)
			if secretKey.MatchString(key) {
				count++
			} else {
				count += redactions(item)
			}
		}
	case []any:
		for _, item := range v {
			count += redactions(item)
		}
	}
	return count
}
