package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"fmt"
	"math"
	"math/big"
	"slices"
	"sort"
	"strings"
	"time"
	"unicode"

	"github.com/jackc/pgx/v5"
	"golang.org/x/text/cases"
)

// Capability builds and exports (learning.py: build and export).

// The export ships the portable runtime and the package licence that Python
// reads from the installed distribution. They are copies of
// src/faraday_compute/portable_runtime.py and LICENSE; TestExportAssetsMatchSource
// fails if either drifts.
//
//go:embed export_assets/runtime.py
var exportRuntime string

//go:embed export_assets/LICENSE
var exportLicense string

func omapAt(v any, key string) any {
	m, _ := v.(*omap)
	if m == nil {
		return nil
	}
	return m.vals[key]
}

// pySplit is str.split() with no argument: Python also counts U+001C to U+001F.
func pySplit(s string) []string {
	return strings.FieldsFunc(s, func(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f })
}

func (s learningStore) build(body object) (object, error) {
	var errs validationErrors
	name, _ := text(&errs, body, "name", true, 0, 1<<30, nameShape)
	workflow, _ := text(&errs, body, "workflow", true, 0, 1<<30, nameShape)
	var ids []string
	switch raw, present := body["correction_ids"]; {
	case !present:
		errs.add("missing", "correction_ids")
	default:
		list, ok := raw.([]any)
		switch {
		case !ok:
			errs.add("list_type", "correction_ids")
		case len(list) > 200:
			errs.add("too_long", "correction_ids")
		default:
			bad := false
			for i, item := range list {
				id, ok := item.(string)
				if !ok {
					errs.add("string_type", "correction_ids", i)
					bad = true
					continue
				}
				ids = append(ids, pyStrip(id))
			}
			if len(list) < 1 && !bad {
				errs.add("too_short", "correction_ids")
			}
		}
	}
	extras(&errs, body, "name", "workflow", "correction_ids")
	if len(errs) == 0 {
		sorted := slices.Clone(ids)
		sort.Strings(sorted)
		if len(slices.Compact(sorted)) != len(ids) {
			errs.add(valueFailure("Correction IDs must be unique"), "correction_ids")
		}
	}
	if len(errs) > 0 {
		return nil, validationFailure{errs}
	}
	sort.Strings(ids)
	type seen struct {
		key   string
		scope *omap
	}
	var lessons, examples []any
	var kept []seen
	exampleKeys := map[string]bool{}
	for _, id := range ids {
		var status, raw string
		if err := s.q.QueryRow(s.ctx, "SELECT status,body FROM corrections WHERE id=$1", id).Scan(&status, &raw); err != nil {
			return nil, err
		}
		parsed, err := parseStrict([]byte(raw))
		if err != nil {
			return nil, err
		}
		record, content := parsed.(*omap), omapAt(parsed, "content")
		if status != "approved" {
			return nil, conflict("Only approved corrections can enter a capability")
		}
		if content == nil || contentDigest(content) != str(omapAt(record, "digest")) {
			return nil, conflict("Stored correction integrity check failed")
		}
		if omapAt(content, "workflow") != workflow {
			return nil, conflict("Corrections must belong to the capability workflow")
		}
		scope, ok := omapAt(content, "scope").(*omap)
		if !ok {
			return nil, conflict("Stored correction integrity check failed")
		}
		exampleKey := learningDigest(object{
			"scope": canonical(scope),
			"input": cases.Fold().String(strings.Join(pySplit(str(omapAt(content, "input"))), " ")),
		})
		if exampleKeys[exampleKey] {
			return nil, conflict("Select one correction per scoped input before exporting training data")
		}
		exampleKeys[exampleKey] = true
		lessonKey := str(omapAt(content, "lesson_key"))
		for _, existing := range kept {
			if existing.key != lessonKey {
				continue
			}
			same := true
			for _, k := range scope.keys {
				if v, shared := existing.scope.vals[k]; shared && v != scope.vals[k] {
					same = false
				}
			}
			if same {
				return nil, conflict("Select one revision per lesson key in overlapping scopes")
			}
		}
		kept = append(kept, seen{lessonKey, scope})
		lesson := newOmap()
		lesson.set("correction_id", id)
		lesson.set("key", lessonKey)
		lesson.set("scope", scope)
		lesson.set("lesson", omapAt(content, "lesson"))
		lesson.set("reason", omapAt(content, "reason"))
		lesson.set("source_ref", omapAt(content, "source_ref"))
		lesson.set("review", omapAt(record, "review"))
		lessons = append(lessons, lesson)
		example := newOmap()
		example.set("correction_id", id)
		example.set("scope", scope)
		for _, key := range []string{"input", "original_output", "corrected_output"} {
			example.set(key, omapAt(content, key))
		}
		examples = append(examples, example)
	}
	var previous string
	switch err := s.q.QueryRow(s.ctx, "SELECT body FROM capabilities WHERE name=$1 ORDER BY version DESC LIMIT 1", name).Scan(&previous); {
	case err == nil:
		parsed, err := parseStrict([]byte(previous))
		if err != nil {
			return nil, err
		}
		if omapAt(omapAt(parsed, "content"), "workflow") != workflow {
			return nil, conflict("A capability name cannot change workflows")
		}
	case err != pgx.ErrNoRows:
		return nil, err
	}
	var version int64
	if err := s.q.QueryRow(s.ctx, "SELECT COALESCE(MAX(version),0)+1 FROM capabilities WHERE name=$1", name).Scan(&version); err != nil {
		return nil, err
	}
	content := newOmap()
	content.set("schema_version", pyInt{big.NewInt(1)})
	content.set("tenant", s.tenant)
	content.set("name", name)
	content.set("workflow", workflow)
	content.set("version", pyInt{big.NewInt(version)})
	content.set("created_at", timestamp(time.Now()))
	content.set("lessons", lessons)
	content.set("examples", examples)
	id := strings.ReplaceAll(newUUID(), "-", "")
	capability := newOmap()
	capability.set("id", id)
	capability.set("digest", contentDigest(content))
	capability.set("content", content)
	if _, err := s.q.Exec(s.ctx, "INSERT INTO capabilities(id,name,version,status,body) VALUES($1,$2,$3,'draft',$4)", id, name, version, pyDumps(capability)); err != nil {
		return nil, err
	}
	if err := s.event(id, "capability_built", object{"digest": capability.vals["digest"]}); err != nil {
		return nil, err
	}
	return s.one("capabilities", id)
}

