package evaluation

import (
	"errors"
	"math"
	"math/big"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// This file reads JSON the way Python's json.loads does, because the Python
// operator scores answers and validates provider replies with it, and a
// different reading of the same text would score the same answer differently.
// What matters here, and why encoding/json is not used:
//
//   - 1 and 1.0 are different values, and true is not 1.
//   - NaN, Infinity and -Infinity are accepted.
//   - A repeated object key keeps its last value.
//   - A lone \uD800-style escape is a legal character, and two different lone
//     surrogates are two different characters (Go would turn both into U+FFFD).
//   - Whitespace is exactly space, tab, newline and carriage return, and a
//     control character inside a string is an error.
//   - An integer of more than 4300 digits is refused.
//
// Deviation: nesting deeper than maxDepth is an error. Python raises
// RecursionError at about 1000 levels, which its callers do not catch.

const (
	maxDepth     = 900
	maxIntDigits = 4300
)

type kind int

const (
	kNull kind = iota
	kBool
	kInt
	kFloat
	kString
	kArray
	kObject
)

// value is one parsed JSON value. Strings are kept as WTF-8: UTF-8, except that
// a lone surrogate is written as the three bytes that would encode it.
type value struct {
	kind kind
	b    bool
	i    *big.Int
	f    float64
	s    string
	arr  []*value
	obj  map[string]*value
}

var errSyntax = errors.New("invalid JSON")

type bigFloat = big.Float

type parser struct {
	s     string
	pos   int
	depth int
}

// parse reads one JSON document and nothing else.
func parse(text string) (*value, error) {
	if !utf8.ValidString(text) {
		return nil, errSyntax
	}
	p := &parser{s: text}
	p.space()
	v, err := p.value()
	if err != nil {
		return nil, err
	}
	p.space()
	if p.pos != len(p.s) {
		return nil, errSyntax
	}
	return v, nil
}

func (p *parser) space() {
	for p.pos < len(p.s) {
		switch p.s[p.pos] {
		case ' ', '\t', '\n', '\r':
			p.pos++
		default:
			return
		}
	}
}

func (p *parser) value() (*value, error) {
	if p.pos >= len(p.s) {
		return nil, errSyntax
	}
	switch c := p.s[p.pos]; {
	case c == '"':
		s, err := p.str()
		if err != nil {
			return nil, err
		}
		return &value{kind: kString, s: s}, nil
	case c == '{':
		return p.object()
	case c == '[':
		return p.array()
	case c == '-' || (c >= '0' && c <= '9'):
		return p.number()
	}
	for _, lit := range []struct {
		text string
		make func() *value
	}{
		{"null", func() *value { return &value{kind: kNull} }},
		{"true", func() *value { return &value{kind: kBool, b: true} }},
		{"false", func() *value { return &value{kind: kBool} }},
		{"NaN", func() *value { return &value{kind: kFloat, f: math.NaN()} }},
		{"Infinity", func() *value { return &value{kind: kFloat, f: math.Inf(1)} }},
	} {
		if strings.HasPrefix(p.s[p.pos:], lit.text) {
			p.pos += len(lit.text)
			return lit.make(), nil
		}
	}
	return nil, errSyntax
}

func (p *parser) number() (*value, error) {
	start := p.pos
	if strings.HasPrefix(p.s[p.pos:], "-Infinity") {
		p.pos += len("-Infinity")
		return &value{kind: kFloat, f: math.Inf(-1)}, nil
	}
	i := p.pos
	if p.s[i] == '-' {
		i++
	}
	digits := func() int {
		n := 0
		for i < len(p.s) && p.s[i] >= '0' && p.s[i] <= '9' {
			i++
			n++
		}
		return n
	}
	switch {
	case i < len(p.s) && p.s[i] == '0':
		i++
	case i < len(p.s) && p.s[i] >= '1' && p.s[i] <= '9':
		digits()
	default:
		return nil, errSyntax
	}
	intEnd := i
	float := false
	if i+1 < len(p.s) && p.s[i] == '.' && p.s[i+1] >= '0' && p.s[i+1] <= '9' {
		i++
		digits()
		float = true
	}
	if i < len(p.s) && (p.s[i] == 'e' || p.s[i] == 'E') {
		j := i + 1
		if j < len(p.s) && (p.s[j] == '+' || p.s[j] == '-') {
			j++
		}
		if j < len(p.s) && p.s[j] >= '0' && p.s[j] <= '9' {
			i = j
			digits()
			float = true
		}
	}
	text := p.s[start:i]
	p.pos = i
	if float {
		f, err := strconv.ParseFloat(text, 64)
		if err != nil && !errors.Is(err, strconv.ErrRange) {
			return nil, errSyntax
		}
		return &value{kind: kFloat, f: f}, nil
	}
	if intEnd-start-strings.Count(text[:intEnd-start], "-") > maxIntDigits {
		return nil, errSyntax
	}
	n, ok := new(big.Int).SetString(text, 10)
	if !ok {
		return nil, errSyntax
	}
	return &value{kind: kInt, i: n}, nil
}

func (p *parser) array() (*value, error) {
	if p.depth++; p.depth > maxDepth {
		return nil, errSyntax
	}
	defer func() { p.depth-- }()
	p.pos++
	out := &value{kind: kArray, arr: []*value{}}
	p.space()
	if p.pos < len(p.s) && p.s[p.pos] == ']' {
		p.pos++
		return out, nil
	}
	for {
		p.space()
		v, err := p.value()
		if err != nil {
			return nil, err
		}
		out.arr = append(out.arr, v)
		p.space()
		if p.pos >= len(p.s) {
			return nil, errSyntax
		}
		switch p.s[p.pos] {
		case ',':
			p.pos++
		case ']':
			p.pos++
			return out, nil
		default:
			return nil, errSyntax
		}
	}
}

func (p *parser) object() (*value, error) {
	if p.depth++; p.depth > maxDepth {
		return nil, errSyntax
	}
	defer func() { p.depth-- }()
	p.pos++
	out := &value{kind: kObject, obj: map[string]*value{}}
	p.space()
	if p.pos < len(p.s) && p.s[p.pos] == '}' {
		p.pos++
		return out, nil
	}
	for {
		p.space()
		if p.pos >= len(p.s) || p.s[p.pos] != '"' {
			return nil, errSyntax
		}
		key, err := p.str()
		if err != nil {
			return nil, err
		}
		p.space()
		if p.pos >= len(p.s) || p.s[p.pos] != ':' {
			return nil, errSyntax
		}
		p.pos++
		p.space()
		v, err := p.value()
		if err != nil {
			return nil, err
		}
		out.obj[key] = v
		p.space()
		if p.pos >= len(p.s) {
			return nil, errSyntax
		}
		switch p.s[p.pos] {
		case ',':
			p.pos++
		case '}':
			p.pos++
			return out, nil
		default:
			return nil, errSyntax
		}
	}
}

func hex4(s string) (rune, bool) {
	if len(s) < 4 {
		return 0, false
	}
	n, err := strconv.ParseUint(s[:4], 16, 32)
	if err != nil || strings.ContainsAny(s[:4], "+-_ ") {
		return 0, false
	}
	return rune(n), true
}

// appendRune is utf8.AppendRune that also writes surrogates as three bytes.
func appendRune(b []byte, r rune) []byte {
	if r >= 0xD800 && r <= 0xDFFF {
		return append(b, 0xE0|byte(r>>12), 0x80|byte(r>>6)&0x3F, 0x80|byte(r)&0x3F)
	}
	return utf8.AppendRune(b, r)
}

func (p *parser) str() (string, error) {
	p.pos++ // opening quote
	var out []byte
	for {
		if p.pos >= len(p.s) {
			return "", errSyntax
		}
		c := p.s[p.pos]
		switch {
		case c == '"':
			p.pos++
			return string(out), nil
		case c < 0x20:
			return "", errSyntax
		case c != '\\':
			out = append(out, c)
			p.pos++
			continue
		}
		p.pos++
		if p.pos >= len(p.s) {
			return "", errSyntax
		}
		esc := p.s[p.pos]
		p.pos++
		switch esc {
		case '"', '\\', '/':
			out = append(out, esc)
		case 'b':
			out = append(out, '\b')
		case 'f':
			out = append(out, '\f')
		case 'n':
			out = append(out, '\n')
		case 'r':
			out = append(out, '\r')
		case 't':
			out = append(out, '\t')
		case 'u':
			r, ok := hex4(p.s[p.pos:])
			if !ok {
				return "", errSyntax
			}
			p.pos += 4
			if r >= 0xD800 && r <= 0xDBFF && strings.HasPrefix(p.s[p.pos:], `\u`) {
				if low, ok := hex4(p.s[p.pos+2:]); ok && low >= 0xDC00 && low <= 0xDFFF {
					p.pos += 6
					r = 0x10000 + (r-0xD800)<<10 + (low - 0xDC00)
				}
			}
			out = appendRune(out, r)
		default:
			return "", errSyntax
		}
	}
}

// equal is Python's equality of the canonical form json.dumps(sort_keys=True)
// writes: same kinds, same integers, floats with the same bits (NaN equals
// NaN, 0.0 differs from -0.0), same strings, same arrays, same objects.
func equal(a, b *value) bool {
	if a.kind != b.kind {
		return false
	}
	switch a.kind {
	case kNull:
		return true
	case kBool:
		return a.b == b.b
	case kInt:
		return a.i.Cmp(b.i) == 0
	case kFloat:
		if math.IsNaN(a.f) || math.IsNaN(b.f) {
			return math.IsNaN(a.f) && math.IsNaN(b.f)
		}
		return math.Float64bits(a.f) == math.Float64bits(b.f)
	case kString:
		return a.s == b.s
	case kArray:
		if len(a.arr) != len(b.arr) {
			return false
		}
		for i := range a.arr {
			if !equal(a.arr[i], b.arr[i]) {
				return false
			}
		}
		return true
	default:
		if len(a.obj) != len(b.obj) {
			return false
		}
		for k, v := range a.obj {
			w, ok := b.obj[k]
			if !ok || !equal(v, w) {
				return false
			}
		}
		return true
	}
}

// pyStrip is str.strip(): it removes the characters str.isspace accepts. That
// is Go's unicode.IsSpace and the four information separators U+001C to U+001F.
func pyStrip(s string) string {
	return strings.TrimFunc(s, func(r rune) bool {
		return unicode.IsSpace(r) || (r >= 0x1C && r <= 0x1F)
	})
}

// pyLines is str.splitlines() without line endings.
func pyLines(s string) []string {
	var lines []string
	start := 0
	for i := 0; i < len(s); {
		r, n := utf8.DecodeRuneInString(s[i:])
		switch r {
		case '\n', '\v', '\f', 0x1C, 0x1D, 0x1E, 0x85, 0x2028, 0x2029:
			lines = append(lines, s[start:i])
			i += n
			start = i
		case '\r':
			lines = append(lines, s[start:i])
			i += n
			if i < len(s) && s[i] == '\n' {
				i++
			}
			start = i
		default:
			i += n
		}
	}
	if start < len(s) {
		lines = append(lines, s[start:])
	}
	return lines
}

// fmtFloat is the shortest text that reads back as the same float, which is
// what Python's str(float) gives up to the exponent style. Callers parse it
// as a decimal, so only the digits matter.
func fmtFloat(f float64) string { return strconv.FormatFloat(f, 'g', -1, 64) }
