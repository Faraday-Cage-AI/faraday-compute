// Package budget ports the Python operator's inference budget ledger and the
// workspace monthly limits. Money is integer microdollars; JSON carries decimal
// strings. Every function takes the caller's transaction, so the caller decides
// what shares a snapshot and what holds the workspace write lock.
package budget

import (
	"encoding/json"
	"errors"
	"fmt"
	"math/big"
	"regexp"
	"strconv"
	"strings"
)

// Decimal is a USD amount as Pydantic's Decimal field keeps it. Text is
// Python's str(Decimal), which feeds the stored configuration digest.
type Decimal struct {
	Text  string
	Micro int64
}

var (
	decimalPattern = regexp.MustCompile(`^([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$`)
	nonFinite      = regexp.MustCompile(`(?i)^[+-]?(nan|snan|inf|infinity)$`)
)

// parts is coefficient × 10^exp, digits only.
type parts struct {
	negative bool
	coef     string
	exp      int
}

func parseParts(s string) (parts, string) {
	if nonFinite.MatchString(s) {
		return parts{}, "finite_number"
	}
	m := decimalPattern.FindStringSubmatch(s)
	if m == nil || m[2] == "" && m[3] == "" {
		return parts{}, "decimal_parsing"
	}
	exp := 0
	if m[4] != "" {
		var err error
		if exp, err = strconv.Atoi(m[4]); err != nil || exp > 1_000_000 || exp < -1_000_000 {
			return parts{}, "decimal_parsing"
		}
	}
	coef := strings.TrimLeft(m[2]+m[3], "0")
	if coef == "" {
		coef = "0"
	}
	return parts{m[1] == "-", coef, exp - len(m[3])}, ""
}

// pythonString is Decimal.__str__ for a finite value.
func (p parts) pythonString() string {
	left := p.exp + len(p.coef)
	dot := 1
	if p.exp <= 0 && left > -6 {
		dot = left
	}
	var whole, frac string
	switch {
	case dot <= 0:
		whole, frac = "0", strings.Repeat("0", -dot)+p.coef
	case dot >= len(p.coef):
		whole = p.coef + strings.Repeat("0", dot-len(p.coef))
	default:
		whole, frac = p.coef[:dot], p.coef[dot:]
	}
	out := whole
	if frac != "" {
		out += "." + frac
	}
	if left != dot {
		out += fmt.Sprintf("E%+d", left-dot)
	}
	if p.negative {
		out = "-" + out
	}
	return out
}

// trimmed drops trailing zeros of the coefficient, as Pydantic does before it
// counts places and as it does when it reads a JSON number.
func (p parts) trimmed() parts {
	if p.coef == "0" {
		return parts{p.negative, "0", 0}
	}
	for len(p.coef) > 1 && p.coef[len(p.coef)-1] == '0' {
		p.coef, p.exp = p.coef[:len(p.coef)-1], p.exp+1
	}
	return p
}

func (p parts) isZero() bool { return p.coef == "0" }

// plain is the value written without an exponent. Only call it when the value
// is already known to be small.
func (p parts) plain() string {
	t := p.trimmed()
	if t.exp > 0 {
		t.coef += strings.Repeat("0", t.exp)
		t.exp = 0
	}
	return t.pythonStringPlain()
}

func (p parts) pythonStringPlain() string {
	if p.exp == 0 {
		if p.negative {
			return "-" + p.coef
		}
		return p.coef
	}
	// p.exp < 0 and at most six places, so the plain form is exact.
	whole, frac := "0", p.coef
	if n := len(p.coef) + p.exp; n > 0 {
		whole, frac = p.coef[:n], p.coef[n:]
	} else {
		frac = strings.Repeat("0", -n) + p.coef
	}
	out := whole + "." + frac
	if p.negative {
		out = "-" + out
	}
	return out
}

// ParseUSD validates an amount like Pydantic's USD type: a non-negative Decimal
// of at most six places and at most one billion. It returns Pydantic's error
// type when the value is refused. Strings keep their written form, exactly as
// Decimal("5.00") does; a JSON number is read exactly and written without
// trailing zeros. Underscores are not accepted.
func ParseUSD(raw any) (Decimal, string) {
	var p parts
	var kind string
	switch v := raw.(type) {
	case json.Number:
		p, kind = parseParts(string(v))
		if kind != "" {
			return Decimal{}, "decimal_parsing"
		}
		return finishUSD(p, p.plainOrLarge())
	case string:
		p, kind = parseParts(strings.TrimSpace(v))
		if kind != "" {
			return Decimal{}, kind
		}
		return finishUSD(p, p.pythonString())
	default:
		return Decimal{}, "decimal_type"
	}
}

// plainOrLarge avoids expanding a huge exponent; the range check runs first.
func (p parts) plainOrLarge() string {
	if p.coef != "0" && p.exp+len(p.coef) > 12 {
		return ""
	}
	return p.plain()
}

func finishUSD(p parts, text string) (Decimal, string) {
	t := p.trimmed()
	if !t.isZero() {
		if -t.exp > 6 {
			return Decimal{}, "decimal_max_places"
		}
		if p.negative {
			return Decimal{}, "greater_than_equal"
		}
		// adjusted exponent 9 is exactly one billion only for coefficient 1.
		if adjusted := t.exp + len(t.coef) - 1; adjusted > 9 || adjusted == 9 && t.coef != "1" {
			return Decimal{}, "less_than_equal"
		}
	}
	n, ok := new(big.Int).SetString(t.coef, 10)
	if !ok {
		return Decimal{}, "decimal_parsing"
	}
	if !t.isZero() {
		n.Mul(n, new(big.Int).Exp(big.NewInt(10), big.NewInt(int64(t.exp+6)), nil))
	}
	return Decimal{text, n.Int64()}, ""
}

// MustUSD parses a literal in code.
func MustUSD(s string) Decimal {
	d, kind := ParseUSD(s)
	if kind != "" {
		panic("budget: invalid USD literal " + s + ": " + kind)
	}
	return d
}

// CeilMicro is the smallest whole number of microdollars covering an exact
// non-negative decimal of any length, as the estimate path needs.
func CeilMicro(text string) (int64, error) {
	p, kind := parseParts(strings.TrimSpace(text))
	if kind != "" || p.negative && !p.isZero() {
		return 0, errors.New("invalid cost estimate")
	}
	n, _ := new(big.Int).SetString(p.coef, 10)
	shift := p.exp + 6
	if shift >= 0 {
		n.Mul(n, new(big.Int).Exp(big.NewInt(10), big.NewInt(int64(shift)), nil))
	} else {
		d := new(big.Int).Exp(big.NewInt(10), big.NewInt(int64(-shift)), nil)
		q, r := new(big.Int).QuoRem(n, d, new(big.Int))
		if r.Sign() > 0 {
			q.Add(q, big.NewInt(1))
		}
		n = q
	}
	if !n.IsInt64() {
		return 0, errors.New("cost estimate out of range")
	}
	return n.Int64(), nil
}

// Dollars formats microdollars as a six-place decimal string.
func Dollars(micro int64) string {
	sign := ""
	if micro < 0 {
		sign, micro = "-", -micro
	}
	return fmt.Sprintf("%s%d.%06d", sign, micro/1_000_000, micro%1_000_000)
}