// --- export -----------------------------------------------------------------

type zipBody struct {
	name string
	data []byte
}

func sortedOmap(v any) any {
	switch t := v.(type) {
	case *omap:
		keys := slices.Clone(t.keys)
		sort.Strings(keys)
		out := newOmap()
		for _, k := range keys {
			out.set(k, sortedOmap(t.vals[k]))
		}
		return out
	case []any:
		out := make([]any, len(t))
		for i, item := range t {
			out[i] = sortedOmap(item)
		}
		return out
	}
	return v
}

func pairOmap(kv ...any) *omap {
	m := newOmap()
	for i := 0; i < len(kv); i += 2 {
		m.set(kv[i].(string), kv[i+1])
	}
	return m
}

// indentDumps is json.dumps(value, indent=2).
func indentDumps(b *strings.Builder, v any, level int) {
	pad := strings.Repeat("  ", level+1)
	switch t := v.(type) {
	case []any:
		if len(t) == 0 {
			b.WriteString("[]")
			return
		}
		b.WriteString("[\n")
		for i, item := range t {
			b.WriteString(pad)
			indentDumps(b, item, level+1)
			if i < len(t)-1 {
				b.WriteString(",")
			}
			b.WriteString("\n")
		}
		b.WriteString(strings.Repeat("  ", level) + "]")
	case *omap:
		if len(t.keys) == 0 {
			b.WriteString("{}")
			return
		}
		b.WriteString("{\n")
		for i, k := range t.keys {
			b.WriteString(pad)
			pyString(b, k)
			b.WriteString(": ")
			indentDumps(b, t.vals[k], level+1)
			if i < len(t.keys)-1 {
				b.WriteString(",")
			}
			b.WriteString("\n")
		}
		b.WriteString(strings.Repeat("  ", level) + "}")
	default:
		writeDumps(b, v)
	}
}

