package main

import (
	"encoding/json"
	"math"
	"math/big"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// Field readers for nested models. They report errors in pydantic's lax mode
// with a full location, so a body like {"models":[{"gpu_count":"x"}]} points at
// ["models", 0, "gpu_count"] the way FastAPI does.

func locAt(prefix []any, parts ...any) []any { return append(slices.Clone(prefix), parts...) }

func (v *validationErrors) fail(kind string, loc []any) { *v = append(*v, fieldError{loc, kind}) }

// strField is a str field with str_strip_whitespace, bounds and an optional pattern.
func strField(errs *validationErrors, loc []any, raw any, min, max int, pattern *regexp.Regexp) (string, bool) {
	s, ok := raw.(string)
	if !ok {
		errs.fail("string_type", loc)
		return "", false
	}
	s = pyStrip(s)
	switch n := utf8.RuneCountInString(s); {
	case n < min:
		errs.fail("string_too_short", loc)
		return "", false
	case n > max:
		errs.fail("string_too_long", loc)
		return "", false
	}
	if pattern != nil && !pattern.MatchString(s) {
		errs.fail("string_pattern_mismatch", loc)
		return "", false
	}
	return s, true
}

func literalField(errs *validationErrors, loc []any, raw any, allowed ...string) (string, bool) {
	s, ok := raw.(string)
	if !ok || !slices.Contains(allowed, s) {
		errs.fail("literal_error", loc)
		return "", false
	}
	return s, true
}

// laxFloat reads a JSON value as pydantic's float validator does: numbers,
// booleans and numeric text. An integer too large for a float is a type error.
func laxFloat(raw any) (float64, string) {
	switch t := raw.(type) {
	case json.Number:
		f, _ := strconv.ParseFloat(string(t), 64)
		if !strings.ContainsAny(string(t), ".eE") && math.IsInf(f, 0) {
			return 0, "float_type"
		}
		return f, ""
	case bool:
		if t {
			return 1, ""
		}
		return 0, ""
	case string:
		s := strings.TrimSpace(t)
		switch {
		case floatNames.MatchString(s):
			return math.NaN(), ""
		case floatSyntax.MatchString(s):
			f, _ := strconv.ParseFloat(strings.ReplaceAll(s, "_", ""), 64)
			return f, ""
		}
		return 0, "float_parsing"
	}
	return 0, "float_type"
}

type bounds struct {
	lo, hi float64
	exLow  bool // gt instead of ge
}

func floatField(errs *validationErrors, loc []any, raw any, b bounds) (float64, bool) {
	f, kind := laxFloat(raw)
	if kind != "" {
		errs.fail(kind, loc)
		return 0, false
	}
	switch {
	case math.IsNaN(f) || math.IsInf(f, 0):
		errs.fail("finite_number", loc)
	case f > b.hi:
		errs.fail("less_than_equal", loc)
	case b.exLow && f <= b.lo:
		errs.fail("greater_than", loc)
	case !b.exLow && f < b.lo:
		errs.fail("greater_than_equal", loc)
	default:
		return f, true
	}
	return 0, false
}

var intSyntax = regexp.MustCompile(`^[+-]?` + pyDigits + `$`)

// intField reads an int with ge/le bounds. Whole-number floats and numeric
// text are accepted, as in lax mode.
func wholeField(errs *validationErrors, loc []any, raw any, lo, hi int64) (int64, bool) {
	var n *big.Int
	switch t := raw.(type) {
	case json.Number:
		if !strings.ContainsAny(string(t), ".eE") {
			n, _ = new(big.Int).SetString(string(t), 10)
			break
		}
		f, _ := strconv.ParseFloat(string(t), 64)
		if math.IsNaN(f) || math.IsInf(f, 0) {
			errs.fail("finite_number", loc)
			return 0, false
		}
		if f != math.Trunc(f) {
			errs.fail("int_from_float", loc)
			return 0, false
		}
		n, _ = new(big.Float).SetFloat64(f).Int(nil)
	case bool:
		n = big.NewInt(0)
		if t {
			n = big.NewInt(1)
		}
	case string:
		s := strings.TrimSpace(t)
		if intSyntax.MatchString(s) {
			n, _ = new(big.Int).SetString(strings.ReplaceAll(s, "_", ""), 10)
			break
		}
		if floatSyntax.MatchString(s) {
			f, _ := strconv.ParseFloat(strings.ReplaceAll(s, "_", ""), 64)
			if math.IsInf(f, 0) || f != math.Trunc(f) {
				errs.fail("int_from_float", loc)
				return 0, false
			}
			n, _ = new(big.Float).SetFloat64(f).Int(nil)
			break
		}
		errs.fail("int_parsing", loc)
		return 0, false
	default:
		errs.fail("int_type", loc)
		return 0, false
	}
	switch {
	case n.Cmp(big.NewInt(hi)) > 0:
		errs.fail("less_than_equal", loc)
	case n.Cmp(big.NewInt(lo)) < 0:
		errs.fail("greater_than_equal", loc)
	default:
		return n.Int64(), true
	}
	return 0, false
}

var (
	plainDate    = regexp.MustCompile(`^(\d{4})-(\d{2})-(\d{2})$`)
	midnightDate = regexp.MustCompile(`(?i)^(\d{4}-\d{2}-\d{2})[T ]00:00(?::00(?:\.0+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?$`)
)

// dateField is a date field: ISO dates, datetimes at midnight and a Unix
// timestamp at midnight UTC. It returns the ISO date Pydantic would dump.
func dateField(errs *validationErrors, loc []any, raw any) (string, bool) {
	var s string
	switch t := raw.(type) {
	case string:
		s = t
		if m := midnightDate.FindStringSubmatch(s); m != nil {
			s = m[1]
		}
	case json.Number:
		f, err := strconv.ParseFloat(string(t), 64)
		if err != nil || math.IsNaN(f) || math.IsInf(f, 0) {
			errs.fail("date_from_datetime_parsing", loc)
			return "", false
		}
		if math.Abs(f) > 2e10 {
			f /= 1000
		}
		// Timestamps carry microseconds; anything but midnight UTC is inexact.
		micro := math.Round(f * 1e6)
		if math.Mod(micro, 86400e6) != 0 {
			errs.fail("date_from_datetime_inexact", loc)
			return "", false
		}
		return time.Unix(int64(micro/1e6), 0).UTC().Format("2006-01-02"), true
	default:
		errs.fail("date_type", loc)
		return "", false
	}
	if m := plainDate.FindStringSubmatch(s); m != nil {
		year, _ := strconv.Atoi(m[1])
		month, _ := strconv.Atoi(m[2])
		day, _ := strconv.Atoi(m[3])
		d := time.Date(year, time.Month(month), day, 0, 0, 0, 0, time.UTC)
		if year >= 1 && d.Year() == year && int(d.Month()) == month && d.Day() == day {
			return s, true
		}
	}
	errs.fail("date_from_datetime_parsing", loc)
	return "", false
}
