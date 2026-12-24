package main

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"math/big"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"
)

// POST /v1/data/datasets: source_api.build, DatasetSpec and
// SourceStore.build with its group-holdout split. A dataset is content
// addressed, so the same snapshots and mapping give the same identifier in
// either operator.

const (
	maxDatasetCases = 10000
	maxCaseText     = 32000
	maxGroupText    = 1000
	splitMethod     = "sha256(seed + NUL + group), fixed thresholds"
)

type datasetSpec struct {
	name                                string
	snapshotIDs                         []string
	inputField, targetField, groupField string
	rejectedField                       string // empty when the dataset has no rejected answers
	metric                              string
	trainFraction, devFraction          float64
	splitSeed                           string
	seedGiven                           bool
}

// parseDatasetSpec is DatasetSpec.model_validate for a JSON request body. The
// errors come in pydantic's order: each field in declaration order, then the
// unsupported fields, and only when those pass the whole-model rules.
func parseDatasetSpec(body object) (*datasetSpec, validationErrors) {
	var errs validationErrors
	s := &datasetSpec{metric: "exact_match", trainFraction: 0.6, devFraction: 0.2, splitSeed: "faraday-v1"}
	s.name, _ = text(&errs, body, "name", true, 0, 1<<30, nameShape)
	s.snapshotIDs = digestList(&errs, body, "snapshot_ids", 1, 20)
	s.inputField, _ = text(&errs, body, "input_field", true, 0, 100, fieldPath)
	s.targetField, _ = text(&errs, body, "target_field", true, 0, 100, fieldPath)
	s.groupField, _ = text(&errs, body, "group_field", true, 0, 100, fieldPath)
	if !nullable(body, "rejected_field") {
		s.rejectedField, _ = text(&errs, body, "rejected_field", false, 0, 100, fieldPath)
	}
	if metric, ok := literal(&errs, body, "metric", false, "exact_match", "json_match"); ok {
		s.metric = metric
	}
	s.trainFraction = fraction(&errs, body, "train_fraction", s.trainFraction)
	s.devFraction = fraction(&errs, body, "dev_fraction", s.devFraction)
	if seed, ok := text(&errs, body, "split_seed", false, 1, 100, nil); ok {
		s.splitSeed = seed
	}
	_, s.seedGiven = body["split_seed"]
	extras(&errs, body, "name", "snapshot_ids", "input_field", "target_field", "group_field",
		"rejected_field", "metric", "train_fraction", "dev_fraction", "split_seed")
	if len(errs) > 0 {
		return nil, errs
	}
	// DatasetSpec.valid_split.
	switch fields := []string{s.inputField, s.targetField, s.groupField}; {
	case s.trainFraction+s.devFraction >= 1:
		errs.add(valueFailure("Reserve a nonempty test fraction"))
	case len(slices.Compact(sortedCopy(s.snapshotIDs))) != len(s.snapshotIDs):
		errs.add(valueFailure("Snapshot IDs must be unique"))
	default:
		if s.rejectedField != "" {
			fields = append(fields, s.rejectedField)
		}
		if len(slices.Compact(sortedCopy(fields))) != len(fields) {
			errs.add(valueFailure("Input, target, group and rejected fields must be distinct"))
		}
	}
	if len(errs) > 0 {
		return nil, errs
	}
	s.snapshotIDs = sortedCopy(s.snapshotIDs)
	return s, nil
}

// digestList is list[Digest] with a length bound.
func digestList(errs *validationErrors, body object, field string, minItems, maxItems int) []string {
	raw, present := body[field]
	if !present {
		errs.add("missing", field)
		return nil
	}
	list, ok := raw.([]any)
	if !ok {
		errs.add("list_type", field)
		return nil
	}
	if len(list) > maxItems {
		// Pydantic stops at the length bound before it reads any item.
		errs.add("too_long", field)
		return nil
	}
	out := make([]string, 0, len(list))
	bad := false
	for i, item := range list {
		s, ok := item.(string)
		switch {
		case !ok:
			errs.add("string_type", field, i)
			bad = true
		case !digestPattern.MatchString(pyStrip(s)):
			errs.add("string_pattern_mismatch", field, i)
			bad = true
		default:
			out = append(out, pyStrip(s))
		}
	}
	if len(list) < minItems && !bad {
		errs.add("too_short", field)
	}
	return out
}

var (
	pyDigits    = `[0-9]+(?:_[0-9]+)*`
	floatSyntax = regexp.MustCompile(`^[+-]?(?:` + pyDigits + `(?:\.(?:` + pyDigits + `)?)?|\.` + pyDigits + `)(?:[eE][+-]?` + pyDigits + `)?$`)
	floatNames  = regexp.MustCompile(`(?i)^[+-]?(?:inf|infinity|nan)$`)
)