const exportReadme = "# Customer-owned capability\n\n" +
	"Workflow: %s. Version: %s.\n\n" +
	"Use `python3 runtime.py --workflow WORKFLOW --scope '{\"key\":\"value\"}'`. " +
	"Add `--input 'your request'` to build model messages. No Faraday service or " +
	"package is required. The customer application supplies scope " +
	"from trusted records.\n\n" +
	"The training and regression files contain the SAME reviewed examples. " +
	"Regression results are not held-out evidence. Keep independent evaluation data. " +
	"The runtime applies scoped guidance; it does not train or call a model.\n\n" +
	"This export contains private source material. Store it in customer-controlled " +
	"storage. SHA-256 detects accidental changes; it is not a publisher signature. " +
	"Export does not imply approval or permission to change production.\n" +
	"\nRuntime software: Apache-2.0; see LICENSE. " +
	"Source: https://github.com/Faraday-Cage-AI/faraday-compute . " +
	"This software license does not change the rights to customer data.\n"

// exportFiles is LearningService.export's file set, in its order.
func exportFiles(capability *omap) ([][2]string, int) {
	content := capability.vals["content"]
	bundle := pairOmap("digest", capability.vals["digest"], "content", content)
	var sft, dpo, regress strings.Builder
	examples, _ := omapAt(content, "examples").([]any)
	for _, example := range examples {
		prompt := pyDumps(sortedOmap(pairOmap(
			"workflow", omapAt(content, "workflow"),
			"scope", omapAt(example, "scope"),
			"request", omapAt(example, "input"),
		)))
		corrected := omapAt(example, "corrected_output")
		sft.WriteString(pyDumps(pairOmap("prompt", prompt, "completion", corrected)) + "\n")
		dpo.WriteString(pyDumps(pairOmap("prompt", prompt, "chosen", corrected, "rejected", omapAt(example, "original_output"))) + "\n")
		regress.WriteString(pyDumps(pairOmap("id", omapAt(example, "correction_id"), "input", prompt, "expected", corrected)) + "\n")
	}
	var dumped strings.Builder
	indentDumps(&dumped, bundle, 0)
	version := omapAt(content, "version")
	files := [][2]string{
		{"bundle.json", dumped.String() + "\n"},
		{"runtime.py", exportRuntime},
		{"LICENSE", exportLicense},
		{"sft.jsonl", sft.String()},
		{"dpo.jsonl", dpo.String()},
		{"regressions.jsonl", regress.String()},
		{"README.md", fmt.Sprintf(exportReadme, str(omapAt(content, "workflow")), pyDumps(version))},
	}
	var sums strings.Builder
	for _, f := range files {
		fmt.Fprintf(&sums, "%x  %s\n", sha256.Sum256([]byte(f[1])), f[0])
	}
	return append(files, [2]string{"SHA256SUMS", sums.String()}), len(examples)
}

