package main

import (
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Port of trace_redaction.py. Python's \b and \s are Unicode-aware while Go's
// are ASCII-only, so boundaries are checked by hand and \s is spelled out.

const space = `\t\n\v\f\r \x{1c}-\x{1f}\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}`

type redactor struct {
	re           *regexp.Regexp
	start, ended bool // pattern began/ended with \b
}

var redactKey = regexp.MustCompile(`(?i)password|passwd|secret|token|authorization|cookie|credential|api.?key`)

var redactors = []redactor{
	{regexp.MustCompile(`fc[ti]_[a-f0-9]{32}\.[A-Za-z0-9_-]{43}`), true, true},
	{regexp.MustCompile(`-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----`), false, false},
	{regexp.MustCompile(`(?i)Bearer[` + space + `]+[A-Za-z0-9._~+/=-]+`), true, false},
	{regexp.MustCompile(`eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+`), true, true},
	{regexp.MustCompile(`(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AKIA[A-Z0-9]{16})`), true, true},
	{regexp.MustCompile(`(?i)(?:password|passwd|api[_-]?key|secret|access[_-]?token)["']?[` + space + `]*[=:][` + space + `]*["']?[^` + space + `,;}]+`), false, false},
}

const marker = "[REDACTED]"

func pyWord(r rune) bool {
	return r == '_' || unicode.IsLetter(r) || unicode.IsDigit(r) || unicode.Is(unicode.Nl, r) || unicode.Is(unicode.No, r)
}

// atBoundary is Python's \b: exactly one side of the position is a word character.
func atBoundary(s string, i int) bool {
	var before, after bool
	if i > 0 {
		r, _ := utf8.DecodeLastRuneInString(s[:i])
		before = pyWord(r)
	}
	if i < len(s) {
		r, _ := utf8.DecodeRuneInString(s[i:])
		after = pyWord(r)
	}
	return before != after
}

// subn is re.subn with Python's Unicode \b on either end.
func (p redactor) subn(s string) (string, int) {
	var out strings.Builder
	count, last, from := 0, 0, 0
	for from <= len(s) {
		loc := p.re.FindStringIndex(s[from:])
		if loc == nil {
			break
		}
		start, end := from+loc[0], from+loc[1]
		if p.start && !atBoundary(s, start) {
			_, size := utf8.DecodeRuneInString(s[start:])
			from = start + max(size, 1)
			continue
		}
		if p.ended && !atBoundary(s, end) {
			// Python backtracks to a shorter match that ends on a boundary. Bound the
			// search, and redact the whole match rather than risk leaving a secret.
			found, steps := false, 0
			for k := end - 1; k > start && steps < 512; k-- {
				steps++
				if loc := p.re.FindStringIndex(s[start:k]); loc != nil && loc[0] == 0 && atBoundary(s, start+loc[1]) {
					end, found = start+loc[1], true
					break
				}
			}
			if !found && steps < 512 {
				_, size := utf8.DecodeRuneInString(s[start:])
				from = start + max(size, 1)
				continue
			}
		}
		out.WriteString(s[last:start])
		out.WriteString(marker)
		count++
		last = end
		if end == start {
			from = end + 1
		} else {
			from = end
		}
	}
	if count == 0 {
		return s, 0
	}
	out.WriteString(s[last:])
	return out.String(), count
}

// redact returns sanitized JSON and the replacement count. It accepts parsed
// values (*omap, []any, string and scalars) and never mutates its input.
func redact(value any) (any, int) {
	count := 0
	switch t := value.(type) {
	case string:
		for _, p := range redactors {
			var n int
			t, n = p.subn(t)
			count += n
		}
		return t, count
	case *omap:
		clean := newOmap()
		for _, key := range t.keys {
			safe, n := redact(key)
			count += n
			if redactKey.MatchString(key) {
				clean.set(safe.(string), marker)
				count++
				continue
			}
			item, n := redact(t.vals[key])
			count += n
			clean.set(safe.(string), item)
		}
		return clean, count
	case []any:
		clean := make([]any, len(t))
		for i, item := range t {
			var n int
			clean[i], n = redact(item)
			count += n
		}
		return clean, count
	}
	return value, 0
}
