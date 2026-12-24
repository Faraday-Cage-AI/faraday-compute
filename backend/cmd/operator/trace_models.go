package main

import (
	"math"
	"math/big"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// Port of trace_models.py's TraceCapture and TraceOutcome. Pydantic reports
// each failure with the same fixed message, so only acceptance must match.

var (
	namePattern    = regexp.MustCompile(`^[a-z][a-z0-9-]{0,62}$`)
	toolPattern    = regexp.MustCompile(`^[a-zA-Z][a-zA-Z0-9_.-]{0,99}$`)
	traceIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)
	spanIDPattern  = regexp.MustCompile(`^[0-9a-f]{16}$`)
	underscoreInt  = regexp.MustCompile(`^[+-]?[0-9]+(_[0-9]+)*$`)
	hyphenated     = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)
	simpleUUID     = regexp.MustCompile(`^[0-9a-fA-F]{32}$`)
	timePattern    = regexp.MustCompile(`^([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:[.,]([0-9]+))?)?([Zz]|[+-][0-9]{2}(?::?[0-9]{2})?)$`)
)

type validator struct{ bad bool }

func (v *validator) fail() { v.bad = true }

// fields returns m if value is an object whose keys are all allowed.
func (v *validator) object(value any, allowed ...string) *omap {
	m, ok := value.(*omap)
	if !ok {
		v.fail()
		return newOmap()
	}
	for _, key := range m.keys {
		if !slices.Contains(allowed, key) {
			v.fail()
		}
	}
	return m
}

// field reports whether the key is present. An absent optional field is its default.
func (v *validator) field(m *omap, key string, required bool) (any, bool) {
	value, ok := m.get(key)
	if !ok && required {
		v.fail()
	}
	return value, ok
}

// text reads a stripped string of rune length min..max, optionally nullable.
func (v *validator) text(value any, min, max int, pattern *regexp.Regexp) string {
	s, ok := value.(string)
	if !ok {
		v.fail()
		return ""
	}
	s = pyStrip(s)
	if n := utf8.RuneCountInString(s); n < min || n > max || pattern != nil && !pattern.MatchString(s) {
		v.fail()
	}
	return s
}

func (v *validator) optText(value any, min, max int, pattern *regexp.Regexp) any {
	if value == nil {
		return nil
	}
	return v.text(value, min, max, pattern)
}

func (v *validator) literal(value any, options ...string) string {
	s, ok := value.(string)
	if !ok || !slices.Contains(options, s) {
		v.fail()
	}
	return s
}

// integer accepts what pydantic's lax int does for JSON-derived Python values.
func (v *validator) integer(value any, min, max int64) int64 {
	var n *big.Int
	switch t := value.(type) {
	case bool:
		n = big.NewInt(0)
		if t {
			n = big.NewInt(1)
		}
	case pyInt:
		n = t.n
	case pyFloat:
		f := float64(t)
		if f != math.Trunc(f) || math.Abs(f) > 1e18 {
			v.fail()
			return 0
		}
		n = big.NewInt(int64(f))
	case string:
		s := pyStrip(t)
		if underscoreInt.MatchString(s) {
			n, _ = new(big.Int).SetString(strings.ReplaceAll(s, "_", ""), 10)
		} else if whole, frac, ok := strings.Cut(s, "."); ok && underscoreInt.MatchString(whole) && strings.Trim(frac, "0") == "" {
			n, _ = new(big.Int).SetString(strings.ReplaceAll(whole, "_", ""), 10)
		}
	}
	if n == nil || !n.IsInt64() || n.Int64() < min || n.Int64() > max {
		v.fail()
		return 0
	}
	return n.Int64()
}

func (v *validator) optInteger(value any, min, max int64) any {
	if value == nil {
		return nil
	}
	return int(v.integer(value, min, max))
}

func (v *validator) strictBool(value any) bool {
	b, ok := value.(bool)
	if !ok {
		v.fail()
	}
	return b
}