// fraction is a float field with gt=0, lt=1 and no infinity or NaN, read the
// way pydantic's lax mode reads a JSON value: numbers, booleans and numeric
// text. An integer too large for a float is a type error, not a range error.
func fraction(errs *validationErrors, body object, field string, fallback float64) float64 {
	raw, present := body[field]
	if !present {
		return fallback
	}
	var f float64
	switch t := raw.(type) {
	case json.Number:
		f, _ = strconv.ParseFloat(string(t), 64)
		if !strings.ContainsAny(string(t), ".eE") && math.IsInf(f, 0) {
			errs.add("float_type", field)
			return fallback
		}
	case bool:
		if t {
			f = 1
		}
	case string:
		s := strings.TrimSpace(t)
		switch {
		case floatNames.MatchString(s):
			f = math.NaN()
		case floatSyntax.MatchString(s):
			f, _ = strconv.ParseFloat(strings.ReplaceAll(s, "_", ""), 64)
		default:
			errs.add("float_parsing", field)
			return fallback
		}
	default:
		errs.add("float_type", field)
		return fallback
	}
	switch {
	case math.IsNaN(f) || math.IsInf(f, 0):
		errs.add("finite_number", field)
	case f >= 1:
		errs.add("less_than", field)
	case f <= 0:
		errs.add("greater_than", field)
	default:
		return f
	}
	return fallback
}

// model is DatasetSpec.model_dump(mode="json").
func (s *datasetSpec) model() object {
	ids := make([]any, len(s.snapshotIDs))
	for i, id := range s.snapshotIDs {
		ids[i] = id
	}
	var rejected any
	if s.rejectedField != "" {
		rejected = s.rejectedField
	}
	return object{
		"name": s.name, "snapshot_ids": ids, "input_field": s.inputField,
		"target_field": s.targetField, "group_field": s.groupField, "rejected_field": rejected,
		"metric": s.metric, "train_fraction": json.Number(formatFloat(s.trainFraction)),
		"dev_fraction": json.Number(formatFloat(s.devFraction)), "split_seed": s.splitSeed,
	}
}

// splitOf is SourceStore._split.
func splitOf(group string, s *datasetSpec) string {
	sum := sha256.Sum256([]byte(s.splitSeed + "\x00" + group))
	scale := new(big.Int).Lsh(big.NewInt(1), 256)
	f, _ := new(big.Rat).SetFrac(new(big.Int).SetBytes(sum[:]), scale).Float64()
	switch {
	case f < s.trainFraction:
		return "train"
	case f < s.trainFraction+s.devFraction:
		return "dev"
	}
	return "test"
}

// chooseSplit is SourceStore.choose_split: the first seed that gives every
// split at least one group. Only the group identifiers matter.
func chooseSplit(s *datasetSpec, groups map[string]string) (*datasetSpec, error) {
	if len(groups) < 3 {
		return nil, valueError("Use at least three independent groups")
	}
	for i := range 64 {
		candidate := s
		if i > 0 {
			copied := *s
			copied.splitSeed = fmt.Sprintf("faraday-upload-v1-%d", i)
			candidate = &copied
		}
		seen := map[string]bool{}
		for group := range groups {
			seen[splitOf(group, candidate)] = true
		}
		if len(seen) == 3 {
			return candidate, nil
		}
	}
	return nil, valueError("Add more independent groups or adjust the training and development fractions")
}

type datasetCase struct {
	id, input, expected, group, snapshot, externalID, sourceSHA string
	rejected                                                    string
}

// mappedText is the text() helper inside SourceStore._case.
func mappedText(content any, field string, structured bool) (string, error) {
	value, err := fieldValue(content, field)
	if err != nil {
		return "", err
	}
	text, ok := value.(string)
	if !ok && structured {
		encoded, err := encode(canonical(value))
		if err != nil {
			return "", err
		}
		text, ok = string(encoded), true
	}
	if !ok || pyStripSpace(text) == "" || utf8.RuneCountInString(text) > maxCaseText {
		return "", valueError("Mapped input/target/rejected fields need bounded nonempty text")
	}
	return text, nil
}

// jsonText re-encodes valid JSON text in canonical form.
func jsonText(text string) (string, bool) {
	value, ok := strictJSON(text)
	if !ok {
		return "", false
	}
	encoded, err := encode(value)
	return string(encoded), err == nil
}

