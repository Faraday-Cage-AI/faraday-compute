package main

import (
	"fmt"
	"strings"
	"unicode/utf8"
)

// pyJSONMessage returns the message connectors.strict_json would raise for
// text, or "" when it parses. The scanner follows CPython's C scanner
// position by position, because Studio shows these messages to people who
// import malformed JSONL. Values are not built here; parseStrict does that.
func pyJSONMessage(text string) string {
	message, _ := pyJSONCheck(text)
	return message
}

// pyJSONCheck also reports whether a valid document holds a lone surrogate
// escape, which Python keeps and Go would silently turn into U+FFFD.
func pyJSONCheck(text string) (string, bool) {
	s := &pyScanner{src: []rune(text)}
	if strings.HasPrefix(text, "\ufeff") {
		return s.fail("Unexpected UTF-8 BOM (decode using utf-8-sig)", 0), false
	}
	s.skip()
	if _, bad := s.value(); bad != "" {
		return bad, false
	}
	s.skip()
	if s.i != len(s.src) {
		return s.fail("Extra data", s.i), false
	}
	return "", s.lone
}

type pyScanner struct {
	src  []rune
	i    int
	lone bool
}

// fail formats like JSONDecodeError: "msg: line L column C (char N)".
func (s *pyScanner) fail(msg string, pos int) string {
	line, col := 1, pos+1
	for k := 0; k < pos && k < len(s.src); k++ {
		if s.src[k] == '\n' {
			line++
			col = pos - k
		}
	}
	return fmt.Sprintf("%s: line %d column %d (char %d)", msg, line, col, pos)
}

func (s *pyScanner) skip() {
	for s.i < len(s.src) && strings.ContainsRune(" \t\n\r", s.src[s.i]) {
		s.i++
	}
}

func (s *pyScanner) has(word string) bool {
	r := []rune(word)
	return s.i+len(r) <= len(s.src) && string(s.src[s.i:s.i+len(r)]) == word
}

// value scans one JSON value. The second result is an error message.
func (s *pyScanner) value() (kind string, bad string) {
	if s.i >= len(s.src) {
		return "", s.fail("Expecting value", s.i)
	}
	switch c := s.src[s.i]; {
	case c == '"':
		return "string", s.str()
	case c == '{':
		return "object", s.object()
	case c == '[':
		return "array", s.array()
	case c == 'n' && s.has("null"):
		s.i += 4
		return "null", ""
	case c == 't' && s.has("true"):
		s.i += 4
		return "true", ""
	case c == 'f' && s.has("false"):
		s.i += 5
		return "false", ""
	case c == 'N' && s.has("NaN"), c == 'I' && s.has("Infinity"), c == '-' && s.has("-Infinity"):
		return "", "Nonfinite JSON numbers are not supported"
	}
	return "number", s.number()
}

func (s *pyScanner) digits() int {
	n := 0
	for s.i < len(s.src) && s.src[s.i] >= '0' && s.src[s.i] <= '9' {
		s.i++
		n++
	}
	return n
}

func (s *pyScanner) number() string {
	start := s.i
	if s.src[s.i] == '-' {
		s.i++
		if s.i >= len(s.src) {
			s.i = start
			return s.fail("Expecting value", start)
		}
	}
	switch c := s.src[s.i]; {
	case c == '0':
		s.i++
	case c >= '1' && c <= '9':
		s.digits()
	default:
		s.i = start
		return s.fail("Expecting value", start)
	}
	if s.i+1 < len(s.src) && s.src[s.i] == '.' && s.src[s.i+1] >= '0' && s.src[s.i+1] <= '9' {
		s.i++
		s.digits()
	}
	if s.i < len(s.src) && (s.src[s.i] == 'e' || s.src[s.i] == 'E') {
		back := s.i
		s.i++
		if s.i < len(s.src) && (s.src[s.i] == '+' || s.src[s.i] == '-') {
			s.i++
		}
		if s.digits() == 0 {
			s.i = back
		}
	}
	return ""
}

func isHex(r rune) bool {
	return r >= '0' && r <= '9' || r >= 'a' && r <= 'f' || r >= 'A' && r <= 'F'
}