// uuid accepts pydantic's text forms and returns the lowercase hyphenated form.
func (v *validator) uuid(value any) string {
	s, ok := value.(string)
	if ok {
		s = strings.TrimPrefix(s, "urn:uuid:")
		if strings.HasPrefix(s, "{") && strings.HasSuffix(s, "}") && len(s) > 2 {
			s = s[1 : len(s)-1]
		}
		if hyphenated.MatchString(s) || simpleUUID.MatchString(s) {
			if len(s) == 32 {
				s = s[:8] + "-" + s[8:12] + "-" + s[12:16] + "-" + s[16:20] + "-" + s[20:]
			}
			return strings.ToLower(s)
		}
	}
	v.fail()
	return ""
}

func (v *validator) optUUID(value any) any {
	if value == nil {
		return nil
	}
	return v.uuid(value)
}

// aware parses an AwareDatetime and returns it in UTC.
func (v *validator) aware(value any) time.Time {
	var t time.Time
	switch n := value.(type) {
	case pyInt:
		f, _ := new(big.Float).SetInt(n.n).Float64()
		t = unixTime(f)
	case pyFloat:
		t = unixTime(float64(n))
	case string:
		s := n // pydantic does not trim datetime text
		if f, err := strconv.ParseFloat(s, 64); err == nil && decimalText.MatchString(s) && !math.IsInf(f, 0) {
			t = unixTime(f)
		} else if m := timePattern.FindStringSubmatch(s); m != nil {
			t = parseTime(m)
		}
	}
	if t.IsZero() {
		v.fail()
	}
	return t.UTC()
}

var decimalText = regexp.MustCompile(`^[+-]?[0-9]+(\.[0-9]+)?$`)

func unixTime(f float64) time.Time {
	if math.IsNaN(f) || math.Abs(f) > 1e14 {
		return time.Time{}
	}
	if math.Abs(f) > 2e10 {
		f /= 1000 // milliseconds
	}
	sec := math.Floor(f)
	return time.Unix(int64(sec), int64(math.Round((f-sec)*1e6))*1000).UTC()
}

func parseTime(m []string) time.Time {
	num := func(s string) int { n, _ := strconv.Atoi(s); return n }
	nanos := 0
	if frac := m[7]; frac != "" {
		frac = (frac + "000000")[:6] // microsecond precision, extra digits are dropped
		nanos = num(frac) * 1000
	}
	offset := 0
	if z := m[8]; z != "Z" && z != "z" {
		digits := strings.ReplaceAll(z[1:], ":", "")
		offset = num(digits[:2]) * 3600
		if len(digits) == 4 {
			offset += num(digits[2:]) * 60
		}
		if z[0] == '-' {
			offset = -offset
		}
	}
	year, month, day, hour, minute, second := num(m[1]), num(m[2]), num(m[3]), num(m[4]), num(m[5]), num(m[6])
	if month < 1 || month > 12 || day < 1 || hour > 23 || minute > 59 || second > 59 {
		return time.Time{}
	}
	if day > time.Date(year, time.Month(month)+1, 0, 0, 0, 0, 0, time.UTC).Day() {
		return time.Time{}
	}
	return time.Date(year, time.Month(month), day, hour, minute, second, nanos, time.FixedZone("", offset))
}

// isoZ matches pydantic's JSON form of a UTC datetime.
func isoZ(t time.Time) string {
	if t.Nanosecond() == 0 {
		return t.Format("2006-01-02T15:04:05Z")
	}
	return t.Format("2006-01-02T15:04:05.000000Z")
}

type traceContext struct{ trace, span, parent string }

type capture struct {
	body                                      *omap
	project, workflow, evidenceKind, source   string
	sourceKind                                string
	traceID                                   string
	consent                                   *omap
	policyTenant                              string
	context                                   *traceContext
	hasContent                                bool
	clientRedactions                          int
	codeRevision, model, release, operationID any
}

