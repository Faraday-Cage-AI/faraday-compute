package main

import (
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"net/http"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"
)

// POST /v1/data/imports: source_api.import_source and the read_source,
// SourceStore.snapshot and SourcePolicy code behind it, for JSONL and CSV text.
// Git and document sources read server paths, which the API never accepts.

const (
	maxImportRequest = 2 << 20
	maxImportContent = 1 << 20
	importMaxRecords = 1000
	importMaxRecord  = 262144
)

var fieldPath = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*)*$`)

func jsonNumber(n int) json.Number { return json.Number(strconv.Itoa(n)) }

type uploadSource struct {
	name, kind, content, project, evidenceKind, idField string
	includeFields, principals                           []string
	rightsRef, approvedBy                               string
}

// parseUpload is UploadSource.model_validate(strict_json(raw.decode())). Every
// failure gets the same 422 message, as in Python.
func parseUpload(raw []byte) (*uploadSource, bool) {
	value, err := parseStrict(raw)
	if err != nil {
		return nil, false
	}
	if _, lone := pyJSONCheck(string(raw)); lone {
		return nil, false
	}
	v := &validator{}
	m := v.object(value, "name", "kind", "content", "project", "evidence_kind", "id_field",
		"include_fields", "principals", "rights_ref", "approved_by", "approved_for_training_and_evaluation")
	u := &uploadSource{idField: "id"}
	if x, ok := v.field(m, "name", true); ok {
		u.name = v.text(x, 1, 63, namePattern)
	}
	if x, ok := v.field(m, "kind", true); ok {
		u.kind = v.literal(x, "erp_jsonl", "erp_csv")
	}
	if x, ok := v.field(m, "content", true); ok {
		u.content = v.text(x, 1, maxImportContent, nil)
	}
	if x, ok := v.field(m, "project", true); ok {
		u.project = v.text(x, 1, 63, namePattern)
	}
	if x, ok := v.field(m, "evidence_kind", true); ok {
		u.evidenceKind = v.literal(x, "synthetic", "customer")
	}
	if x, ok := v.field(m, "id_field", false); ok {
		u.idField = v.text(x, 0, 1<<30, nil)
	}
	if x, ok := v.field(m, "include_fields", false); ok {
		u.includeFields = textList(v, x, 0, 100, 0, 1<<30)
	}
	if x, ok := v.field(m, "principals", true); ok {
		u.principals = textList(v, x, 1, 100, 1, 160)
	}
	if x, ok := v.field(m, "rights_ref", true); ok {
		u.rightsRef = v.text(x, 1, 1000, nil)
	}
	if x, ok := v.field(m, "approved_by", true); ok {
		u.approvedBy = v.text(x, 1, 160, nil)
	}
	if x, ok := v.field(m, "approved_for_training_and_evaluation", true); ok && x != true {
		v.fail()
	}
	return u, !v.bad
}

func textList(v *validator, value any, minItems, maxItems, min, max int) []string {
	list, ok := value.([]any)
	if !ok || len(list) < minItems || len(list) > maxItems {
		v.fail()
		return nil
	}
	out := make([]string, 0, len(list))
	for _, item := range list {
		out = append(out, v.text(item, min, max, nil))
	}
	return out
}

// checkSpec is the SourceSpec and SourcePolicy validation that runs after the
// upload model accepted the request. The errors keep pydantic's order: policy,
// id_field, then each include_fields entry, then the whole-model rules.
func (u *uploadSource) checkSpec() validationErrors {
	var errs validationErrors
	if slices.Contains(u.principals, "*") || len(u.principals) != len(slices.Compact(sortedCopy(u.principals))) {
		errs.add("value_error", "policy")
	}
	switch n := utf8.RuneCountInString(u.idField); {
	case n > 100:
		errs.add("string_too_long", "id_field")
	case !fieldPath.MatchString(u.idField):
		errs.add("string_pattern_mismatch", "id_field")
	}
	for i, name := range u.includeFields {
		switch n := utf8.RuneCountInString(name); {
		case n > 100:
			errs.add("string_too_long", "include_fields", i)
		case !fieldPath.MatchString(name):
			errs.add("string_pattern_mismatch", "include_fields", i)
		}
	}
	if len(errs) == 0 {
		dotted := slices.ContainsFunc(u.includeFields, func(s string) bool { return strings.Contains(s, ".") })
		if dotted || len(u.includeFields) != len(slices.Compact(sortedCopy(u.includeFields))) {
			errs.add("value_error")
		}
	}
	return errs
}

// sourceSpec is the part of SourceSpec that goes into the manifest.
func (u *uploadSource) sourceSpec(tenant string) object {
	principals := sortedCopy(u.principals)
	include := []any{}
	for _, name := range u.includeFields {
		include = append(include, name)
	}
	return object{
		"name": u.name, "kind": u.kind, "evidence_kind": u.evidenceKind,
		"policy": object{
			"tenant": tenant, "project": u.project, "principals": toAny(principals),
			"allowed_uses": []any{"evaluation", "training"},
			"rights_ref":   u.rightsRef, "approved_by": u.approvedBy,
		},
		"id_field": u.idField, "include_fields": include,
		"max_records": jsonNumber(importMaxRecords), "max_file_bytes": jsonNumber(importMaxRecord),
	}
}

type sourceRecord struct {
	id      string
	content any
}

// pySplitLines is str.splitlines().
func pySplitLines(text string) []string {
	var lines []string
	start := 0
	runes := []rune(text)
	for i := 0; i < len(runes); i++ {
		switch runes[i] {
		case '\n', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
		case '\r':
			if i+1 < len(runes) && runes[i+1] == '\n' {
				lines = append(lines, string(runes[start:i]))
				i++
				start = i + 1
				continue
			}
		default:
			continue
		}
		lines = append(lines, string(runes[start:i]))
		start = i + 1
	}
	if start < len(runes) {
		lines = append(lines, string(runes[start:]))
	}
	return lines
}

// fieldValue is connectors.field_value.
func fieldValue(row any, name string) (any, error) {
	value := row
	for part := range strings.SplitSeq(name, ".") {
		m, ok := value.(*omap)
		if !ok {
			return nil, valueError("Source record is missing mapped field: %s", name)
		}
		next, ok := m.get(part)
		if !ok {
			return nil, valueError("Source record is missing mapped field: %s", name)
		}
		value = next
	}
	return value, nil
}

type recordReader struct {
	spec    object
	idField string
	include []string
	records []sourceRecord
	seen    map[string]bool
	total   int
}

// add is read_source's append: one record, with every bound it checks.
func (r *recordReader) add(identifier, content any) error {
	var id string
	switch t := identifier.(type) {
	case string:
		id = t
	case pyInt:
		id = t.n.String()
	default:
		return valueError("Every record requires a string or integer ID")
	}
	id = pyStripSpace(id)
	if id == "" || utf8.RuneCountInString(id) > 1000 || r.seen[id] {
		return valueError("Source IDs must be nonempty, bounded and unique")
	}
	size := len(pyDumps(content))
	if size > importMaxRecord {
		return valueError("Record exceeds max_file_bytes; narrow the selected fields")
	}
	r.total += size
	if len(r.records) >= importMaxRecords || r.total > maxSnapshotBytes {
		return valueError("Snapshot limit exceeded; narrow the export or select a smaller source")
	}
	r.seen[id] = true
	r.records = append(r.records, sourceRecord{id, content})
	return nil
}

func (r *recordReader) row(row any) error {
	identifier, err := fieldValue(row, r.idField)
	if err != nil {
		return err
	}
	if len(r.include) > 0 {
		projected := newOmap()
		for _, key := range r.include {
			value, err := fieldValue(row, key)
			if err != nil {
				return err
			}
			projected.set(key, value)
		}
		row = projected
	}
	return r.add(identifier, row)
}

// jsonLine parses one JSONL line the way strict_json does, with Python's message.
func jsonLine(line string) (any, error) {
	message, lone := pyJSONCheck(line)
	if message != "" {
		return nil, valueError("%s", message)
	}
	// Valid JSON that Go cannot hold exactly: a lone surrogate or an
	// overflowing float. Python fails on these when it saves the record.
	value, err := parseStrict([]byte(line))
	if lone || err != nil {
		return nil, valueError("Source records must be finite numbers and valid Unicode text")
	}
	return value, nil
}

// readUploadedRecords is read_source for erp_jsonl and erp_csv.
func readUploadedRecords(u *uploadSource) ([]sourceRecord, error) {
	text := strings.TrimPrefix(u.content, "\ufeff")
	r := &recordReader{idField: u.idField, include: u.includeFields, seen: map[string]bool{}}
	if u.kind == "erp_jsonl" {
		for _, line := range pySplitLines(text) {
			if pyIsBlank(line) {
				continue
			}
			row, err := jsonLine(line)
			if err != nil {
				return nil, err
			}
			if _, ok := row.(*omap); !ok {
				return nil, valueError("ERP exports must contain object records")
			}
			if err := r.row(row); err != nil {
				return nil, err
			}
		}
	} else if err := r.csvRows(text); err != nil {
		return nil, err
	}
	if len(r.records) == 0 {
		return nil, valueError("Source contains no eligible records")
	}
	sort.Slice(r.records, func(i, j int) bool { return r.records[i].id < r.records[j].id })
	return r.records, nil
}

func (r *recordReader) csvRows(text string) error { return csvRows(text, r.row) }

// csvRows is connectors._csv_rows plus read_source's width check: it hands each
// row to each, in order, and stops at the first failure.
func csvRows(text string, each func(any) error) error {
	malformed := valueError("Malformed or oversized CSV field; narrow fields or use JSONL")
	reader := newCSVReader(text)
	headers, _, err := reader.record()
	if errors.Is(err, errCSV) {
		return malformed
	}
	seen := map[string]bool{}
	for _, name := range headers {
		if pyStripSpace(name) == "" || seen[name] {
			return valueError("CSV requires unique, nonempty column names")
		}
		seen[name] = true
	}
	if len(headers) == 0 {
		return valueError("CSV requires unique, nonempty column names")
	}
	for {
		fields, ok, err := reader.record()
		if errors.Is(err, errCSV) {
			return malformed
		}
		if !ok {
			return nil
		}
		if len(fields) == 0 {
			continue // DictReader skips blank lines
		}
		if len(fields) != len(headers) {
			return valueError("CSV row width does not match its header")
		}
		row := newOmap()
		for i, name := range headers {
			row.set(name, fields[i])
		}
		if err := each(row); err != nil {
			return err
		}
	}
}

// snapshot is SourceStore.snapshot.
func (s sourceStore) snapshot(u *uploadSource, tenant string, records []sourceRecord) (object, error) {
	var lines []byte
	for _, record := range records {
		content := canonical(record.content)
		encoded, err := encode(content)
		if err != nil {
			return nil, err
		}
		line, err := encode(object{"external_id": record.id, "content": content, "sha256": sha(encoded)})
		if err != nil {
			return nil, err
		}
		lines = append(append(lines, line...), '\n')
	}
	return s.save("snapshots", object{
		"source":       u.sourceSpec(tenant),
		"revision":     object{"kind": u.kind},
		"record_count": jsonNumber(len(records)),
	}, map[string][]byte{"records.jsonl": lines})
}

// describe is source_api.describe plus SourceStore.summary.
func (s sourceStore) describe(manifest object) object {
	source := obj(manifest["source"])
	counts := manifest["counts"]
	if counts == nil {
		counts = object{"records": manifest["record_count"]}
	}
	evidence := manifest["evidence_kind"]
	if evidence == nil {
		evidence = source["evidence_kind"]
	}
	spec := obj(manifest["spec"])
	policy := obj(manifest["policy"])
	if p, ok := source["policy"]; ok {
		policy = obj(p)
	}
	name := source["name"]
	if _, ok := source["name"]; !ok {
		name = spec["name"]
	}
	folder, _ := s.folder(str(manifest["kind"]), str(manifest["id"]))
	out := object{
		"id": manifest["id"], "kind": manifest["kind"], "path": folder, "counts": counts,
		"evidence_kind": evidence, "files": manifest["files"], "revision": manifest["revision"],
		"checks": manifest["checks"],
		"name":   name, "project": policy["project"], "source_kind": source["kind"],
		"metric": spec["metric"], "group_counts": manifest["group_counts"],
	}
	if manifest["reviewed_upload"] == true {
		out["reviewed_upload"] = true
	}
	if review := obj(manifest["training_review"]); manifest["training_review"] != nil {
		out["training_review"] = pick(review, "source_dataset", "added", "version")
	}
	if variants := obj(manifest["training_variants"]); manifest["training_variants"] != nil {
		out["training_variants"] = pick(variants, "added", "recipe", "source_dataset")
	}
	return out
}

func pick(from object, keys ...string) object {
	out := object{}
	for _, key := range keys {
		out[key] = from[key]
	}
	return out
}

func (a *api) importSource(w http.ResponseWriter, r *http.Request, ws workspace) {
	// A declared length is not trusted or acted on early: Python reads up to the
	// limit before refusing, which also keeps the connection reusable.
	raw, err := io.ReadAll(io.LimitReader(r.Body, maxImportRequest+1))
	if err != nil {
		// The client went away mid-upload. Nothing has been written yet.
		reject(w, 400, "Could not read the request body")
		return
	}
	if len(raw) > maxImportRequest {
		reject(w, 413, "Import request exceeds 2 MiB")
		return
	}
	upload, ok := parseUpload(raw)
	if !ok {
		reject(w, 422, "Invalid import fields or missing data-use approval")
		return
	}
	if errs := upload.checkSpec(); len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	records, err := readUploadedRecords(upload)
	if err != nil {
		sourceError(w, err)
		return
	}
	store := a.sources(ws)
	manifest, err := store.snapshot(upload, ws.tenant, records)
	if err != nil {
		sourceError(w, err)
		return
	}
	respond(w, 201, store.describe(manifest))
}

// sourceError reports what Python's handlers do: a ValueError is a 422, a
// missing file a 404 and anything else an unhandled 500.
func sourceError(w http.ResponseWriter, err error) {
	var e apiError
	switch {
	case errors.As(err, &e):
		reject(w, e.code, e.message)
	case errors.Is(err, fs.ErrNotExist):
		reject(w, 404, "Resource not found")
	default:
		http.Error(w, "Internal Server Error", 500)
	}
}