// str scans a string with CPython's strict checks.
func (s *pyScanner) str() string {
	begin := s.i
	s.i++
	for {
		for s.i < len(s.src) && s.src[s.i] != '"' && s.src[s.i] != '\\' {
			if s.src[s.i] <= 0x1f {
				return s.fail("Invalid control character at", s.i)
			}
			s.i++
		}
		if s.i >= len(s.src) {
			return s.fail("Unterminated string starting at", begin)
		}
		if s.src[s.i] == '"' {
			s.i++
			return ""
		}
		s.i++ // the backslash
		if s.i >= len(s.src) {
			return s.fail("Unterminated string starting at", begin)
		}
		if s.src[s.i] != 'u' {
			if !strings.ContainsRune(`"\/bfnrt`, s.src[s.i]) {
				return s.fail("Invalid \\escape", s.i-1)
			}
			s.i++
			continue
		}
		s.i++
		if s.i+4 >= len(s.src) {
			return s.fail("Invalid \\uXXXX escape", s.i-1)
		}
		for k := 0; k < 4; k++ {
			if !isHex(s.src[s.i+k]) {
				return s.fail("Invalid \\uXXXX escape", s.i-1)
			}
		}
		var n rune
		for k := 0; k < 4; k++ {
			n = n<<4 | hexValue(s.src[s.i+k])
		}
		s.i += 4
		switch {
		case n >= 0xd800 && n < 0xdc00:
			if s.i+6 < len(s.src) && s.src[s.i] == '\\' && s.src[s.i+1] == 'u' && isHex(s.src[s.i+2]) && isHex(s.src[s.i+3]) && isHex(s.src[s.i+4]) && isHex(s.src[s.i+5]) {
				low := hexValue(s.src[s.i+2])<<12 | hexValue(s.src[s.i+3])<<8 | hexValue(s.src[s.i+4])<<4 | hexValue(s.src[s.i+5])
				if low >= 0xdc00 && low < 0xe000 {
					s.i += 6
					continue
				}
			}
			s.lone = true
		case n >= 0xdc00 && n < 0xe000:
			s.lone = true
		}
	}
}

func (s *pyScanner) object() string {
	s.i++
	s.skip()
	seen, dup := map[string]bool{}, false
	if s.i >= len(s.src) || s.src[s.i] != '}' {
		for {
			if s.i >= len(s.src) || s.src[s.i] != '"' {
				return s.fail("Expecting property name enclosed in double quotes", s.i)
			}
			keyStart := s.i
			if bad := s.str(); bad != "" {
				return bad
			}
			key := decodeKey(string(s.src[keyStart:s.i]))
			s.skip()
			if s.i >= len(s.src) || s.src[s.i] != ':' {
				return s.fail("Expecting ':' delimiter", s.i)
			}
			s.i++
			s.skip()
			if _, bad := s.value(); bad != "" {
				return bad
			}
			// The pairs hook runs once the object closes, so a later syntax
			// error in this object wins over a duplicate.
			dup = dup || seen[key]
			seen[key] = true
			s.skip()
			if s.i < len(s.src) && s.src[s.i] == '}' {
				break
			}
			if s.i >= len(s.src) || s.src[s.i] != ',' {
				return s.fail("Expecting ',' delimiter", s.i)
			}
			s.i++
			s.skip()
		}
	}
	s.i++
	if dup {
		return "Duplicate JSON object keys are not supported"
	}
	return ""
}

func (s *pyScanner) array() string {
	s.i++
	s.skip()
	if s.i >= len(s.src) || s.src[s.i] != ']' {
		for {
			if _, bad := s.value(); bad != "" {
				return bad
			}
			s.skip()
			if s.i < len(s.src) && s.src[s.i] == ']' {
				break
			}
			if s.i >= len(s.src) || s.src[s.i] != ',' {
				return s.fail("Expecting ',' delimiter", s.i)
			}
			s.i++
			s.skip()
		}
	}
	s.i++
	return ""
}

// decodeKey resolves the escapes in a scanned key so that "a" and "\u0061"
// count as duplicates, as they do in Python.
func decodeKey(quoted string) string {
	var out strings.Builder
	r := []rune(quoted)
	for i := 1; i < len(r)-1; i++ {
		if r[i] != '\\' {
			out.WriteRune(r[i])
			continue
		}
		i++
		switch r[i] {
		case 'b':
			out.WriteRune('\b')
		case 'f':
			out.WriteRune('\f')
		case 'n':
			out.WriteRune('\n')
		case 'r':
			out.WriteRune('\r')
		case 't':
			out.WriteRune('\t')
		case 'u':
			var n rune
			for k := 1; k <= 4; k++ {
				n = n<<4 | hexValue(r[i+k])
			}
			i += 4
			if n >= 0xd800 && n < 0xdc00 && i+6 < len(r) && r[i+1] == '\\' && r[i+2] == 'u' {
				var low rune
				for k := 3; k <= 6; k++ {
					low = low<<4 | hexValue(r[i+k])
				}
				if low >= 0xdc00 && low < 0xe000 {
					n = 0x10000 + (n-0xd800)<<10 + low - 0xdc00
					i += 6
				}
			}
			if !utf8.ValidRune(n) {
				n = utf8.RuneError
			}
			out.WriteRune(n)
		default:
			out.WriteRune(r[i])
		}
	}
	return out.String()
}

func hexValue(r rune) rune {
	switch {
	case r >= '0' && r <= '9':
		return r - '0'
	case r >= 'a' && r <= 'f':
		return r - 'a' + 10
	}
	return r - 'A' + 10
}
