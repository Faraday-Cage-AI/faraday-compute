package main

import (
	"encoding/json"
	"fmt"
	"math/bits"
	"net/http"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// Python Random(seed), for a single nonnegative 31-bit seed. The exact
// MT19937 initialization, rejection draws and shuffle order are part of the
// preview contract: the MCP bridge independently regenerates every row.
type recipeRandom struct {
	state [624]uint32
	index int
}

func newRecipeRandom(seed uint32) *recipeRandom {
	r := &recipeRandom{index: 624}
	s := r.state[:]
	s[0] = 19650218
	for i := 1; i < len(s); i++ {
		s[i] = 1812433253*(s[i-1]^(s[i-1]>>30)) + uint32(i)
	}
	i := 1
	for step := 0; step < 1247; step++ {
		prev := s[i-1] ^ (s[i-1] >> 30)
		if step < 624 {
			s[i] = (s[i] ^ (prev * 1664525)) + seed
		} else {
			s[i] = (s[i] ^ (prev * 1566083941)) - uint32(i)
		}
		i++
		if i == 624 {
			s[0] = s[623]
			i = 1
		}
	}
	s[0] = 1 << 31
	return r
}

func (r *recipeRandom) below(n int) int {
	for {
		if r.index == 624 {
			for i := 0; i < 624; i++ {
				y := r.state[i]&0x80000000 | r.state[(i+1)%624]&0x7fffffff
				r.state[i] = r.state[(i+397)%624] ^ (y >> 1)
				if y&1 != 0 {
					r.state[i] ^= 0x9908b0df
				}
			}
			r.index = 0
		}
		y := r.state[r.index]
		r.index++
		y ^= y >> 11
		y ^= (y << 7) & 0x9d2c5680
		y ^= (y << 15) & 0xefc60000
		y ^= y >> 18
		if v := int(y >> (32 - bits.Len(uint(n)))); v < n {
			return v
		}
	}
}

func recipeShuffle[T any](r *recipeRandom, values []T) {
	for i := len(values) - 1; i > 0; i-- {
		j := r.below(i + 1)
		values[i], values[j] = values[j], values[i]
	}
}

var recipeName = regexp.MustCompile(`^\pL[\pL\pN _-]{0,39}$`)

func syntheticPreview(w http.ResponseWriter, r *http.Request) {
	b, errs, ok := decodeJSONObject(w, r)
	if !ok {
		return
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	extras(&errs, b, "task", "input_format", "left", "right", "yes", "no", "count", "offset", "seed", "edge_percent", "pairs")
	task, _ := literal(&errs, b, "task", true, "compare", "difference", "extract", "order_release")
	defaults := object{"yes": "ship", "no": "hold", "input_format": "worksheet", "pairs": false}
	if task == "order_release" {
		defaults["left"] = "Stock"
		defaults["right"] = "Order"
	}
	for k, v := range defaults {
		if _, exists := b[k]; !exists {
			b[k] = v
		}
	}
	format, _ := literal(&errs, b, "input_format", true, "worksheet", "json")
	for _, key := range []string{"left", "right", "yes", "no"} {
		v, valid := text(&errs, b, key, true, 1, 40, recipeName)
		if valid {
			b[key] = v
		}
		if _, redacted := redact(v); valid && (redacted > 0 || format == "json" && redactKey.MatchString(v) || task == "order_release" && v != defaults[key]) {
			errs.add("value_error", key)
		}
	}
	if normalizeText(str(b["left"])) == normalizeText(str(b["right"])) || normalizeText(str(b["yes"])) == normalizeText(str(b["no"])) || format == "json" && task != "compare" && task != "difference" {
		errs.add("value_error")
	}
	if _, ok := b["pairs"].(bool); !ok {
		errs.add("bool_type", "pairs")
	}
	integer := func(key string, def, lo, hi int) int {
		if _, ok := b[key]; !ok {
			b[key] = jsonNumber(def)
		}
		v, _ := intField(&errs, b, key, true, true, int64(lo), int64(hi), int64(def))
		return int(v)
	}
	count := integer("count", 60, 1, 1000)
	offset := integer("offset", 0, 0, 9999)
	seed := integer("seed", 42, 0, 2147483647)
	percent := integer("edge_percent", 25, 0, 100)
	if offset == 0 && count < 3 || offset+count > 10000 {
		errs.add("value_error")
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	rng := newRecipeRandom(uint32(seed))
	anchors := make([]int, 10000)
	for i := range anchors {
		anchors[i] = 100 + i
	}
	recipeShuffle(rng, anchors)
	edges := func(n int) int { return (n*percent + 50) / 100 }
	rows := make([]object, 0, count)
	labels := map[string]int{}
	version, metric := "numeric-v1", "exact_match"
	if format == "json" {
		version = "numeric-json-v1"
	}
	if task == "extract" {
		metric = "json_match"
	}
	if task == "order_release" {
		version = "order-release-v1"
	}
	if task == "difference" || task == "extract" {
		labels = nil
	}
	var orders orderSampler
	var positive bool
	for i, y := range anchors[:offset+count] {
		var grade byte
		if task == "order_release" {
			grade, positive = orders.next(rng, i)
		} else if i%2 == 0 {
			positive = rng.below(2) == 0
		} else {
			positive = !positive
		}
		reserved := 0
		if task == "order_release" {
			reserved = rng.below(5001)
		}
		delta := -1
		if edges(i+1) != edges(i) {
			if positive {
				delta = rng.below(2)
			}
		} else {
			delta = 2 + rng.below(min(y, 500)-1)
			if !positive {
				delta = -delta
			}
		}
		var row object
		if task == "order_release" {
			row = orderRow(rng, y, reserved, delta, grade)
		} else {
			row = numericRow(b, y+delta, y, rng.below(6))
		}
		if i < offset {
			continue
		}
		row["row"] = i + 1
		if b["pairs"] == false {
			delete(row, "rejected")
		}
		if labels != nil {
			labels[str(row["answer"])]++
		}
		rows = append(rows, row)
	}
	respond(w, 200, object{"recipe": b, "version": version, "evidence_kind": "synthetic", "edge_cases": edges(offset+count) - edges(offset), "labels": labels, "metric": metric, "model_requests": 0, "count": count, "rows": rows})
}

func numericRow(b object, x, y, style int) object {
	a, c := str(b["left"]), str(b["right"])
	answer, wrong := str(b["yes"]), str(b["no"])
	heading := fmt.Sprintf("Return %s when %s is at least %s, otherwise %s. Label only.", answer, a, c, wrong)
	switch b["task"] {
	case "compare":
		if x < y {
			answer, wrong = wrong, answer
		}
	case "difference":
		heading = fmt.Sprintf("Subtract %s from %s. Return only the signed integer, without a leading plus.", c, a)
		answer, wrong = strconv.Itoa(x-y), strconv.Itoa(x-y+1)
	case "extract":
		heading = fmt.Sprintf("Extract %s and %s as integers. Return only JSON with these exact keys.", a, c)
		encode := func(n int) string { data, _ := json.Marshal(map[string]int{a: n, c: y}); return string(data) }
		answer, wrong = encode(x), encode(x+1)
	}
	group := digest([]any{a, x, c, y})
	if style%2 == 1 {
		a, c = c, a
		x, y = y, x
	}
	sep := []string{" = ", ": ", " "}[style/2]
	join := []string{", ", "\n", " | "}[style/2]
	prompt := heading + "\n" + a + sep + strconv.Itoa(x) + join + c + sep + strconv.Itoa(y)
	if b["input_format"] == "json" {
		prompt = fmt.Sprintf("{%q:%d,%q:%d}", a, x, c, y)
	}
	return object{"group": group, "prompt": prompt, "answer": answer, "rejected": wrong}
}

type orderChoice struct {
	grade  byte
	enough bool
}
type orderSampler struct {
	blocked []byte
	first   byte
	choices []orderChoice
}

func (o *orderSampler) next(r *recipeRandom, i int) (byte, bool) {
	if i%4 == 0 {
		if i%48 == 0 {
			o.blocked = []byte("CDEFGHIJKLMNOPQRSTUVWXYZ")
			recipeShuffle(r, o.blocked)
		}
		if i%8 == 0 {
			o.first = "AB"[r.below(2)]
		} else {
			o.first = 'A' + 'B' - o.first
		}
		n := len(o.blocked)
		o.choices = []orderChoice{{o.first, true}, {'A' + 'B' - o.first, false}, {o.blocked[n-1], true}, {o.blocked[n-2], true}}
		o.blocked = o.blocked[:n-2]
		recipeShuffle(r, o.choices)
		if i == 0 && o.choices[3].grade == o.first {
			slices.Reverse(o.choices)
		}
	}
	choice := o.choices[i%4]
	return choice.grade, choice.enough
}

func orderRow(r *recipeRandom, order, reserved, delta int, grade byte) object {
	stock := reserved + order + delta
	fields := []string{fmt.Sprintf("Stock %d", stock), fmt.Sprintf("Reserved %d", reserved), fmt.Sprintf("Order %d", order), fmt.Sprintf("QA %c", grade)}
	recipeShuffle(r, fields)
	prompt := "Return ship only if QA is A or B and Stock minus Reserved covers the Order. Otherwise return hold. Label only.\n" + strings.Join(fields, " | ")
	group := hash(fmt.Sprintf("order-v1\x00Order %d | Reserved %d | Stock %d\nQA %c | Balance %+d", order, reserved, stock, grade, delta))
	answer, wrong := "hold", "ship"
	if grade <= 'B' && delta >= 0 {
		answer, wrong = wrong, answer
	}
	return object{"group": group, "prompt": prompt, "answer": answer, "rejected": wrong}
}