func (v *validator) policy(value any) (*omap, string, string) {
	m := v.object(value, "tenant", "project", "principals", "allowed_uses", "rights_ref", "approved_by")
	out := newOmap()
	tenantValue, _ := v.field(m, "tenant", true)
	tenant := v.text(tenantValue, 1, 63, namePattern)
	projectValue, _ := v.field(m, "project", true)
	project := v.text(projectValue, 1, 63, namePattern)
	out.set("tenant", tenant)
	out.set("project", project)

	rawPrincipals, _ := v.field(m, "principals", true)
	list, ok := rawPrincipals.([]any)
	if !ok || len(list) < 1 || len(list) > 100 {
		v.fail()
	}
	principals := []string{}
	for _, item := range list {
		principals = append(principals, v.text(item, 1, 160, nil))
	}
	if slices.Contains(principals, "*") || len(slices.Compact(sortedCopy(principals))) != len(principals) {
		v.fail()
	}
	rawUses, _ := v.field(m, "allowed_uses", true)
	uses := []string{}
	usesList, ok := rawUses.([]any)
	if !ok || len(usesList) < 1 {
		v.fail()
	}
	for _, item := range usesList {
		uses = append(uses, v.literal(item, "reference", "training", "evaluation"))
	}
	if len(slices.Compact(sortedCopy(uses))) != len(uses) {
		v.fail()
	}
	out.set("principals", toAny(sortedCopy(principals)))
	out.set("allowed_uses", toAny(sortedCopy(uses)))
	rights, _ := v.field(m, "rights_ref", true)
	out.set("rights_ref", v.text(rights, 1, 1000, nil))
	approved, _ := v.field(m, "approved_by", true)
	out.set("approved_by", v.text(approved, 1, 160, nil))
	return out, tenant, project
}

func sortedCopy(in []string) []string {
	out := slices.Clone(in)
	slices.Sort(out)
	return out
}

func toAny(in []string) []any {
	out := make([]any, len(in))
	for i, s := range in {
		out[i] = s
	}
	return out
}

func (v *validator) consent(value any, project string) (*omap, string) {
	m := v.object(value, "policy", "fields", "retention_days", "redaction_ref")
	out := newOmap()
	rawPolicy, _ := v.field(m, "policy", true)
	policy, tenant, policyProject := v.policy(rawPolicy)
	out.set("policy", policy)
	rawFields, _ := v.field(m, "fields", true)
	list, ok := rawFields.([]any)
	if !ok || len(list) < 1 || len(list) > 4 {
		v.fail()
	}
	fields := []string{}
	for _, item := range list {
		fields = append(fields, v.literal(item, "input", "output", "calls", "outcomes"))
	}
	if len(slices.Compact(sortedCopy(fields))) != len(fields) {
		v.fail()
	}
	out.set("fields", toAny(sortedCopy(fields)))
	days, _ := v.field(m, "retention_days", true)
	out.set("retention_days", int(v.integer(days, 1, 30)))
	ref, _ := v.field(m, "redaction_ref", true)
	out.set("redaction_ref", v.text(ref, 1, 1000, nil))
	if policyProject != project {
		v.fail()
	}
	return out, tenant
}

// jsonValue validates a JsonValue and returns it with every string stripped,
// as pydantic applies str_strip_whitespace inside JSON values too (keys included).
func (v *validator) jsonValue(value any, depth int) any {
	if depth > 150 {
		v.fail()
		return nil
	}
	switch t := value.(type) {
	case string:
		return pyStrip(t)
	case *omap:
		out := newOmap()
		for _, k := range t.keys {
			out.set(pyStrip(k), v.jsonValue(t.vals[k], depth+1))
		}
		return out
	case []any:
		out := make([]any, len(t))
		for i, item := range t {
			out[i] = v.jsonValue(item, depth+1)
		}
		return out
	}
	return value
}

