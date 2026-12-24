package main

import "testing"

// Expected values below were produced by the Python reference
// (repr(float), json.dumps and trace_redaction.redact).
func TestFormatFloatMatchesPythonRepr(t *testing.T) {
	cases := map[float64]string{
		1.0: "1.0", 0.1: "0.1", 1e16: "1e+16", 1e-5: "1e-05", 1.5e300: "1.5e+300",
		123456789.123456789: "123456789.12345679", 2.5: "2.5", 1e22: "1e+22", 100.0: "100.0",
	}
	for in, want := range cases {
		if got := formatFloat(in); got != want {
			t.Errorf("formatFloat(%v) = %q, want %q", in, got, want)
		}
	}
}

func TestPyDumpsEscapesLikePython(t *testing.T) {
	value, err := parseStrict([]byte(`{"a":"é😀","b":[1,2.5]}`))
	if err != nil {
		t.Fatal(err)
	}
	if got, want := pyDumps(value), `{"a": "\u00e9\ud83d\ude00", "b": [1, 2.5]}`; got != want {
		t.Errorf("pyDumps = %s, want %s", got, want)
	}
}

func TestPyDumpsEscapesDelete(t *testing.T) {
	if got, want := pyDumps("a\x7f~"), `"a\u007f~"`; got != want {
		t.Errorf("pyDumps = %s, want %s", got, want)
	}
}

func TestParseStrictRejectsWhatPythonRejects(t *testing.T) {
	for _, raw := range []string{`{"a":1,"a":2}`, `{"a":NaN}`, `[Infinity]`, `{"a":`, `{} x`} {
		if _, err := parseStrict([]byte(raw)); err == nil {
			t.Errorf("parseStrict(%s) accepted", raw)
		}
	}
}

func TestPyStripUsesUnicodeWhitespaceOnly(t *testing.T) {
	if got := pyStrip("\u2028 x\u00a0"); got != "x" {
		t.Errorf("got %q", got)
	}
	if got := pyStrip("\x1fx\x1f"); got != "\x1fx\x1f" {
		t.Errorf("control separators must stay, got %q", got)
	}
}

func TestRedactMatchesPython(t *testing.T) {
	cases := []struct {
		in, out string
		n       int
	}{
		{"token=abc123 ok", "token=abc123 ok", 0},
		{"Bearer secret.value x", "[REDACTED] x", 1},
		{"key sk-abcdefghijklmnopqrstuvwxyz0123 end", "key [REDACTED] end", 1},
		{"tokenx=1", "tokenx=1", 0},
		{"plain text", "plain text", 0},
	}
	for _, c := range cases {
		got, n := redact(c.in)
		if got != c.out || n != c.n {
			t.Errorf("redact(%q) = %q,%d want %q,%d", c.in, got, n, c.out, c.n)
		}
	}
}
