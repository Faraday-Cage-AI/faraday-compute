package main

import (
	"regexp"
	"sort"
	"unicode/utf8"
)

// learning_models.py request models. Each parser returns the normalized body
// (stripped strings, defaults filled in) or the errors Pydantic would raise, in
// its order: fields in declaration order, unsupported fields, then whole-model
// rules.

func init() {
	for _, m := range []string{
		"Scope keys must be lowercase identifiers",
		"Scope values must be explicit, bounded, nonempty strings",
		"A correction must change the original answer",
	} {
		safeMessages[m] = true
	}
}

var scopeKey = regexp.MustCompile(`^[a-z][a-z0-9_]{0,63}$`)

// scopeField is Scoped.scope: dict[str, str] of 1 to 20 entries plus the
// bounded_scope validator.
func scopeField(errs *validationErrors, body object) object {
	raw, present := body["scope"]
	if !present {
		errs.add("missing", "scope")
		return nil
	}
	m, ok := raw.(object)
	if !ok {
		errs.add("dict_type", "scope")
		return nil
	}
	if len(m) > 20 {
		errs.add("too_long", "scope")
		return nil
	}
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	out := object{}
	bad := false
	for _, k := range keys {
		s, ok := m[k].(string)
		if !ok {
			errs.add("string_type", "scope", k)
			bad = true
			continue
		}
		out[pyStrip(k)] = pyStrip(s)
	}
	if bad {
		return nil
	}
	if len(m) < 1 {
		errs.add("too_short", "scope")
		return nil
	}
	for _, k := range sortedObjectKeys(out) {
		v := str(out[k])
		if !scopeKey.MatchString(k) {
			errs.add(valueFailure("Scope keys must be lowercase identifiers"), "scope")
			return nil
		}
		if v == "" || utf8.RuneCountInString(v) > 160 || v == "*" {
			errs.add(valueFailure("Scope values must be explicit, bounded, nonempty strings"), "scope")
			return nil
		}
	}
	return out
}

func requiredText(errs *validationErrors, body, out object, field string, min, max int, pattern *regexp.Regexp) {
	if s, ok := text(errs, body, field, true, min, max, pattern); ok {
		out[field] = s
	}
}

func parseLearningCorrection(body object) (object, validationErrors) {
	var errs validationErrors
	out := object{}
	if scope := scopeField(&errs, body); scope != nil {
		out["scope"] = scope
	}
	requiredText(&errs, body, out, "workflow", 0, 1<<30, nameShape)
	requiredText(&errs, body, out, "lesson_key", 0, 1<<30, nameShape)
	for _, field := range []string{"input", "original_output", "corrected_output", "lesson", "reason"} {
		requiredText(&errs, body, out, field, 1, 32000, nil)
	}
	requiredText(&errs, body, out, "source_ref", 1, 1000, nil)
	requiredText(&errs, body, out, "submitted_by", 1, 160, nil)
	extras(&errs, body, "scope", "workflow", "lesson_key", "input", "original_output", "corrected_output",
		"lesson", "reason", "source_ref", "submitted_by")
	if len(errs) == 0 && out["original_output"] == out["corrected_output"] {
		errs.add(valueFailure("A correction must change the original answer"))
	}
	return out, errs
}

func parseCorrectionReview(body object) (object, validationErrors) {
	var errs validationErrors
	out := object{"decision": "approve", "note": ""}
	requiredText(&errs, body, out, "digest", 0, 1<<30, digestPattern)
	requiredText(&errs, body, out, "reviewer", 1, 160, nil)
	if decision, ok := literal(&errs, body, "decision", false, "approve", "reject"); ok {
		out["decision"] = decision
	}
	if note, ok := text(&errs, body, "note", false, 0, 2000, nil); ok {
		out["note"] = note
	}
	extras(&errs, body, "digest", "reviewer", "decision", "note")
	return out, errs
}

func parseLearningActivation(body object) (object, validationErrors) {
	var errs validationErrors
	out := object{}
	requiredText(&errs, body, out, "digest", 0, 1<<30, digestPattern)
	requiredText(&errs, body, out, "report_id", 0, 1<<30, nil)
	requiredText(&errs, body, out, "reviewer", 1, 160, nil)
	extras(&errs, body, "digest", "report_id", "reviewer")
	return out, errs
}

func parseLearningDeactivation(body object) (object, validationErrors) {
	var errs validationErrors
	out := object{}
	requiredText(&errs, body, out, "digest", 0, 1<<30, digestPattern)
	requiredText(&errs, body, out, "reviewer", 1, 160, nil)
	requiredText(&errs, body, out, "reason", 1, 32000, nil)
	extras(&errs, body, "digest", "reviewer", "reason")
	return out, errs
}

func parseLearningContext(body object) (object, validationErrors) {
	var errs validationErrors
	out := object{}
	if scope := scopeField(&errs, body); scope != nil {
		out["scope"] = scope
	}
	requiredText(&errs, body, out, "name", 0, 1<<30, nameShape)
	requiredText(&errs, body, out, "workflow", 0, 1<<30, nameShape)
	extras(&errs, body, "scope", "name", "workflow")
	return out, errs
}
