package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"math/big"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// omap keeps insertion order. The stored trace body is Python's json.dumps of
// a dict, so key order must follow the model's field order.
type omap struct {
	keys []string
	vals map[string]any
}

func newOmap() *omap { return &omap{vals: map[string]any{}} }

func (m *omap) set(key string, value any) {
	if _, ok := m.vals[key]; !ok {
		m.keys = append(m.keys, key)
	}
	m.vals[key] = value
}

func (m *omap) get(key string) (any, bool) { v, ok := m.vals[key]; return v, ok }

// pyInt and pyFloat keep the exact Python value of a JSON number.
type pyInt struct{ n *big.Int }
type pyFloat float64

var errJSON = errors.New("invalid JSON")

// parseStrict mirrors connectors.strict_json: it rejects duplicate keys and
// non-finite numbers, and reads integers and floats as Python would.
func parseStrict(raw []byte) (any, error) {
	if !utf8.Valid(raw) {
		return nil, errJSON
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	value, err := parseValue(dec, 0)
	if err != nil {
		return nil, err
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, errJSON
	}
	return value, nil
}

func parseValue(dec *json.Decoder, depth int) (any, error) {
	// Python's recursion limit rejects very deep documents; stay well inside it.
	if depth > 200 {
		return nil, errJSON
	}
	tok, err := dec.Token()
	if err != nil {
		return nil, errJSON
	}
	switch t := tok.(type) {
	case json.Delim:
		switch t {
		case '{':
			m := newOmap()
			for dec.More() {
				k, err := dec.Token()
				key, ok := k.(string)
				if err != nil || !ok {
					return nil, errJSON
				}
				if _, dup := m.vals[key]; dup {
					return nil, errJSON
				}
				v, err := parseValue(dec, depth+1)
				if err != nil {
					return nil, err
				}
				m.set(key, v)
			}
			if _, err := dec.Token(); err != nil {
				return nil, errJSON
			}
			return m, nil
		case '[':
			list := []any{}
			for dec.More() {
				v, err := parseValue(dec, depth+1)
				if err != nil {
					return nil, err
				}
				list = append(list, v)
			}
			if _, err := dec.Token(); err != nil {
				return nil, errJSON
			}
			return list, nil
		}
		return nil, errJSON
	case json.Number:
		text := string(t)
		if !strings.ContainsAny(text, ".eE") {
			n, ok := new(big.Int).SetString(text, 10)
			if !ok {
				return nil, errJSON
			}
			return pyInt{n}, nil
		}
		f, err := strconv.ParseFloat(text, 64)
		if err != nil || math.IsInf(f, 0) || math.IsNaN(f) {
			return nil, errJSON
		}
		return pyFloat(f), nil
	default:
		return tok, nil // string, bool, nil
	}
}

// formatFloat follows Python's repr(float).
func formatFloat(f float64) string {
	if f == 0 {
		if math.Signbit(f) {
			return "-0.0"
		}
		return "0.0"
	}
	text := strconv.FormatFloat(f, 'e', -1, 64) // d.ddde±XX
	mant, exp, _ := strings.Cut(text, "e")
	sign := ""
	if mant[0] == '-' {
		sign, mant = "-", mant[1:]
	}
	digits := strings.Replace(mant, ".", "", 1)
	e, _ := strconv.Atoi(exp)
	if e < -4 || e >= 16 {
		out := digits[:1]
		if len(digits) > 1 {
			out += "." + digits[1:]
		}
		es := "+"
		if e < 0 {
			es, e = "-", -e
		}
		return fmt.Sprintf("%s%se%s%02d", sign, out, es, e)
	}
	if e < 0 {
		return sign + "0." + strings.Repeat("0", -e-1) + digits
	}
	if len(digits) <= e+1 {
		return sign + digits + strings.Repeat("0", e+1-len(digits)) + ".0"
	}
	return sign + digits[:e+1] + "." + digits[e+1:]
}

// canonical converts a parsed value into plain Go values for the shared digest
// helper. Numbers keep Python's text through json.Number.
func canonical(v any) any {
	switch t := v.(type) {
	case *omap:
		out := make(map[string]any, len(t.keys))
		for _, k := range t.keys {
			out[k] = canonical(t.vals[k])
		}
		return out
	case []any:
		out := make([]any, len(t))
		for i, item := range t {
			out[i] = canonical(item)
		}
		return out
	case pyInt:
		return json.Number(t.n.String())
	case pyFloat:
		return json.Number(formatFloat(float64(t)))
	default:
		return v
	}
}

func contentDigest(v any) string { return digest(canonical(v)) }

func pyString(b *strings.Builder, s string) {
	b.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			b.WriteString(`\"`)
		case r == '\\':
			b.WriteString(`\\`)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r == '\b':
			b.WriteString(`\b`)
		case r == '\f':
			b.WriteString(`\f`)
		case r < 0x20:
			fmt.Fprintf(b, `\u%04x`, r)
		case r < 0x7f || r == 0x7f:
			b.WriteRune(r)
		case r < 0x10000:
			fmt.Fprintf(b, `\u%04x`, r)
		default:
			r -= 0x10000
			fmt.Fprintf(b, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
		}
	}
	b.WriteByte('"')
}

// pyDumps matches json.dumps(value): ASCII output, ", " and ": " separators.
func pyDumps(v any) string {
	var b strings.Builder
	writeDumps(&b, v)
	return b.String()
}

func writeDumps(b *strings.Builder, v any) {
	switch t := v.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		b.WriteString(strconv.FormatBool(t))
	case string:
		pyString(b, t)
	case int:
		b.WriteString(strconv.Itoa(t))
	case int64:
		b.WriteString(strconv.FormatInt(t, 10))
	case pyInt:
		b.WriteString(t.n.String())
	case pyFloat:
		b.WriteString(formatFloat(float64(t)))
	case []any:
		b.WriteByte('[')
		for i, item := range t {
			if i > 0 {
				b.WriteString(", ")
			}
			writeDumps(b, item)
		}
		b.WriteByte(']')
	case []string:
		list := make([]any, len(t))
		for i, s := range t {
			list[i] = s
		}
		writeDumps(b, list)
	case *omap:
		b.WriteByte('{')
		for i, k := range t.keys {
			if i > 0 {
				b.WriteString(", ")
			}
			pyString(b, k)
			b.WriteString(": ")
			writeDumps(b, t.vals[k])
		}
		b.WriteByte('}')
	default:
		panic(fmt.Sprintf("pyDumps: unsupported %T", v))
	}
}

// pydantic strips with Rust's trim, which is Unicode White_Space. That matches
// Go's unicode.IsSpace but, unlike Python's str.strip, leaves U+001C to U+001F.
func pyStrip(s string) string { return strings.TrimFunc(s, unicode.IsSpace) }