func (v *validator) content(value any) (*omap, []string) {
	m := v.object(value, "input", "output", "calls")
	out := newOmap()
	var selected []string
	for _, key := range []string{"input", "output"} {
		raw, ok := m.get(key)
		if ok && raw != nil {
			out.set(key, v.text(raw, 1, 16000, nil))
			selected = append(selected, key)
		} else {
			out.set(key, nil)
		}
	}
	raw, _ := m.get("calls")
	if raw == nil {
		out.set("calls", nil)
		return out, selected
	}
	selected = append(selected, "calls")
	list, ok := raw.([]any)
	if !ok || len(list) > 8 {
		v.fail()
	}
	calls := []any{}
	for _, item := range list {
		call := v.object(item, "name", "description", "arguments", "result")
		entry := newOmap()
		name, _ := v.field(call, "name", true)
		entry.set("name", v.text(name, 1, 100, toolPattern))
		description, _ := v.field(call, "description", true)
		entry.set("description", v.text(description, 1, 500, nil))
		arguments, _ := v.field(call, "arguments", true)
		if _, ok := arguments.(*omap); !ok {
			v.fail()
		}
		entry.set("arguments", v.jsonValue(arguments, 0))
		result, _ := v.field(call, "result", true)
		entry.set("result", v.jsonValue(result, 0))
		calls = append(calls, entry)
	}
	out.set("calls", calls)
	return out, selected
}

func (v *validator) context(value any) (*omap, *traceContext) {
	m := v.object(value, "trace_id", "span_id", "parent_span_id", "sampled")
	out := newOmap()
	c := &traceContext{}
	raw, _ := v.field(m, "trace_id", true)
	c.trace = v.text(raw, 32, 32, traceIDPattern)
	raw, _ = v.field(m, "span_id", true)
	c.span = v.text(raw, 16, 16, spanIDPattern)
	var parent any
	if raw, ok := m.get("parent_span_id"); ok && raw != nil {
		c.parent = v.text(raw, 16, 16, spanIDPattern)
		parent = c.parent
	}
	sampled := true
	if raw, ok := m.get("sampled"); ok {
		sampled = v.strictBool(raw)
	}
	zero := func(s string) bool { return strings.Trim(s, "0") == "" }
	if zero(c.trace) || zero(c.span) || parent != nil && zero(c.parent) || c.parent == c.span && parent != nil {
		v.fail()
	}
	out.set("trace_id", c.trace)
	out.set("span_id", c.span)
	out.set("parent_span_id", parent)
	out.set("sampled", sampled)
	return out, c
}

