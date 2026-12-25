package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/big"
	"net"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// The provider side of one inference request: the OpenAI-compatible Chat
// Completions call that portability.HTTPCompleter and completion_stream.py
// make. The destination comes only from the verified endpoint; redirects,
// proxies, compression and keep-alive are off, and a reply never leaves this
// file except as validated text, bounded usage and bounded identifiers.

const maxResponseBytes = 2 * 1024 * 1024

var identifierShape = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:/@-]*$`)

// identifier keeps only a bounded identifier, never arbitrary provider data.
func identifier(v any) string {
	s, ok := v.(string)
	if !ok || len(s) > 200 || utf8.RuneCountInString(s) > 200 || !identifierShape.MatchString(s) {
		return ""
	}
	return s
}

// completion is the validated reply, the Python Completion.
type completion struct {
	text               string
	toolCalls          []toolCall
	promptTokens       int64
	completionTokens   int64
	usageReported      bool
	requestID          string
	responseModel      string
	cachedPromptTokens *int64
	reasoningTokens    *int64
	finishReason       string
}

// failure is an upstream outcome that settles a request as failed. Its code is
// recorded; its text is never sent to the caller.
type failure struct {
	code string
	name string // the Python exception class the settled record names
	err  error
}

func (f *failure) Error() string { return f.err.Error() }
func (f *failure) Unwrap() error { return f.err }

func badReply(format string, a ...any) error { return fmt.Errorf(format, a...) }

func getenv(name string) string {
	if name == "" {
		return ""
	}
	return os.Getenv(name)
}

// numberValue is a stored JSON number as the value Python would send back.
func numberValue(n json.Number) any {
	text := string(n)
	if strings.ContainsAny(text, ".eE") {
		f, _ := strconv.ParseFloat(text, 64)
		return pyFloat(f)
	}
	v, _ := new(big.Int).SetString(text, 10)
	return pyInt{v}
}

// upstream calls one registered destination.
type upstream struct {
	cfg    endpointConfig
	key    string
	client *http.Client
}

// credentialFault checks the key the way HTTPCompleter does before any
// request is admitted: present, and printable ASCII with no edge space.
func credentialFault(key string) bool {
	if key == "" || key != strings.TrimFunc(key, pyIsSpace) {
		return true
	}
	for _, c := range key {
		if c < 32 || c > 126 {
			return true
		}
	}
	return false
}

func newUpstream(cfg endpointConfig, requestKey string) (*upstream, error) {
	key := requestKey
	if key == "" {
		key = getenv(deref(cfg.APIKeyEnv))
	}
	if credentialFault(key) {
		return nil, errors.New("credential missing or invalid")
	}
	transport := &http.Transport{
		Proxy:              nil,
		DisableCompression: true,
		DisableKeepAlives:  true,
		DialContext:        (&net.Dialer{}).DialContext,
	}
	return &upstream{cfg: cfg, key: key, client: &http.Client{
		Transport:     transport,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}, nil
}

// payload is HTTPCompleter.payload.
func (u *upstream) payload(messages []any, limit int, tools []toolDefinition) *omap {
	body := newOmap()
	body.set("model", u.cfg.Model)
	body.set("messages", messages)
	body.set(u.cfg.CompletionLimitParameter, limit)
	if u.cfg.Temperature != nil {
		body.set("temperature", numberValue(*u.cfg.Temperature))
	}
	if u.cfg.ReasoningEffort != nil {
		body.set("reasoning_effort", *u.cfg.ReasoningEffort)
	}
	if u.cfg.Provider == "openai" {
		body.set("store", false)
	}
	if u.cfg.Provider == "fireworks" {
		body.set("context_length_exceeded_behavior", "error")
	}
	if len(tools) > 0 {
		list := make([]any, len(tools))
		for i, t := range tools {
			list[i] = t.dump()
		}
		body.set("tools", list)
		body.set("tool_choice", "auto")
		body.set("parallel_tool_calls", false)
	}
	return body
}

func (u *upstream) newRequest(ctx context.Context, body *omap, stream bool) (*http.Request, error) {
	data := []byte(pyDumps(body))
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, u.cfg.BaseURL+"/chat/completions", bytes.NewReader(data))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+u.key)
	req.Header.Set("Accept-Encoding", "identity")
	req.Header.Set("User-Agent", "faraday-operator")
	if stream {
		req.Header.Set("Accept", "text/event-stream")
	}
	return req, nil
}

// requestID is _request_id: a provider header, else nothing.
func (u *upstream) requestID(h http.Header) string {
	if u.cfg.Provider == "river" {
		if id := identifier(h.Get("x-river-request-id")); id != "" {
			return id
		}
	}
	if id := identifier(h.Get("x-request-id")); id != "" {
		return id
	}
	return identifier(h.Get("x-amzn-requestid"))
}

// complete makes one non-streaming call. timeout bounds the whole exchange.
func (u *upstream) complete(ctx context.Context, messages []any, limit int, tools []toolDefinition) (*completion, error) {
	ctx, cancel := context.WithTimeout(ctx, time.Duration(u.cfg.Limits.TimeoutSeconds)*time.Second)
	defer cancel()
	req, err := u.newRequest(ctx, u.payload(messages, limit, tools), false)
	if err != nil {
		return nil, &failure{"response_failed", "ValueError", err}
	}
	resp, err := u.client.Do(req)
	if err != nil {
		name := "URLError"
		if errors.Is(err, context.DeadlineExceeded) {
			name = "TimeoutError" // a local socket timeout: no confirmed provider outcome
		}
		return nil, &failure{"response_failed", name, err}
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case 301, 302, 303, 307, 308:
		if resp.Header.Get("Location") != "" || resp.Header.Get("Uri") != "" {
			// urllib's redirect handler is replaced with one that refuses.
			return nil, &failure{"response_failed", "ValueError", badReply("Inference endpoint redirects are disabled")}
		}
	}
	if resp.StatusCode == 408 || resp.StatusCode == 504 {
		// A client disconnect or a local socket timeout has no confirmed
		// provider outcome; a gateway timeout is a provider timeout.
		return nil, &failure{"provider_timeout", "HTTPError", badReply("HTTP Error %d", resp.StatusCode)}
	}
	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		return nil, &failure{"response_failed", "HTTPError", badReply("HTTP Error %d", resp.StatusCode)}
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes+1))
	if err != nil {
		return nil, &failure{"response_failed", "TimeoutError", err}
	}
	if len(raw) > maxResponseBytes {
		return nil, &failure{"response_failed", "ValueError", badReply("Response exceeds limit")}
	}
	tree, err := looseJSON(raw)
	if err != nil {
		return nil, &failure{"response_failed", "JSONDecodeError", err}
	}
	done, err := u.parseReply(messages, tree, tools)
	if err != nil {
		var named *failure
		if errors.As(err, &named) {
			return nil, named
		}
		return nil, &failure{"response_failed", "ValueError", err}
	}
	if id := u.requestID(resp.Header); id != "" {
		done.requestID = id
	}
	return done, nil
}

// tokenDetail is _token_detail: an optional nested count that must be a
// whole number within the total.
func tokenDetail(usage *omap, group, key, total string) (*int64, error) {
	raw, present := usage.get(group)
	if !present || raw == nil {
		return nil, nil
	}
	detail, ok := raw.(*omap)
	if !ok {
		return nil, badReply("Invalid token usage details")
	}
	value, _ := detail.get(key)
	if value == nil {
		return nil, nil
	}
	n, ok := boundedInt(value)
	if !ok {
		return nil, badReply("Invalid token usage details")
	}
	if all, has := usage.get(total); has {
		if m, ok := all.(pyInt); ok && m.n.IsInt64() && n > m.n.Int64() {
			return nil, badReply("Invalid token usage details")
		} else if !ok && all != nil {
			// Python compares an int to whatever the provider sent.
			if f, isFloat := all.(pyFloat); isFloat && float64(n) > float64(f) {
				return nil, badReply("Invalid token usage details")
			}
		}
	}
	return &n, nil
}

// boundedInt accepts only a JSON integer in 0..10**12 (not a bool or float).
func boundedInt(v any) (int64, bool) {
	n, ok := v.(pyInt)
	if !ok || !n.n.IsInt64() || n.n.Int64() < 0 || n.n.Int64() > 1_000_000_000_000 {
		return 0, false
	}
	return n.n.Int64(), true
}

// parseReply is HTTPCompleter.parse_reply for a non-streaming response.
func (u *upstream) parseReply(messages []any, tree any, tools []toolDefinition) (*completion, error) {
	response, ok := tree.(*omap)
	if !ok {
		return nil, badReply("Expected a completion object")
	}
	// response["choices"][0]["message"], with the exception Python raises at
	// each step; the stored failure records its class name.
	choices, present := response.get("choices")
	if !present {
		return nil, &failure{"response_failed", "KeyError", badReply("choices")}
	}
	var first any
	switch t := choices.(type) {
	case []any:
		if len(t) == 0 {
			return nil, &failure{"response_failed", "IndexError", badReply("list index out of range")}
		}
		first = t[0]
	case *omap: // a mapping has no key 0
		return nil, &failure{"response_failed", "KeyError", badReply("0")}
	case string:
		if t == "" {
			return nil, &failure{"response_failed", "IndexError", badReply("string index out of range")}
		}
		return nil, &failure{"response_failed", "TypeError", badReply("string indices must be integers")}
	default:
		return nil, &failure{"response_failed", "TypeError", badReply("object is not subscriptable")}
	}
	choice, ok := first.(*omap)
	if !ok {
		return nil, &failure{"response_failed", "TypeError", badReply("indices must be integers or slices, not str")}
	}
	rawMessage, found := choice.get("message")
	if !found {
		return nil, &failure{"response_failed", "KeyError", badReply("message")}
	}
	message, ok := rawMessage.(*omap)
	if !ok {
		return nil, badReply("Expected an assistant message")
	}
	var text *string
	foreign := false // content that is neither text nor null
	if c, _ := message.get("content"); c != nil {
		if s, ok := c.(string); ok {
			normalized, err := u.cfg.normalize(s)
			if err != nil {
				return nil, err
			}
			text = &normalized
		} else {
			foreign = true
		}
	}
	done := &completion{}
	if calls, has := message.get("tool_calls"); has && pyTruthy(calls) {
		if len(tools) == 0 {
			return nil, badReply("Unexpected tool completion")
		}
		if role, has := message.get("role"); has && role != "assistant" {
			return nil, badReply("Unexpected tool completion")
		}
		var errs validationErrors
		items, ok := calls.([]any)
		if !ok || len(items) != 1 {
			return nil, badReply("Invalid tool calls")
		}
		call, ok := parseToolCall(&errs, nil, items[0])
		if !ok {
			return nil, badReply("Invalid tool call")
		}
		if foreign || text != nil && utf8.RuneCountInString(*text) > 128000 {
			return nil, badReply("Invalid tool call")
		}
		declared, used := map[string]bool{}, map[string]bool{}
		for _, t := range tools {
			declared[t.name] = true
		}
		for _, m := range messages {
			if mm, ok := m.(*omap); ok {
				if v, ok := mm.get("tool_calls"); ok {
					for _, c := range v.([]any) {
						id, _ := c.(*omap).get("id")
						used[id.(string)] = true
					}
				}
			}
		}
		if !declared[call.name] || used[call.id] {
			return nil, badReply("Undeclared tool or repeated call ID")
		}
		done.toolCalls = []toolCall{call}
	} else if text == nil {
		return nil, badReply("Expected a text or tool completion")
	}
	if text != nil {
		done.text = *text
	}
	usage := &omap{}
	if raw, has := response.get("usage"); has && raw != nil {
		u, ok := raw.(*omap)
		if !ok {
			return nil, badReply("Invalid token usage")
		}
		usage = u
	}
	for _, field := range []struct {
		key string
		dst *int64
	}{{"prompt_tokens", &done.promptTokens}, {"completion_tokens", &done.completionTokens}} {
		if v, has := usage.get(field.key); has {
			n, ok := boundedInt(v)
			if !ok {
				return nil, badReply("Invalid token usage")
			}
			*field.dst = n
		}
	}
	_, hasPrompt := usage.get("prompt_tokens")
	_, hasCompletion := usage.get("completion_tokens")
	done.usageReported = hasPrompt && hasCompletion
	var err error
	if done.cachedPromptTokens, err = tokenDetail(usage, "prompt_tokens_details", "cached_tokens", "prompt_tokens"); err != nil {
		return nil, err
	}
	if done.reasoningTokens, err = tokenDetail(usage, "completion_tokens_details", "reasoning_tokens", "completion_tokens"); err != nil {
		return nil, err
	}
	id, _ := response.get("id")
	done.requestID = identifier(id)
	mdl, _ := response.get("model")
	done.responseModel = identifier(mdl)
	reason, _ := choice.get("finish_reason")
	done.finishReason = identifier(reason)
	return done, nil
}

// truthy is Python truthiness for a decoded JSON value.
func pyTruthy(v any) bool {
	switch t := v.(type) {
	case nil:
		return false
	case bool:
		return t
	case string:
		return t != ""
	case []any:
		return len(t) > 0
	case *omap:
		return len(t.keys) > 0
	case pyInt:
		return t.n.Sign() != 0
	case pyFloat:
		return t != 0
	}
	return true
}
