package main

import (
	"errors"
	"strings"
	"unicode"
)

// A port of CPython's csv.reader with the excel dialect and strict=True, which
// connectors._csv_rows uses. encoding/csv differs on quoting, blank lines and
// bare carriage returns, and an import must produce the same rows or the same
// failure as Python did.

const csvFieldLimit = 131072

var errCSV = errors.New("malformed or oversized CSV field")

type csvState int

const (
	csvStartRecord csvState = iota
	csvStartField
	csvInField
	csvInQuoted
	csvQuoteInQuoted
	csvEatNewline
)

type csvReader struct {
	lines []string // each keeps its trailing "\n", like iterating a StringIO
	next  int
}

func newCSVReader(text string) *csvReader {
	var lines []string
	for text != "" {
		end := strings.IndexByte(text, '\n') + 1
		if end == 0 {
			end = len(text)
		}
		lines = append(lines, text[:end])
		text = text[end:]
	}
	return &csvReader{lines: lines}
}

// record returns the next record, an empty one for a blank line, or ok=false
// at the end of the input.
func (r *csvReader) record() (fields []string, ok bool, err error) {
	const eol = rune(-1)
	state := csvStartRecord
	var field []rune
	pending := false // a field is open (Python's field_len != 0 check is on the buffer)
	save := func() {
		fields = append(fields, string(field))
		field, pending = field[:0], false
	}
	add := func(c rune) error {
		if len(field) >= csvFieldLimit {
			return errCSV
		}
		field = append(field, c)
		pending = true
		return nil
	}
	process := func(c rune) error {
		switch state {
		case csvStartRecord:
			if c == eol {
				return nil
			}
			if c == '\n' || c == '\r' {
				state = csvEatNewline
				return nil
			}
			state = csvStartField
			fallthrough
		case csvStartField:
			switch {
			case c == '\n' || c == '\r' || c == eol:
				save()
				if c == eol {
					state = csvStartRecord
				} else {
					state = csvEatNewline
				}
			case c == '"':
				state = csvInQuoted
			case c == ',':
				save()
			default:
				state = csvInField
				return add(c)
			}
		case csvInField:
			switch {
			case c == '\n' || c == '\r' || c == eol:
				save()
				if c == eol {
					state = csvStartRecord
				} else {
					state = csvEatNewline
				}
			case c == ',':
				save()
				state = csvStartField
			default:
				return add(c)
			}
		case csvInQuoted:
			switch {
			case c == eol:
			case c == '"':
				state = csvQuoteInQuoted
			default:
				return add(c)
			}
		case csvQuoteInQuoted:
			switch {
			case c == '"':
				state = csvInQuoted
				return add(c)
			case c == ',':
				save()
				state = csvStartField
			case c == '\n' || c == '\r' || c == eol:
				save()
				if c == eol {
					state = csvStartRecord
				} else {
					state = csvEatNewline
				}
			default:
				return errCSV // strict: ',' expected after '"'
			}
		case csvEatNewline:
			switch {
			case c == '\n' || c == '\r':
			case c == eol:
				state = csvStartRecord
			default:
				return errCSV // new-line character seen in unquoted field
			}
		}
		return nil
	}
	for {
		if r.next >= len(r.lines) {
			// End of input inside a record is an error in strict mode.
			if pending || state == csvInQuoted {
				return nil, false, errCSV
			}
			return nil, false, nil
		}
		line := r.lines[r.next]
		r.next++
		for _, c := range line {
			if err := process(c); err != nil {
				return nil, false, err
			}
		}
		if err := process(eol); err != nil {
			return nil, false, err
		}
		if state == csvStartRecord {
			if fields == nil {
				fields = []string{}
			}
			return fields, true, nil
		}
	}
}

// pyIsSpace is str.isspace for one character.
func pyIsSpace(c rune) bool { return unicode.IsSpace(c) || c >= 0x1c && c <= 0x1f }

func pyIsBlank(s string) bool {
	for _, c := range s {
		if !pyIsSpace(c) {
			return false
		}
	}
	return true
}

// pyStripSpace is str.strip().
func pyStripSpace(s string) string { return strings.TrimFunc(s, pyIsSpace) }

// pyFields is str.split() with no arguments.
func pyFields(s string) []string { return strings.FieldsFunc(s, pyIsSpace) }