// buildCase is SourceStore._case.
func buildCase(s *datasetSpec, identifier, externalID, sourceSHA string, content any) (datasetCase, error) {
	value, err := fieldValue(content, s.groupField)
	if err != nil {
		return datasetCase{}, err
	}
	var group string
	switch t := value.(type) {
	case string:
		group = t
	case pyInt:
		group = t.n.String()
	default:
		return datasetCase{}, valueError("Group requires a nonempty string or integer entity ID")
	}
	group = pyStripSpace(group)
	if group == "" || utf8.RuneCountInString(group) > maxGroupText {
		return datasetCase{}, valueError("Group requires a bounded nonempty entity ID")
	}
	structured := s.metric == "json_match"
	expected, err := mappedText(content, s.targetField, structured)
	if err != nil {
		return datasetCase{}, err
	}
	if structured {
		var ok bool
		if expected, ok = jsonText(expected); !ok {
			return datasetCase{}, valueError("json_match targets must be valid JSON")
		}
	}
	key, err := encode([]any{identifier, externalID})
	if err != nil {
		return datasetCase{}, err
	}
	input, err := mappedText(content, s.inputField, false)
	if err != nil {
		return datasetCase{}, err
	}
	c := datasetCase{
		id: "case-" + sha(key)[:40], input: input, expected: expected, group: group,
		snapshot: identifier, externalID: externalID, sourceSHA: sourceSHA,
	}
	if s.rejectedField != "" {
		if c.rejected, err = mappedText(content, s.rejectedField, structured); err != nil {
			return datasetCase{}, err
		}
		if structured {
			// An invalid-JSON model answer can be a legitimate rejected preference.
			if again, ok := jsonText(c.rejected); ok {
				c.rejected = again
			}
		}
		if normalizeText(c.rejected) == normalizeText(expected) {
			return datasetCase{}, valueError("DPO choices must differ")
		}
	}
	return c, nil
}

func jsonl(rows []object) ([]byte, error) {
	var out []byte
	for _, row := range rows {
		line, err := encode(row)
		if err != nil {
			return nil, err
		}
		out = append(append(out, line...), '\n')
	}
	return out, nil
}

