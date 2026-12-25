package main

import (
	"bytes"
	"encoding/json"
	"io"
	"math"
	"math/big"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Chat request validation, field by field as Pydantic's ChatRequest reports it
// (src/faraday_compute/chat_contract.py). The request is read as an ordered
// tree so tool schemas reach the provider in the order the caller wrote them
// and input_characters counts exactly what json.dumps would.

var (
	callIDShape       = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)
	functionNameShape = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_.-]{0,99}$`)
)

type toolCall struct{ id, name, arguments string }

type chatMessage struct {
	role       string
	content    *string
	toolCalls  []toolCall
	toolCallID *string
}

type toolDefinition struct {
	name, description string
	parameters        *omap
}

type chatRequest struct {
	model              string
	messages           []chatMessage
	maxTokens          int
	hasMaxTokens       bool
	stream             bool
	hasStreamOptions   bool
	includeUsage       bool
	tools              []toolDefinition
	toolChoice         bool // "auto" was sent
	parallelToolCalls  bool // false was sent
	declaredToolChoice bool
}

// looseJSON reads a JSON document into the ordered tree pyDumps writes. Unlike
// parseStrict it keeps the last of repeated keys, as json.loads does.
func looseJSON(raw []byte) (any, error) {
	if !utf8.Valid(raw) {
		return nil, errJSON
	}
	dec := json.NewDecoder(bytes.NewReader(rewriteNonFinite(raw)))
	dec.UseNumber()
	value, err := looseValue(dec, 0)
	if err != nil {
		return nil, err
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, errJSON
	}
	return value, nil
}

// rewriteNonFinite spells the constants Python's json module accepts (NaN,
// Infinity, -Infinity) as a number that overflows, which looseValue reads as
// infinity. Only text outside strings is touched.
func rewriteNonFinite(raw []byte) []byte {
	if !bytes.Contains(raw, []byte("NaN")) && !bytes.Contains(raw, []byte("Infinity")) {
		return raw
	}
	var out []byte
	inString := false
	for i := 0; i < len(raw); i++ {
		c := raw[i]
		if inString {
			out = append(out, c)
			switch c {
			case '\\':
				if i+1 < len(raw) {
					i++
					out = append(out, raw[i])
				}
			case '"':
				inString = false
			}
			continue
		}
		switch {
		case c == '"':
			inString = true
			out = append(out, c)
		case bytes.HasPrefix(raw[i:], []byte("NaN")):
			out = append(out, "1e999"...)
			i += 2
		case bytes.HasPrefix(raw[i:], []byte("Infinity")):
			out = append(out, "1e999"...)
			i += 7
		case bytes.HasPrefix(raw[i:], []byte("-Infinity")):
			out = append(out, "-1e999"...)
			i += 8
		default:
			out = append(out, c)
		}
	}
	return out
}

func looseValue(dec *json.Decoder, depth int) (any, error) {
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
				v, err := looseValue(dec, depth+1)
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
				v, err := looseValue(dec, depth+1)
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
		if ne, ok := err.(*strconv.NumError); ok && ne.Err == strconv.ErrRange {
			// Python reads 1E400 as infinity; the field that receives it decides.
			return pyFloat(f), nil
		}
		if err != nil {
			return nil, errJSON
		}
		return pyFloat(f), nil
	default:
		return tok, nil
	}
}

// numberAsJSON turns a tree number into the json.Number intField reads.
func numberAsJSON(v any) (any, bool) {
	switch t := v.(type) {
	case pyInt:
		return json.Number(t.n.String()), true
	case pyFloat:
		return json.Number(formatFloat(float64(t))), true
	}
	return v, false
}

func plainString(v any) (string, bool) { s, ok := v.(string); return s, ok }

// stringField checks one string against Pydantic's bounds. strip reflects
// str_strip_whitespace on the model; length counts code points.
func stringField(errs *validationErrors, loc []any, raw any, strip bool, min, max int, pattern *regexp.Regexp) (string, bool) {
	s, ok := raw.(string)
	if !ok {
		errs.add("string_type", loc...)
		return "", false
	}
	if strip {
		s = pyStrip(s)
	}
	switch n := utf8.RuneCountInString(s); {
	case n < min:
		errs.add("string_too_short", loc...)
		return "", false
	case n > max:
		errs.add("string_too_long", loc...)
		return "", false
	}
	if pattern != nil && !pattern.MatchString(s) {
		errs.add("string_pattern_mismatch", loc...)
		return "", false
	}
	return s, true
}

func at(loc []any, more ...any) []any { return append(append([]any{}, loc...), more...) }

// forbidExtra reports unknown keys after the declared fields, as Pydantic does.
func forbidExtra(errs *validationErrors, loc []any, m *omap, known ...string) {
	var extra []string
	for _, key := range m.keys {
		if !slices.Contains(known, key) {
			extra = append(extra, key)
		}
	}
	// Unsupported fields are reported in alphabetical order, as elsewhere.
	slices.Sort(extra)
	for _, key := range extra {
		errs.add("extra_forbidden", at(loc, key)...)
	}
}

// parseAction is environment_runtime.parse_action's acceptance test: a strict
// JSON object of at most 65536 bytes with no repeated or non-finite members.
func jsonObjectText(text string) bool {
	if len(text) > 65536 {
		return false
	}
	value, err := parseStrict([]byte(text))
	if err != nil {
		return false
	}
	_, ok := value.(*omap)
	return ok
}

func parseToolCall(errs *validationErrors, loc []any, raw any) (toolCall, bool) {
	m, ok := raw.(*omap)
	if !ok {
		errs.add("model_attributes_type", loc...)
		return toolCall{}, false
	}
	before := len(*errs)
	var call toolCall
	if v, present := m.get("id"); !present {
		errs.add("missing", at(loc, "id")...)
	} else {
		call.id, _ = stringField(errs, at(loc, "id"), v, true, 1, 128, callIDShape)
	}
	if v, present := m.get("type"); !present {
		errs.add("missing", at(loc, "type")...)
	} else if s, ok := v.(string); !ok || s != "function" {
		errs.add("literal_error", at(loc, "type")...)
	}
	if v, present := m.get("function"); !present {
		errs.add("missing", at(loc, "function")...)
	} else if f, ok := v.(*omap); !ok {
		errs.add("model_attributes_type", at(loc, "function")...)
	} else {
		fl := at(loc, "function")
		inner := len(*errs)
		if n, present := f.get("name"); !present {
			errs.add("missing", at(fl, "name")...)
		} else {
			call.name, _ = stringField(errs, at(fl, "name"), n, false, 1, 100, functionNameShape)
		}
		if a, present := f.get("arguments"); !present {
			errs.add("missing", at(fl, "arguments")...)
		} else {
			call.arguments, _ = stringField(errs, at(fl, "arguments"), a, false, 2, 65536, nil)
		}
		forbidExtra(errs, fl, f, "name", "arguments")
		if len(*errs) == inner && !jsonObjectText(call.arguments) {
			errs.add(valueFailure("Tool arguments must be a bounded JSON object"), fl...)
		}
	}
	forbidExtra(errs, loc, m, "id", "type", "function")
	return call, len(*errs) == before
}

func parseMessage(errs *validationErrors, loc []any, raw any) (chatMessage, bool) {
	m, ok := raw.(*omap)
	if !ok {
		errs.add("model_attributes_type", loc...)
		return chatMessage{}, false
	}
	before := len(*errs)
	var msg chatMessage
	if v, present := m.get("role"); !present {
		errs.add("missing", at(loc, "role")...)
	} else if s, ok := v.(string); !ok || s != "system" && s != "user" && s != "assistant" && s != "tool" {
		errs.add("literal_error", at(loc, "role")...)
	} else {
		msg.role = s
	}
	if v, present := m.get("content"); present && v != nil {
		if s, ok := stringField(errs, at(loc, "content"), v, false, 0, 128000, nil); ok {
			msg.content = &s
		}
	}
	if v, present := m.get("tool_calls"); present && v != nil {
		list, ok := v.([]any)
		switch {
		case !ok:
			errs.add("list_type", at(loc, "tool_calls")...)
		default:
			for i, item := range list {
				if call, ok := parseToolCall(errs, at(loc, "tool_calls", i), item); ok {
					msg.toolCalls = append(msg.toolCalls, call)
				}
			}
			if len(list) < 1 {
				errs.add("too_short", at(loc, "tool_calls")...)
			} else if len(list) > 1 {
				errs.add("too_long", at(loc, "tool_calls")...)
			}
		}
	}
	if v, present := m.get("tool_call_id"); present && v != nil {
		if s, ok := stringField(errs, at(loc, "tool_call_id"), v, false, 1, 128, callIDShape); ok {
			msg.toolCallID = &s
		}
	}
	forbidExtra(errs, loc, m, "role", "content", "tool_calls", "tool_call_id")
	if len(*errs) != before {
		return msg, false
	}
	switch {
	case msg.toolCalls != nil && msg.role != "assistant":
		errs.add(valueFailure("Only assistant messages can request a tool"), loc...)
	case msg.role == "tool" && (msg.toolCallID == nil || msg.content == nil):
		errs.add(valueFailure("Tool results require their call ID and text content"), loc...)
	case msg.role != "tool" && msg.toolCallID != nil:
		errs.add(valueFailure("Only tool results can carry a call ID"), loc...)
	case msg.role != "tool" && len(msg.toolCalls) == 0 && (msg.content == nil || *msg.content == ""):
		errs.add(valueFailure("A message needs content or an assistant tool call"), loc...)
	default:
		return msg, true
	}
	return msg, false
}

func parseTool(errs *validationErrors, loc []any, raw any) (toolDefinition, bool) {
	m, ok := raw.(*omap)
	if !ok {
		errs.add("model_attributes_type", loc...)
		return toolDefinition{}, false
	}
	before := len(*errs)
	var tool toolDefinition
	if v, present := m.get("type"); present {
		if s, ok := v.(string); !ok || s != "function" {
			errs.add("literal_error", at(loc, "type")...)
		}
	}
	if v, present := m.get("function"); !present {
		errs.add("missing", at(loc, "function")...)
	} else if f, ok := v.(*omap); !ok {
		errs.add("model_attributes_type", at(loc, "function")...)
	} else {
		fl := at(loc, "function")
		inner := len(*errs)
		if n, present := f.get("name"); !present {
			errs.add("missing", at(fl, "name")...)
		} else {
			tool.name, _ = stringField(errs, at(fl, "name"), n, true, 1, 100, functionNameShape)
		}
		if d, present := f.get("description"); !present {
			errs.add("missing", at(fl, "description")...)
		} else {
			tool.description, _ = stringField(errs, at(fl, "description"), d, true, 1, 2000, nil)
		}
		if p, present := f.get("parameters"); !present {
			errs.add("missing", at(fl, "parameters")...)
		} else if pm, ok := p.(*omap); !ok {
			errs.add("dict_type", at(fl, "parameters")...)
		} else {
			tool.parameters = pm
		}
		forbidExtra(errs, fl, f, "name", "description", "parameters")
		if len(*errs) == inner {
			if t, _ := tool.parameters.get("type"); t != "object" {
				errs.add(valueFailure("Function parameters must describe an object"), fl...)
			} else if hasNonFinite(tool.parameters) {
				// json.dumps(allow_nan=False) raises inside the validator.
				errs.add(valueFailure("Out of range float values are not JSON compliant"), fl...)
			} else if len(pyDumps(tool.parameters)) > 16000 {
				errs.add(valueFailure("Tool schema exceeds limit"), fl...)
			}
		}
	}
	forbidExtra(errs, loc, m, "type", "function")
	return tool, len(*errs) == before
}

func (c *chatRequest) pyWireMessages() []any {
	out := make([]any, len(c.messages))
	for i, m := range c.messages {
		out[i] = m.wire()
	}
	return out
}

// wire is ChatMessage.wire: model_dump(exclude_none=True), plus an explicit
// null content for an assistant that only calls a tool.
func (m chatMessage) wire() *omap {
	out := newOmap()
	out.set("role", m.role)
	if m.content != nil {
		out.set("content", *m.content)
	}
	if len(m.toolCalls) > 0 {
		out.set("tool_calls", m.callList())
	}
	if m.toolCallID != nil {
		out.set("tool_call_id", *m.toolCallID)
	}
	if m.role == "assistant" && m.content == nil {
		out.set("content", nil)
	}
	return out
}

func (m chatMessage) callList() []any {
	list := make([]any, len(m.toolCalls))
	for i, c := range m.toolCalls {
		list[i] = c.dump()
	}
	return list
}

func (c toolCall) dump() *omap {
	fn := newOmap()
	fn.set("name", c.name)
	fn.set("arguments", c.arguments)
	out := newOmap()
	out.set("id", c.id)
	out.set("type", "function")
	out.set("function", fn)
	return out
}

func (t toolDefinition) dump() *omap {
	fn := newOmap()
	fn.set("name", t.name)
	fn.set("description", t.description)
	fn.set("parameters", t.parameters)
	out := newOmap()
	out.set("type", "function")
	out.set("function", fn)
	return out
}

// inputCharacters counts prompt text, tool arguments and IDs and tool schemas
// against one limit, the way ChatRequest.input_characters does.
func (c *chatRequest) inputCharacters() int {
	total := 0
	for _, m := range c.messages {
		if m.content != nil {
			total += utf8.RuneCountInString(*m.content)
		}
		if len(m.toolCalls) > 0 {
			total += len(pyDumps(m.callList()))
		}
		if m.toolCallID != nil {
			total += utf8.RuneCountInString(*m.toolCallID)
		}
	}
	if len(c.tools) > 0 {
		list := make([]any, len(c.tools))
		for i, t := range c.tools {
			list[i] = t.dump()
		}
		total += len(pyDumps(list))
	}
	return total
}

// parseChatRequest validates a decoded body. Field errors come first and in
// field order; the cross-field rules run only when every field is valid.
func parseChatRequest(body any) (*chatRequest, validationErrors) {
	var errs validationErrors
	m, ok := body.(*omap)
	if !ok {
		errs.add("model_attributes_type")
		return nil, errs
	}
	req := &chatRequest{}
	if v, present := m.get("model"); !present {
		errs.add("missing", "model")
	} else {
		req.model, _ = stringField(&errs, []any{"model"}, v, true, 0, math.MaxInt, nameShape)
	}
	if v, present := m.get("messages"); !present {
		errs.add("missing", "messages")
	} else if list, ok := v.([]any); !ok {
		errs.add("list_type", "messages")
	} else {
		for i, item := range list {
			if msg, ok := parseMessage(&errs, []any{"messages", i}, item); ok {
				req.messages = append(req.messages, msg)
			}
		}
		if len(list) < 1 {
			errs.add("too_short", "messages")
		} else if len(list) > 20 {
			errs.add("too_long", "messages")
		}
	}
	if v, present := m.get("max_tokens"); present && v != nil {
		if f, ok := v.(pyFloat); ok && (math.IsInf(float64(f), 0) || math.IsNaN(float64(f))) {
			errs.add("finite_number", "max_tokens")
		} else if holder := (object{}); true {
			holder["max_tokens"], _ = numberAsJSON(v)
			if n, ok := intField(&errs, holder, "max_tokens", false, false, 1, 8192, 0); ok {
				req.maxTokens, req.hasMaxTokens = int(n), true
			}
		}
	}
	if v, present := m.get("stream"); present {
		if b, ok := v.(bool); ok {
			req.stream = b
		} else {
			errs.add("bool_type", "stream")
		}
	}
	if v, present := m.get("stream_options"); present && v != nil {
		if o, ok := v.(*omap); !ok {
			errs.add("model_attributes_type", "stream_options")
		} else {
			before := len(errs)
			if u, present := o.get("include_usage"); present {
				if b, ok := u.(bool); ok {
					req.includeUsage = b
				} else {
					errs.add("bool_type", "stream_options", "include_usage")
				}
			}
			forbidExtra(&errs, []any{"stream_options"}, o, "include_usage")
			req.hasStreamOptions = len(errs) == before
		}
	}
	if v, present := m.get("tools"); present && v != nil {
		if list, ok := v.([]any); !ok {
			errs.add("list_type", "tools")
		} else {
			for i, item := range list {
				if tool, ok := parseTool(&errs, []any{"tools", i}, item); ok {
					req.tools = append(req.tools, tool)
				}
			}
			if len(list) < 1 {
				errs.add("too_short", "tools")
			} else if len(list) > 16 {
				errs.add("too_long", "tools")
			}
		}
	}
	if v, present := m.get("tool_choice"); present && v != nil {
		if s, ok := v.(string); ok && s == "auto" {
			req.toolChoice = true
		} else {
			errs.add("literal_error", "tool_choice")
		}
	}
	if v, present := m.get("parallel_tool_calls"); present && v != nil {
		if b, ok := v.(bool); ok && !b {
			req.parallelToolCalls = true
		} else {
			errs.add("literal_error", "parallel_tool_calls")
		}
	}
	forbidExtra(&errs, nil, m, "model", "messages", "max_tokens", "stream", "stream_options", "tools", "tool_choice", "parallel_tool_calls")
	if len(errs) > 0 {
		return nil, errs
	}
	if msg := req.conversationFault(m); msg != "" {
		errs.add(valueFailure(msg))
		return nil, errs
	}
	return req, nil
}

// conversationFault is ChatRequest.bounded_conversation, first failure only.
func (c *chatRequest) conversationFault(m *omap) string {
	if c.hasStreamOptionsKey(m) && !c.stream {
		return "Stream options require streaming"
	}
	usesTools := false
	for _, msg := range c.messages {
		usesTools = usesTools || len(msg.toolCalls) > 0 || msg.role == "tool"
	}
	if c.stream && (len(c.tools) > 0 || usesTools) {
		return "Streaming accepts text conversations; use non-streaming for tools"
	}
	if c.inputCharacters() > 128000 {
		return "Start a new conversation or shorten the messages and tools"
	}
	for _, msg := range c.messages[1:] {
		if msg.role == "system" {
			return "Put system instructions first"
		}
	}
	names := map[string]bool{}
	for _, t := range c.tools {
		names[t.name] = true
	}
	if len(names) != len(c.tools) {
		return "Tool names must be distinct"
	}
	if len(names) == 0 && (c.toolChoice || c.parallelToolCalls) {
		return "Tool options require tool definitions"
	}
	pending, seen := "", map[string]bool{}
	for _, msg := range c.messages {
		if pending != "" && msg.role != "tool" {
			return "Return the pending tool result before continuing"
		}
		if msg.role == "tool" {
			if pending == "" || *msg.toolCallID != pending {
				return "Tool result does not match a pending call"
			}
			pending = ""
		}
		if len(msg.toolCalls) > 0 {
			call := msg.toolCalls[0]
			if !names[call.name] || seen[call.id] {
				return "Tool call is undeclared or its ID was already used"
			}
			pending = call.id
			seen[pending] = true
		}
	}
	if pending != "" || c.messages[len(c.messages)-1].role != "user" && c.messages[len(c.messages)-1].role != "tool" {
		return "End with a user message or the matching tool result"
	}
	return ""
}

func (c *chatRequest) hasStreamOptionsKey(m *omap) bool {
	v, present := m.get("stream_options")
	return present && v != nil
}

// hasNonFinite reports whether a parsed value holds NaN or an infinity.
func hasNonFinite(v any) bool {
	switch t := v.(type) {
	case pyFloat:
		return math.IsInf(float64(t), 0) || math.IsNaN(float64(t))
	case *omap:
		for _, k := range t.keys {
			if hasNonFinite(t.vals[k]) {
				return true
			}
		}
	case []any:
		for _, e := range t {
			if hasNonFinite(e) {
				return true
			}
		}
	}
	return false
}
