package pyexec

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"unicode/utf8"
)

const (
	// DefaultMaxLine bounds one event line. A CPU trial result with examples is
	// the largest thing sent today and stays well under it.
	DefaultMaxLine   = 4 << 20
	maxProgressLines = 10000
)

var errLineTooLong = errors.New("event line is too long")

// readLine returns the next line without its newline. It fails with
// errLineTooLong instead of buffering without bound. A final line with no
// newline is returned with io.EOF so the caller can call it truncated.
func readLine(r *bufio.Reader, max int) ([]byte, error) {
	var line []byte
	for {
		chunk, err := r.ReadSlice('\n')
		if len(line)+len(chunk) > max+1 {
			return nil, errLineTooLong
		}
		line = append(line, chunk...)
		switch {
		case err == nil:
			return line[:len(line)-1], nil
		case errors.Is(err, bufio.ErrBufferFull):
			continue
		default:
			return line, err
		}
	}
}

// outcome is what the stream said, once it has ended.
type outcome struct {
	result  json.RawMessage
	failure *Error
}

// parser enforces the event grammar: progress* then exactly one terminal event,
// then nothing.
type parser struct {
	spec     Spec
	maxLine  int
	seq      int
	last     Progress
	lines    int
	terminal *outcome
	onProg   func(Progress)
}

// feed consumes one line. A non-nil error is a malformed_output failure, and
// the caller should stop the worker.
func (p *parser) feed(line []byte) *Error {
	p.lines++
	if p.terminal != nil {
		return fail(MalformedOutput, "output continues after the final event")
	}
	if len(line) == 0 {
		return fail(MalformedOutput, "empty line in the event stream")
	}
	if len(line) > p.maxLine {
		return fail(MalformedOutput, "event line exceeds %d bytes", p.maxLine)
	}
	if !utf8.Valid(line) {
		return fail(MalformedOutput, "event line is not valid UTF-8")
	}
	var w wire
	if err := decodeStrict(line, &w); err != nil {
		return fail(MalformedOutput, "event line is not a valid event: %v", err)
	}
	if w.V == nil || *w.V != Version {
		return fail(MalformedOutput, "event has the wrong contract version")
	}
	switch w.Type {
	case "progress":
		return p.progress(w)
	case "result":
		if w.Seq != nil || w.Stage != nil || w.Completed != nil || w.Total != nil ||
			w.Message != nil || w.Code != nil || len(w.Result) == 0 {
			return fail(MalformedOutput, "result event has the wrong fields")
		}
		res, err := validateResult(p.spec, w.Result)
		if err != nil {
			return fail(MalformedOutput, "result is not a valid %s result: %v", p.spec.Kind, err)
		}
		p.terminal = &outcome{result: res}
	case "failure":
		if w.Seq != nil || w.Stage != nil || w.Completed != nil || w.Total != nil || len(w.Result) != 0 {
			return fail(MalformedOutput, "failure event has the wrong fields")
		}
		if w.Code == nil || !workerCodes[Code(*w.Code)] {
			return fail(MalformedOutput, "failure event has an unknown or reserved code")
		}
		msg := string(Code(*w.Code))
		if w.Message != nil && *w.Message != "" {
			msg = clip(*w.Message, 500)
		}
		p.terminal = &outcome{failure: &Error{Code: Code(*w.Code), Message: msg}}
	default:
		return fail(MalformedOutput, "unknown event type %q", clip(w.Type, 32))
	}
	return nil
}

func (p *parser) progress(w wire) *Error {
	if w.Result != nil || w.Code != nil || w.Seq == nil || w.Stage == nil || w.Completed == nil || w.Total == nil {
		return fail(MalformedOutput, "progress event has the wrong fields")
	}
	if p.lines > maxProgressLines {
		return fail(MalformedOutput, "too many progress events")
	}
	pr := Progress{Seq: *w.Seq, Stage: *w.Stage, Completed: *w.Completed, Total: *w.Total}
	if w.Message != nil {
		pr.Message = *w.Message
	}
	switch {
	case pr.Seq != p.seq+1:
		return fail(MalformedOutput, "progress seq %d follows %d", pr.Seq, p.seq)
	case !stageRE.MatchString(pr.Stage):
		return fail(MalformedOutput, "progress stage is invalid")
	case pr.Total < 1 || pr.Completed < 0 || pr.Completed > pr.Total:
		return fail(MalformedOutput, "progress %d of %d is out of range", pr.Completed, pr.Total)
	case pr.Completed < p.last.Completed:
		return fail(MalformedOutput, "progress went backwards")
	case len(pr.Message) > 200:
		return fail(MalformedOutput, "progress message is too long")
	}
	p.seq, p.last = pr.Seq, pr
	if p.onProg != nil {
		p.onProg(pr)
	}
	return nil
}

// validateResult checks a result against what its kind promises and returns it
// compacted. Optional keys the Python models may add (examples, labels, rule,
// validation, practice, prediction) pass through untouched; what is checked is
// everything a caller relies on.
func validateResult(spec Spec, raw json.RawMessage) (json.RawMessage, error) {
	var obj map[string]json.RawMessage
	if err := json.Unmarshal(raw, &obj); err != nil || obj == nil {
		return nil, errors.New("not a JSON object")
	}
	var err error
	switch spec.Kind {
	case CPUTrial:
		err = checkCPUTrial(spec, obj)
	case HarborCheck:
		err = checkHarbor(spec, obj)
	}
	if err != nil {
		return nil, err
	}
	var out bytes.Buffer
	if err := json.Compact(&out, raw); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}