// build is SourceStore.build.
func (st sourceStore) build(s *datasetSpec, autoSplit bool) (object, error) {
	var cases []datasetCase
	var sources []any
	groups := map[string]string{}
	prompts := map[string]string{}
	var principals map[string]bool
	var tenant, project, evidence string
	started := false
	total := 0
	for _, identifier := range s.snapshotIDs {
		manifest, err := st.load("snapshots", identifier)
		if err != nil {
			return nil, err
		}
		source, policy := obj(manifest["source"]), obj(obj(manifest["source"])["policy"])
		if kind := str(source["kind"]); kind != "erp_jsonl" && kind != "erp_csv" {
			return nil, valueError("Supervised datasets require explicitly labeled ERP records")
		}
		uses, _ := policy["allowed_uses"].([]any)
		if !slices.Contains(uses, any("training")) || !slices.Contains(uses, any("evaluation")) {
			return nil, valueError("Every source must explicitly permit training and evaluation")
		}
		if started && (str(policy["tenant"]) != tenant || str(policy["project"]) != project) {
			return nil, valueError("Cannot mix customer or project boundaries")
		}
		if started && str(source["evidence_kind"]) != evidence {
			return nil, valueError("Cannot mix customer and synthetic evidence")
		}
		tenant, project, evidence, started = str(policy["tenant"]), str(policy["project"]), str(source["evidence_kind"]), true
		allowed := map[string]bool{}
		list, _ := policy["principals"].([]any)
		for _, p := range list {
			allowed[str(p)] = true
		}
		if principals == nil {
			principals = allowed
		} else {
			for p := range principals {
				if !allowed[p] {
					delete(principals, p)
				}
			}
		}
		if len(principals) == 0 {
			return nil, valueError("Sources have no common authorized principal")
		}
		sources = append(sources, object{"id": identifier, "name": source["name"], "policy": policy})
		folder, _ := st.folder("snapshots", identifier)
		data, err := os.ReadFile(filepath.Join(folder, "records.jsonl"))
		if err != nil {
			return nil, err
		}
		if total += len(data); total > maxSnapshotBytes {
			return nil, valueError("Combined dataset sources exceed 32 MiB")
		}
		if !utf8.Valid(data) {
			return nil, valueError("Source record integrity check failed")
		}
		for _, line := range pySplitLines(string(data)) {
			parsed, err := jsonLine(line)
			if err != nil {
				return nil, err
			}
			record, ok := parsed.(*omap)
			if !ok {
				return nil, errors.New("source record is not an object")
			}
			content, _ := record.get("content")
			recorded, _ := record.get("sha256")
			external, _ := record.get("external_id")
			encoded, err := encode(canonical(content))
			if err != nil {
				return nil, err
			}
			if sha(encoded) != str(recorded) {
				return nil, valueError("Source record integrity check failed")
			}
			c, err := buildCase(s, identifier, str(external), str(recorded), content)
			if err != nil {
				return nil, err
			}
			key := normalizeText(c.input)
			if label, seen := prompts[key]; seen {
				if label != c.expected {
					return nil, valueError("Conflicting labels for an identical normalized prompt")
				}
				return nil, valueError("Duplicate normalized prompt; resolve overlap before splitting")
			}
			prompts[key] = c.expected
			groups[c.group] = splitOf(c.group, s)
			if cases = append(cases, c); len(cases) > maxDatasetCases {
				return nil, valueError("Dataset exceeds 10000 examples")
			}
		}
	}
	distinct := map[string]bool{}
	for _, split := range groups {
		distinct[split] = true
	}
	if autoSplit && len(distinct) < 3 {
		chosen, err := chooseSplit(s, groups)
		if err != nil {
			return nil, err
		}
		s = chosen
		for group := range groups {
			groups[group] = splitOf(group, s)
		}
	}

	files := map[string][]byte{}
	var lineage []object
	counts, groupCounts := object{}, object{}
	for _, split := range []string{"train", "dev", "test"} {
		var selected []datasetCase
		distinctGroups := map[string]bool{}
		for _, c := range cases {
			if groups[c.group] == split {
				selected = append(selected, c)
				distinctGroups[c.group] = true
			}
		}
		if len(selected) == 0 {
			return nil, valueError("Empty %s split. Add independent groups or choose another split seed.", split)
		}
		counts[split], groupCounts[split] = jsonNumber(len(selected)), jsonNumber(len(distinctGroups))
		var err error
		if split == "train" {
			rl, sft, dpo := []object{}, []object{}, []object{}
			for _, c := range selected {
				rl = append(rl, object{"prompt": c.input})
				sft = append(sft, object{"prompt": c.input, "completion": c.expected})
				dpo = append(dpo, object{"prompt": c.input, "chosen": c.expected, "rejected": c.rejected})
			}
			if files["train.rl.jsonl"], err = jsonl(rl); err != nil {
				return nil, err
			}
			if files["train.sft.jsonl"], err = jsonl(sft); err != nil {
				return nil, err
			}
			if s.rejectedField != "" {
				if files["train.dpo.jsonl"], err = jsonl(dpo); err != nil {
					return nil, err
				}
			}
		} else {
			rows := []object{}
			for _, c := range selected {
				rows = append(rows, object{"id": c.id, "input": c.input, "expected": c.expected})
			}
			if files[split+".eval.jsonl"], err = jsonl(rows); err != nil {
				return nil, err
			}
		}
		for _, c := range selected {
			lineage = append(lineage, object{
				"id": c.id, "snapshot_id": c.snapshot, "external_id": c.externalID,
				"source_sha256": c.sourceSHA, "group": c.group, "split": split,
			})
		}
	}
	var err error
	if files["lineage.jsonl"], err = jsonl(lineage); err != nil {
		return nil, err
	}
	names := make([]string, 0, len(principals))
	for p := range principals {
		names = append(names, p)
	}
	sort.Strings(names)
	return st.save("datasets", object{
		"spec": s.model(), "sources": sources,
		"policy":        object{"tenant": tenant, "project": project, "principals": toAny(names)},
		"evidence_kind": evidence, "counts": counts, "group_counts": groupCounts,
		"split_method": splitMethod,
		"checks":       object{"group_overlap": jsonNumber(0), "normalized_prompt_overlap": jsonNumber(0)},
	}, files)
}

func (a *api) buildDataset(w http.ResponseWriter, r *http.Request, ws workspace) {
	body, errs, ok := decodeJSONObject(w, r)
	if !ok {
		return
	}
	var spec *datasetSpec
	if errs == nil {
		spec, errs = parseDatasetSpec(body)
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	store := a.sources(ws)
	for _, identifier := range spec.snapshotIDs {
		manifest, err := store.metadata("snapshots", identifier)
		if err == nil {
			if status := a.inspectOpen(r.Context(), ws, store, manifest); status["usable"] != true {
				reject(w, 409, str(status["reason"]))
				return
			}
		}
		if err != nil {
			datasetError(w, err)
			return
		}
	}
	manifest, err := store.build(spec, !spec.seedGiven)
	if err != nil {
		datasetError(w, err)
		return
	}
	respond(w, 201, store.describe(manifest))
}

// datasetError is sourceError with the 404 text this route gives.
func datasetError(w http.ResponseWriter, err error) {
	if errors.Is(err, fs.ErrNotExist) {
		reject(w, 404, "Source snapshot not found")
		return
	}
	sourceError(w, err)
}