// export builds the archive inside the write transaction that records it.
// Members are fixed names written from stored content, so the client controls
// neither a path nor an archive member name.
func (s learningStore) export(id string) (zipBody, error) {
	record, err := s.one("capabilities", id)
	if err != nil {
		return zipBody{}, err
	}
	var raw string
	if err := s.q.QueryRow(s.ctx, "SELECT body FROM capabilities WHERE id=$1", id).Scan(&raw); err != nil {
		return zipBody{}, err
	}
	parsed, err := parseStrict([]byte(raw))
	if err != nil {
		return zipBody{}, err
	}
	capability := parsed.(*omap)
	files, _ := exportFiles(capability)
	slices.SortFunc(files, func(a, b [2]string) int { return strings.Compare(a[0], b[0]) })
	var archive bytes.Buffer
	zipped := zip.NewWriter(&archive)
	now := time.Now()
	for _, f := range files {
		header := &zip.FileHeader{Name: f[0], Method: zip.Deflate, Modified: now}
		header.SetMode(0o600)
		w, err := zipped.CreateHeader(header)
		if err != nil {
			return zipBody{}, err
		}
		if _, err := w.Write([]byte(f[1])); err != nil {
			return zipBody{}, err
		}
	}
	if err := zipped.Close(); err != nil {
		return zipBody{}, err
	}
	if err := s.event(id, "exported", object{"digest": record["digest"]}); err != nil {
		return zipBody{}, err
	}
	return zipBody{str(capability.vals["id"]) + ".zip", archive.Bytes()}, nil
}

// --- load tests ---------------------------------------------------------------

func plain(raw string) (object, error) {
	parsed, err := parseStrict([]byte(raw))
	if err != nil {
		return nil, apiError{422, "Stored record is not valid"}
	}
	o, ok := canonical(parsed).(map[string]any)
	if !ok {
		return nil, apiError{422, "Stored record is not valid"}
	}
	return o, nil
}

