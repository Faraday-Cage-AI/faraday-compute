package main

import (
	"context"
	"errors"
	"mime"
	"net/http"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

// Bounded OpenAI text events over one HTTP connection, without redirects or
// retries (completion_stream.py). Only validated text leaves this file, and
// only after a finish reason and the terminal [DONE] event have both arrived.

const (
	maxStreamBytes = 8 * 1024 * 1024
	maxEventBytes  = 256 * 1024
	maxTextChars   = 128000
	maxEvents      = 65536
)

// streamControl stops one stream for a named reason: a client that left, a
// deadline, or the server shutting down. The first reason wins.
type streamControl struct {
	ctx    context.Context
	cancel context.CancelCauseFunc
	timer  context.CancelFunc
}

type stopReason string

func (r stopReason) Error() string { return string(r) }

func newStreamControl(parent context.Context, window time.Duration) *streamControl {
	timed, stop := context.WithDeadlineCause(parent, time.Now().Add(window), stopReason("stream_timeout"))
	ctx, cancel := context.WithCancelCause(timed)
	return &streamControl{ctx: ctx, cancel: cancel, timer: stop}
}

// stop records why the stream ended. The first call wins.
func (c *streamControl) stop(reason string) { c.cancel(stopReason(reason)) }

func (c *streamControl) close() {
	c.cancel(context.Canceled)
	c.timer()
}

// reason is why the stream stopped, or "" while it is running.
func (c *streamControl) reason() string {
	if c.ctx.Err() == nil {
		return ""
	}
	var r stopReason
	if errors.As(context.Cause(c.ctx), &r) {
		return string(r)
	}
	// A parent cancellation (the connection or the server) is a disconnect.
	return "client_disconnected"
}

func (c *streamControl) stopped() bool { return c.ctx.Err() != nil }

// errInterrupted is StreamInterrupted.
var errInterrupted = errors.New("The stream was interrupted")

func (c *streamControl) check() error {
	if c.stopped() {
		return errInterrupted
	}
	return nil
}

// eventReader is event_data: UTF-8 server-sent events including CR/LF
// framing, comments and multi-line data, with hard limits on every size.
type eventReader struct {
	body      interface{ Read([]byte) (int, error) }
	control   *streamControl
	buf       []byte
	line      []byte
	data      []string
	total     int
	eventSize int
	events    int
	skipLF    bool
	first     bool
	pending   []string // events found in the last chunk, in order
}

func newEventReader(body interface{ Read([]byte) (int, error) }, control *streamControl) *eventReader {
	return &eventReader{body: body, control: control, buf: make([]byte, 4096), first: true}
}

// next returns the data of the next event, or an error. An incomplete event
// at the end of the stream is never a terminal completion.
func (r *eventReader) next() (string, error) {
	for len(r.pending) == 0 {
		if err := r.control.check(); err != nil {
			return "", err
		}
		n, err := r.body.Read(r.buf)
		if cerr := r.control.check(); cerr != nil {
			return "", cerr
		}
		if n == 0 && err != nil {
			return "", badReply("Stream ended before its terminal event")
		}
		r.total += n
		if r.total > maxStreamBytes {
			return "", badReply("Stream exceeds its byte limit")
		}
		for _, c := range r.buf[:n] {
			if r.skipLF && c == 10 {
				r.skipLF = false
				continue
			}
			r.skipLF = false
			if c != 10 && c != 13 {
				r.line = append(r.line, c)
				if len(r.line) > maxEventBytes {
					return "", badReply("Stream event exceeds its limit")
				}
				continue
			}
			r.skipLF = c == 13
			if !utf8.Valid(r.line) {
				return "", badReply("Stream is not valid UTF-8")
			}
			text := string(r.line)
			r.line = r.line[:0]
			if r.first {
				text, r.first = strings.TrimPrefix(text, "\ufeff"), false
			}
			switch {
			case text == "":
				if len(r.data) > 0 {
					r.events++
					if r.events > maxEvents {
						return "", badReply("Stream has too many events")
					}
					r.pending = append(r.pending, strings.Join(r.data, "\n"))
				}
				r.data, r.eventSize = nil, 0
			case strings.HasPrefix(text, "data:"):
				value := strings.TrimPrefix(strings.TrimPrefix(text, "data:"), " ")
				r.eventSize += len(value) + 1
				if r.eventSize > maxEventBytes {
					return "", badReply("Stream event exceeds its limit")
				}
				r.data = append(r.data, value)
			}
		}
	}
	event := r.pending[0]
	r.pending = r.pending[1:]
	return event, nil
}

// chunks splits text into the pieces of at most 4096 characters that bound a
// queue item independently of provider framing.
func textChunks(text string) []string {
	var out []string
	for len(text) > 0 {
		end, count := 0, 0
		for end < len(text) && count < 4096 {
			_, size := utf8.DecodeRuneInString(text[end:])
			end += size
			count++
		}
		out = append(out, text[:end])
		text = text[end:]
	}
	return out
}

var finishReasons = map[string]bool{"stop": true, "length": true, "content_filter": true}

// stream makes one streaming call and sends each validated piece of text to
// emit. It returns the completed reply. An error leaves usage unknown and the
// provider outcome unverified.
func (u *upstream) stream(control *streamControl, messages []any, limit int, includeUsage bool, emit func(string) error) (*completion, error) {
	body := u.payload(messages, limit, nil)
	body.set("stream", true)
	if includeUsage {
		so := newOmap()
		so.set("include_usage", true)
		body.set("stream_options", so)
	}
	if err := control.check(); err != nil {
		return nil, err
	}
	req, err := u.newRequest(control.ctx, body, true)
	if err != nil {
		return nil, err
	}
	var once sync.Once
	resp, err := u.client.Do(req)
	if err != nil {
		if cerr := control.check(); cerr != nil {
			return nil, cerr
		}
		return nil, err
	}
	defer once.Do(func() { resp.Body.Close() })
	if err := control.check(); err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusOK {
		return nil, badReply("Provider rejected the stream")
	}
	media, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if media != "text/event-stream" {
		return nil, badReply("Provider did not return an event stream")
	}
	if enc := resp.Header.Get("Content-Encoding"); enc != "" && !strings.EqualFold(enc, "identity") {
		return nil, badReply("Compressed event streams are unsupported")
	}
	return u.completions(resp, control, emit)
}

func (u *upstream) completions(resp *http.Response, control *streamControl, emit func(string) error) (*completion, error) {
	var parts []string
	chars := 0
	var finish string
	var finished bool
	var usage *omap
	filter := newCompletionText(u.cfg)
	requestID := u.requestID(resp.Header)
	model := ""
	events := newEventReader(resp.Body, control)
	send := func(text string) error {
		for _, piece := range textChunks(text) {
			if err := emit(piece); err != nil {
				return err
			}
		}
		return nil
	}
	for {
		raw, err := events.next()
		if err != nil {
			return nil, err
		}
		if err := control.check(); err != nil {
			return nil, err
		}
		if raw == "[DONE]" {
			if !finished {
				return nil, badReply("Stream has no finish reason")
			}
			tail, err := filter.finish()
			if err != nil {
				return nil, err
			}
			if tail != "" {
				parts = append(parts, tail)
				if err := send(tail); err != nil {
					return nil, err
				}
			}
			done := &completion{
				text: strings.Join(parts, ""), requestID: requestID, responseModel: model,
				finishReason: finish, usageReported: usage != nil,
			}
			if usage != nil {
				done.promptTokens, _ = boundedInt(mustGet(usage, "prompt_tokens"))
				done.completionTokens, _ = boundedInt(mustGet(usage, "completion_tokens"))
				if done.cachedPromptTokens, err = tokenDetail(usage, "prompt_tokens_details", "cached_tokens", "prompt_tokens"); err != nil {
					return nil, err
				}
				if done.reasoningTokens, err = tokenDetail(usage, "completion_tokens_details", "reasoning_tokens", "completion_tokens"); err != nil {
					return nil, err
				}
			}
			return done, nil
		}
		tree, err := looseJSON([]byte(raw))
		if err != nil {
			return nil, &failure{"stream_invalid_response", "JSONDecodeError", err}
		}
		value, ok := tree.(*omap)
		if !ok {
			return nil, badReply("Invalid stream event")
		}
		if e, _ := value.get("error"); pyTruthy(e) {
			return nil, badReply("Invalid stream event")
		}
		if o, has := value.get("object"); has && o != nil && o != "chat.completion.chunk" {
			return nil, badReply("Unexpected stream object")
		}
		if model == "" {
			m, _ := value.get("model")
			model = identifier(m)
		}
		if requestID == "" {
			id, _ := value.get("id")
			requestID = identifier(id)
		}
		if current, _ := value.get("usage"); current != nil {
			u, isMap := current.(*omap)
			if usage != nil || !isMap {
				return nil, badReply("Invalid or repeated stream usage")
			}
			for _, key := range []string{"prompt_tokens", "completion_tokens"} {
				if _, ok := boundedInt(mustGet(u, key)); !ok {
					return nil, badReply("Invalid stream usage")
				}
			}
			usage = u
		}
		rawChoices, _ := value.get("choices")
		choices, ok := rawChoices.([]any)
		if !ok || len(choices) > 1 {
			return nil, badReply("Expected one stream choice")
		}
		if len(choices) == 0 {
			if !finished || usage == nil {
				return nil, badReply("Unexpected empty stream choice")
			}
			continue
		}
		choice, ok := choices[0].(*omap)
		if !ok {
			return nil, badReply("Invalid or repeated stream choice")
		}
		if index, ok := mustGet(choice, "index").(pyInt); !ok || index.n.Sign() != 0 || finished {
			return nil, badReply("Invalid or repeated stream choice")
		}
		rawDelta, _ := choice.get("delta")
		delta, ok := rawDelta.(*omap)
		if !ok {
			return nil, badReply("Expected an assistant delta")
		}
		if role, has := delta.get("role"); has && role != nil && role != "assistant" {
			return nil, badReply("Expected an assistant delta")
		}
		if calls, _ := delta.get("tool_calls"); pyTruthy(calls) {
			return nil, badReply("Tool calls require non-streaming inference")
		}
		if call, _ := delta.get("function_call"); pyTruthy(call) {
			return nil, badReply("Tool calls require non-streaming inference")
		}
		if content, _ := delta.get("content"); content != nil {
			text, ok := content.(string)
			if !ok {
				return nil, badReply("Expected text in stream delta")
			}
			chars += utf8.RuneCountInString(text)
			if chars > maxTextChars {
				return nil, badReply("Stream text exceeds its limit")
			}
			text = filter.feed(text)
			parts = append(parts, text)
			if err := send(text); err != nil {
				return nil, err
			}
		}
		if reason, _ := choice.get("finish_reason"); reason != nil {
			s, ok := reason.(string)
			if !ok || !finishReasons[s] {
				return nil, badReply("Unexpected stream finish reason")
			}
			finish, finished = s, true
		}
	}
}

func mustGet(m *omap, key string) any { v, _ := m.get(key); return v }
