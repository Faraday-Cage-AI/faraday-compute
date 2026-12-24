package main

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
)

// The expected values in testdata/python_cases.json come from Python itself;
// see gen_python_cases.py.
type pythonCases struct {
	JSON []struct {
		Text, Message string
		Lone          bool
	} `json:"json"`
	CSV []struct {
		Text  string
		Rows  [][][2]any
		Error string
	} `json:"csv"`
}

func loadPythonCases(t *testing.T) pythonCases {
	t.Helper()
	raw, err := os.ReadFile("testdata/python_cases.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases pythonCases
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	return cases
}

func TestJSONMessagesMatchPython(t *testing.T) {
	cases := loadPythonCases(t)
	if len(cases.JSON) < 400 {
		t.Fatalf("only %d cases", len(cases.JSON))
	}
	for _, c := range cases.JSON {
		message, lone := pyJSONCheck(c.Text)
		if message != c.Message || message == "" && lone != c.Lone {
			t.Errorf("%q: got %q lone=%v, Python %q lone=%v", c.Text, message, lone, c.Message, c.Lone)
		}
	}
}

func readCSV(text string) ([][][2]any, string) {
	var rows [][][2]any
	err := csvRows(text, func(v any) error {
		m := v.(*omap)
		var row [][2]any
		for _, key := range m.keys {
			row = append(row, [2]any{key, m.vals[key]})
		}
		rows = append(rows, row)
		return nil
	})
	if err == nil {
		return rows, ""
	}
	if err.Error() == "CSV row width does not match its header" {
		return rows, "WIDTH"
	}
	return rows, err.Error()
}

func TestCSVMatchesPython(t *testing.T) {
	cases := loadPythonCases(t)
	if len(cases.CSV) < 400 {
		t.Fatalf("only %d cases", len(cases.CSV))
	}
	for _, c := range cases.CSV {
		rows, message := readCSV(c.Text)
		got, _ := json.Marshal(append([][][2]any{}, rows...))
		want, _ := json.Marshal(append([][][2]any{}, c.Rows...))
		if message != c.Error || string(got) != string(want) {
			t.Errorf("%q:\n got    %s %q\n Python %s %q", c.Text, got, message, want, c.Error)
		}
	}
}

// Python allows a field of 131072 characters and rejects one more.
func TestCSVFieldLimit(t *testing.T) {
	if rows, message := readCSV("a\n" + strings.Repeat("y", 131072) + "\n"); message != "" || len(rows) != 1 {
		t.Errorf("limit field: %d rows, %q", len(rows), message)
	}
	if _, message := readCSV("a\n" + strings.Repeat("y", 131073) + "\n"); message != "Malformed or oversized CSV field; narrow fields or use JSONL" {
		t.Errorf("oversized field: %q", message)
	}
}
