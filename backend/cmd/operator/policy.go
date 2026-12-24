package main

import (
	"encoding/json"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

var policyName = regexp.MustCompile(`^[a-z][a-z0-9-]{0,62}$`)
var policyHash = regexp.MustCompile(`^[a-f0-9]{64}$`)
var grantEmail = regexp.MustCompile(`^[a-zA-Z0-9_+.'-]+@[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$`)
var secretValue = regexp.MustCompile(`\bfc[ti]_[a-f0-9]{32}\.[A-Za-z0-9_-]{43}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b|\b(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AKIA[A-Z0-9]{16})\b|(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+|(?:password|passwd|api[_-]?key|secret|access[_-]?token)["']?\s*[=:]\s*["']?[^\s,;}]+`)

// Match the Python contract’s whitespace normalization before validation and hashing.
func trimPolicy(v any) any {
	switch x := v.(type) {
	case string:
		return strings.TrimSpace(x)
	case object:
		for key, value := range x {
			x[key] = trimPolicy(value)
		}
	case []any:
		for i, value := range x {
			x[i] = trimPolicy(value)
		}
	}
	return v
}

func safeValues(v any) bool {
	switch x := v.(type) {
	case string:
		return !secretValue.MatchString(x)
	case object:
		for _, value := range x {
			if !safeValues(value) {
				return false
			}
		}
	case []any:
		for _, value := range x {
			if !safeValues(value) {
				return false
			}
		}
	}
	return true
}

func str(v any) string { s, _ := v.(string); return s }

func obj(v any) object { o, _ := v.(object); return o }

func validText(v any, n int) bool { return str(v) != "" && utf8.RuneCountInString(str(v)) <= n }

func number(v any) int { n, _ := v.(json.Number); i, _ := strconv.Atoi(string(n)); return i }

func bound(o object, k string, def, limit int) bool {
	if _, ok := o[k]; !ok && def != 0 {
		o[k] = json.Number(strconv.Itoa(def))
	}
	n := number(o[k])
	return n >= 1 && n <= limit
}

func choices(o object, key string, limit int, allowed ...string) bool {
	values, _ := o[key].([]any)
	if len(values) == 0 || len(values) > limit {
		return false
	}
	list := []string{}
	for _, v := range values {
		s := str(v)
		if !validText(v, 160) || s == "*" || slices.Contains(list, s) || len(allowed) > 0 && !slices.Contains(allowed, s) {
			return false
		}
		list = append(list, s)
	}
	slices.Sort(list)
	o[key] = list
	return true
}

func tracePolicy(spec object, tenant string) bool {
	c := obj(spec["capture"])
	if !bound(spec, "max_records", 1000, 10000) ||
		!bound(spec, "records_per_minute", 60, 1000) ||
		len(spec) != 6 ||
		!policyName.MatchString(str(c["project"])) ||
		!policyName.MatchString(str(c["workflow"])) ||
		!validText(c["source_ref"], 1000) {
		return false
	}
	if _, ok := c["source_kind"]; !ok {
		c["source_kind"] = "application"
	}
	if !slices.Contains([]string{"application", "erp", "code", "inference"}, str(c["source_kind"])) || !slices.Contains([]string{"synthetic", "customer"}, str(c["evidence_kind"])) {
		return false
	}
	for _, k := range []string{"code_revision", "model", "release", "consent"} {
		if _, present := c[k]; !present {
			c[k] = nil
		}
	}
	if len(c) != 9 ||
		c["code_revision"] != nil && !validText(c["code_revision"], 160) ||
		c["model"] != nil && !validText(c["model"], 200) ||
		c["release"] != nil && !policyName.MatchString(str(c["release"])) {
		return false
	}
	if c["consent"] == nil {
		return true
	}
	consent := obj(c["consent"])
	policy := obj(consent["policy"])
	return len(consent) == 4 &&
		validText(consent["redaction_ref"], 1000) &&
		bound(consent, "retention_days", 0, 30) &&
		choices(consent, "fields", 4, "input", "output", "calls", "outcomes") &&
		len(policy) == 6 &&
		str(policy["tenant"]) == tenant &&
		policyName.MatchString(tenant) &&
		str(policy["project"]) == str(c["project"]) &&
		validText(policy["rights_ref"], 1000) &&
		validText(policy["approved_by"], 160) &&
		choices(policy, "principals", 100) &&
		choices(policy, "allowed_uses", 3, "reference", "training", "evaluation")
}

var decimalUSD = regexp.MustCompile(`^[0-9]{1,10}(\.[0-9]{1,6})?$`)

func micros(v any) int64 {
	s := str(v)
	if n, ok := v.(json.Number); ok {
		s = n.String()
	}
	if !decimalUSD.MatchString(s) {
		return -1
	}
	whole, fraction, _ := strings.Cut(s, ".")
	n, _ := strconv.ParseInt(whole+(fraction + "000000")[:6], 10, 64)
	return n
}

func inferencePolicy(spec object) bool {
	if !policyName.MatchString(str(spec["project"])) ||
		!validText(spec["approval_ref"], 500) ||
		!bound(spec, "max_requests", 20, 10000) ||
		!bound(spec, "requests_per_minute", 10, 1000) ||
		!bound(spec, "max_concurrency", 1, 32) ||
		!bound(spec, "max_input_chars", 16000, 128000) ||
		!bound(spec, "max_output_tokens", 512, 8192) ||
		len(spec) != 12 {
		return false
	}
	if n, ok := spec["max_usd"].(json.Number); ok {
		spec["max_usd"] = n.String()
	}
	if amount := micros(spec["max_usd"]); amount <= 0 || amount > 1_000_000_000_000 {
		return false
	}
	models, _ := spec["models"].([]any)
	seen := map[string]bool{}
	for _, value := range models {
		m := obj(value)
		name := str(m["endpoint"])
		if len(m) != 3 || seen[name] || !policyName.MatchString(name) || !policyHash.MatchString(str(m["digest"])) || !policyHash.MatchString(str(m["budget_digest"])) {
			return false
		}
		seen[name] = true
	}
	return len(models) > 0 && len(models) <= 8
}