// parseCapture validates a trace body and returns its model_dump(mode="json").
func parseCapture(value any) (*capture, bool) {
	v := &validator{}
	m := v.object(value, "project", "workflow", "evidence_kind", "source_kind", "source_ref", "code_revision", "model", "release", "consent",
		"trace_id", "request_id", "outcome", "duration_ms", "input_tokens", "output_tokens", "client_redactions", "content", "context", "operation")
	c := &capture{body: newOmap()}
	get := func(key string, required bool) any { raw, _ := v.field(m, key, required); return raw }
	dump := func(key string, value any) { c.body.set(key, value) }

	c.project = v.text(get("project", true), 1, 63, namePattern)
	c.workflow = v.text(get("workflow", true), 1, 63, namePattern)
	c.evidenceKind = v.literal(get("evidence_kind", true), "synthetic", "customer")
	c.sourceKind = "application"
	if raw, ok := m.get("source_kind"); ok {
		c.sourceKind = v.literal(raw, "application", "erp", "code", "inference")
	}
	c.source = v.text(get("source_ref", true), 1, 1000, nil)
	dump("project", c.project)
	dump("workflow", c.workflow)
	dump("evidence_kind", c.evidenceKind)
	dump("source_kind", c.sourceKind)
	dump("source_ref", c.source)
	c.codeRevision = v.optText(get("code_revision", false), 1, 160, nil)
	c.model = v.optText(get("model", false), 1, 200, nil)
	c.release = v.optText(get("release", false), 1, 63, namePattern)
	dump("code_revision", c.codeRevision)
	dump("model", c.model)
	dump("release", c.release)
	var consent any
	if raw := get("consent", false); raw != nil {
		c.consent, c.policyTenant = v.consent(raw, c.project)
		consent = c.consent
	}
	dump("consent", consent)

	c.traceID = v.uuid(get("trace_id", true))
	dump("trace_id", c.traceID)
	dump("request_id", v.optUUID(get("request_id", false)))
	outcome := "completed"
	if raw, ok := m.get("outcome"); ok {
		outcome = v.literal(raw, "completed", "error", "interrupted")
	}
	dump("outcome", outcome)
	dump("duration_ms", v.optInteger(get("duration_ms", false), 0, 86_400_000))
	dump("input_tokens", v.optInteger(get("input_tokens", false), 0, 10_000_000))
	dump("output_tokens", v.optInteger(get("output_tokens", false), 0, 10_000_000))
	if raw, ok := m.get("client_redactions"); ok {
		c.clientRedactions = int(v.integer(raw, 0, 100_000))
	}
	dump("client_redactions", c.clientRedactions)

	var content any
	if raw := get("content", false); raw != nil {
		var selected []string
		var body *omap
		body, selected = v.content(raw)
		content, c.hasContent = body, true
		if c.consent == nil || len(selected) == 0 {
			v.fail()
		} else {
			allowed, _ := c.consent.get("fields")
			for _, field := range selected {
				if !slices.Contains(allowed.([]any), any(field)) {
					v.fail()
				}
			}
		}
	}
	dump("content", content)
	if raw := get("context", false); raw != nil {
		var dumped *omap
		dumped, c.context = v.context(raw)
		dump("context", dumped)
	}
	if raw := get("operation", false); raw != nil {
		dump("operation", v.text(raw, 1, 160, nil))
	}
	return c, !v.bad
}

type outcomeInput struct {
	body                 *omap
	id, project, traceID string
	signal, supersedes   string
	value                string
	clientRedactions     int
	hasSupersedes        bool
	observed             time.Time
	metadata             *omap // everything but the note
	note                 any
}

func parseOutcome(value any, now time.Time) (*outcomeInput, bool) {
	v := &validator{}
	m := v.object(value, "outcome_id", "project", "trace_id", "signal", "value", "basis", "observed_at", "evidence_ref", "note", "supersedes", "client_redactions")
	o := &outcomeInput{body: newOmap()}
	get := func(key string, required bool) any { raw, _ := v.field(m, key, required); return raw }
	o.id = v.uuid(get("outcome_id", true))
	o.project = v.text(get("project", true), 1, 63, namePattern)
	o.traceID = v.uuid(get("trace_id", true))
	o.signal = v.text(get("signal", true), 1, 63, namePattern)
	o.value = v.literal(get("value", true), "success", "failure", "inconclusive")
	basis := v.literal(get("basis", true), "system_record", "human_feedback", "model_judgment")
	o.observed = v.aware(get("observed_at", true))
	if o.observed.After(now.Add(5 * time.Minute)) {
		v.fail()
	}
	evidence := v.text(get("evidence_ref", true), 1, 1000, nil)
	o.note = v.optText(get("note", false), 1, 4000, nil)
	var supersedes any
	if raw := get("supersedes", false); raw != nil {
		o.supersedes, o.hasSupersedes = v.uuid(raw), true
		supersedes = o.supersedes
	}
	if raw, ok := m.get("client_redactions"); ok {
		o.clientRedactions = int(v.integer(raw, 0, 100_000))
	}
	o.body.set("outcome_id", o.id)
	o.body.set("project", o.project)
	o.body.set("trace_id", o.traceID)
	o.body.set("signal", o.signal)
	o.body.set("value", o.value)
	o.body.set("basis", basis)
	o.body.set("observed_at", isoZ(o.observed))
	o.body.set("evidence_ref", evidence)
	o.body.set("note", o.note)
	o.body.set("supersedes", supersedes)
	o.body.set("client_redactions", o.clientRedactions)
	return o, !v.bad
}