func (s learningStore) loadTests() ([]object, error) {
	rows, err := s.q.Query(s.ctx, `SELECT r.body, COUNT(q.sequence), COALESCE(SUM(q.settled),0)::bigint FROM load_runs r
 LEFT JOIN load_requests q ON r.id=q.run_id GROUP BY r.id, r.rowid, r.body ORDER BY r.rowid DESC LIMIT 200`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []object{}
	for rows.Next() {
		var raw string
		var scheduled, settled int64
		if err := rows.Scan(&raw, &scheduled, &settled); err != nil {
			return nil, err
		}
		report, err := plain(raw)
		if err != nil {
			return nil, err
		}
		plan, err := fieldObject(report, "plan")
		if err != nil {
			return nil, err
		}
		item := object{"scheduled": scheduled, "settled": settled}
		for _, key := range []string{"id", "created_at", "status", "transport"} {
			if item[key], err = field(report, key); err != nil {
				return nil, err
			}
		}
		if item["evidence_kind"], err = field(plan, "evidence_kind"); err != nil {
			return nil, err
		}
		if item["planned"], err = field(plan, "requests_planned"); err != nil {
			return nil, err
		}
		targets, err := field(plan, "targets")
		if err != nil {
			return nil, err
		}
		switch t := targets.(type) {
		case []any:
			item["targets"] = len(t)
		case object:
			item["targets"] = len(t)
		default:
			return nil, errReport
		}
		load, err := fieldObject(plan, "load")
		if err != nil {
			return nil, err
		}
		if item["concurrency"], err = field(load, "concurrency"); err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (s learningStore) loadTest(id string) (object, error) {
	var raw string
	if err := s.q.QueryRow(s.ctx, "SELECT body FROM load_runs WHERE id=$1", id).Scan(&raw); err != nil {
		return nil, err
	}
	rows, err := s.q.Query(s.ctx, "SELECT body FROM load_requests WHERE run_id=$1 ORDER BY sequence", id)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	requests := []any{}
	for rows.Next() {
		var body string
		if err := rows.Scan(&body); err != nil {
			return nil, err
		}
		request, err := plain(body)
		if err != nil {
			return nil, err
		}
		requests = append(requests, request)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	report, err := plain(raw)
	if err != nil {
		return nil, err
	}
	report["requests"] = requests
	batches, ok := report["batches"].([]any)
	if !ok {
		return nil, pgx.ErrNoRows
	}
	recorded := map[string]bool{}
	for _, b := range batches {
		batch, _ := b.(object)
		recorded[str(batch["id"])] = true
	}
	plan, err := fieldObject(report, "plan")
	if err != nil {
		return nil, err
	}
	planned, ok := plan["batches"].([]any)
	if !ok {
		return nil, pgx.ErrNoRows
	}
	// A hard stop may leave settled requests without a completed batch event.
	// Surface that batch, but do not invent its elapsed time or throughput.
	for _, b := range planned {
		batch, _ := b.(object)
		var mine []any
		for _, r := range requests {
			if r.(object)["batch_id"] == batch["id"] {
				mine = append(mine, r)
			}
		}
		if recorded[str(batch["id"])] || len(mine) == 0 {
			continue
		}
		summary, err := summarizeRequests(mine)
		if err != nil {
			return nil, err
		}
		extra := object{"summary": summary, "elapsed_seconds": nil, "completed_per_second": nil, "accepted_per_second": nil, "complete": false}
		for k, v := range batch {
			if _, set := extra[k]; !set {
				extra[k] = v
			}
		}
		batches = append(batches, extra)
	}
	report["batches"] = batches
	if report["summary"], err = summarizeRequests(requests); err != nil {
		return nil, err
	}
	for _, phase := range []string{"measured", "warmup"} {
		var mine []any
		for _, r := range requests {
			if r.(object)["phase"] == phase {
				mine = append(mine, r)
			}
		}
		if report[phase], err = summarizeRequests(mine); err != nil {
			return nil, err
		}
	}
	return report, nil
}

// summarizeRequests is benchmark.summarize_requests.
func summarizeRequests(rows []any) (object, error) {
	var values []object
	pending := 0
	cases := map[any]bool{}
	for _, r := range rows {
		row := r.(object)
		result, present := row["result"]
		if !present || result == nil {
			pending++
			continue
		}
		value, ok := result.(object)
		if !ok {
			return nil, errReport
		}
		if jsonTruthy(value["not_sent"]) {
			continue
		}
		values = append(values, value)
		cases[value["case_id"]] = true
	}
	type timed struct {
		f float64
		v any
	}
	var times []timed
	passed, failures := 0, 0
	tokens := map[string]float64{"prompt": 0, "completion": 0}
	complete := len(values) > 0 && pending == 0
	for _, v := range values {
		ok, err := field(v, "passed")
		if err != nil {
			return nil, err
		}
		if jsonTruthy(ok) {
			passed++
		}
		e, err := field(v, "error")
		if err != nil {
			return nil, err
		}
		if e != nil {
			failures++
		}
		latency, err := field(v, "latency_ms")
		if err != nil {
			return nil, err
		}
		if latency != nil {
			f, err := toFloat(latency)
			if err != nil {
				return nil, err
			}
			times = append(times, timed{f, latency})
		}
		for _, key := range []string{"prompt", "completion"} {
			if n, present := v[key+"_tokens"]; present {
				f, err := toFloat(n)
				if err != nil {
					return nil, err
				}
				tokens[key] += f
			}
		}
		if complete {
			reported, err := field(v, "usage_reported")
			if err != nil {
				return nil, err
			}
			complete = jsonTruthy(reported)
		}
	}
	sort.SliceStable(times, func(i, j int) bool { return times[i].f < times[j].f })
	percentile := func(fraction float64) any {
		if len(times) == 0 {
			return nil
		}
		return times[int(math.Ceil(float64(len(times))*fraction))-1].v
	}
	return object{
		"scheduled": len(rows), "completed": len(values), "pending": pending,
		"not_sent": len(rows) - len(values) - pending, "passed": passed, "errors": failures,
		"unique_cases": len(cases), "latency_samples": len(times),
		"latency_ms":      object{"p50": percentile(0.5), "p95": percentile(0.95)},
		"reported_tokens": object{"prompt": int64(tokens["prompt"]), "completion": int64(tokens["completion"])},
		"usage_complete":  complete,
	}, nil
}
