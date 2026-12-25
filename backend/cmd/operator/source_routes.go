package main

import (
	"bufio"
	"context"
	"crypto/md5"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"golang.org/x/text/cases"
)

// The /v1/data routes that read and write the artifact store: source_api's
// import_source, artifact, download and preview, with SourceEligibility.

var (
	artifactRoute = regexp.MustCompile(`^/v1/data/artifacts/([^/]+)/([^/]+)(?:/files/([^/]+))?$`)
	previewRoute  = regexp.MustCompile(`^/v1/data/snapshots/([^/]+)/preview$`)
)

// sources returns the workspace's artifact store. Home keeps its tenant under
// the data directory, and every other workspace under workspaces/<id>.
func (a *api) sources(ws workspace) sourceStore {
	dir := filepath.Join(a.dataDir, ws.tenant, "sources")
	if ws.space != "home" {
		dir = filepath.Join(a.dataDir, "workspaces", ws.space, ws.tenant, "sources")
	}
	if cached, ok := a.stores.Load(dir); ok {
		return cached.(sourceStore)
	}
	store, _ := a.stores.LoadOrStore(dir, newSourceStore(dir))
	return store.(sourceStore)
}

func (a *api) data(w http.ResponseWriter, r *http.Request, ws workspace, p principal) bool {
	path := r.URL.Path
	switch {
	case path == "/v1/data/synthetic-examples":
		if r.Method != "POST" {
			methodNotAllowed(w, "POST")
		} else {
			syntheticPreview(w, r)
		}
	case r.Method == "POST" && path == "/v1/data/imports":
		a.importSource(w, r, ws)
	case r.Method == "POST" && path == "/v1/data/datasets":
		a.buildDataset(w, r, ws)
	case r.Method == "GET" && artifactRoute.MatchString(path):
		m := artifactRoute.FindStringSubmatch(path)
		if m[3] == "" {
			a.artifact(w, r, ws, m[1], m[2])
		} else {
			a.download(w, r, ws, p, m[1], m[2], m[3])
		}
	case r.Method == "GET" && previewRoute.MatchString(path):
		a.preview(w, r, ws, previewRoute.FindStringSubmatch(path)[1])
	case path == "/v1/data/imports" || path == "/v1/data/datasets":
		methodNotAllowed(w, "POST")
	case artifactRoute.MatchString(path) || previewRoute.MatchString(path):
		methodNotAllowed(w, "GET")
	default:
		return false
	}
	return true
}

// methodNotAllowed is the 405 FastAPI sends for a known path.
func methodNotAllowed(w http.ResponseWriter, allow string) {
	w.Header().Set("Allow", allow)
	reject(w, 405, "Method Not Allowed")
}

func truthy(v any) bool {
	switch t := v.(type) {
	case nil:
		return false
	case bool:
		return t
	case string:
		return t != ""
	case object:
		return len(t) > 0
	case []any:
		return len(t) > 0
	case fmt.Stringer:
		f, err := strconv.ParseFloat(t.String(), 64)
		return err != nil || f != 0
	}
	return true
}

// Eligibility results, as SourceEligibility._result builds them.
func sourceResult(state, reason string) object {
	return object{
		"state": state, "usable": state == "eligible" || state == "independent",
		"reason": reason, "traces": []any{}, "expires_at": nil,
	}
}

// storageError marks a failure Python reports as "unavailable", as opposed to
// lineage that no longer checks out, which it reports as "blocked".
type storageError struct{ error }

func lineageFailure(err error) error {
	var e apiError
	if errors.As(err, &e) {
		return err
	}
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.EIO) {
		return storageError{err}
	}
	return err
}

// importStatus is SourceEligibility._import_status.
func importStatus(ctx context.Context, q database.Queries, tenant string, store sourceStore, manifest object) (object, error) {
	kind := str(manifest["kind"])
	if kind == "environments" && truthy(manifest["dataset_id"]) {
		var withdrawn bool
		if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM withdrawn_uploads WHERE tenant=$1)", tenant).Scan(&withdrawn); err != nil {
			return nil, storageError{err}
		}
		if withdrawn {
			id, ok := manifest["dataset_id"].(string)
			if !ok {
				return nil, malformed
			}
			parent, err := store.metadata("datasets", id)
			if err != nil {
				return nil, lineageFailure(err)
			}
			manifest, kind = parent, "datasets"
		}
	}
	var snapshots []string
	switch kind {
	case "snapshots":
		id, ok := manifest["id"].(string)
		if !ok {
			return nil, malformed
		}
		snapshots = []string{id}
	case "datasets":
		list, ok := obj(manifest["spec"])["snapshot_ids"].([]any)
		if !ok {
			return nil, malformed
		}
		for _, item := range list {
			id, ok := item.(string)
			if !ok {
				return nil, malformed
			}
			snapshots = append(snapshots, id)
		}
	}
	if len(snapshots) > 0 {
		var withdrawn bool
		if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM withdrawn_uploads WHERE tenant=$1 AND snapshot_id = ANY($2))", tenant, snapshots).Scan(&withdrawn); err != nil {
			return nil, storageError{err}
		}
		if withdrawn {
			return sourceResult("blocked", "Approval for this upload was withdrawn. New uses and downloads are blocked."), nil
		}
	}
	return sourceResult("independent", "Independent import. No live inbox consent link is available."), nil
}

// inspectSource is SourceEligibility.inspect with a connection already open.
func inspectSource(ctx context.Context, q database.Queries, tenant string, store sourceStore, manifest object) object {
	var result object
	var err error
	switch spec := manifest["spec"]; {
	case truthy(manifest["trace_source"]):
		// Linked trace approvals are still checked by the Python operator.
		return sourceResult("unavailable", "Source approval for trace-linked data is checked by the Python operator.")
	case spec != nil && !isObject(spec):
		err = malformed
	case strings.HasPrefix(str(obj(spec)["source_ref"]), "trace-export:"):
		return sourceResult("blocked", "Trace source link is missing. Rebuild from the original inbox.")
	default:
		result, err = importStatus(ctx, q, tenant, store, manifest)
	}
	var storage storageError
	switch {
	case err == nil:
		return result
	case errors.As(err, &storage):
		return sourceResult("unavailable", "Source approval cannot be checked. Retry when storage is available.")
	default:
		return sourceResult("blocked", "Source lineage or approval changed. Rebuild from reviewed traces.")
	}
}

func isObject(v any) bool { _, ok := v.(object); return ok }

// inspectOpen is inspect() with no connection yet: it reads in its own
// transaction and reports storage trouble as an unavailable result. Unlike
// inspectSource it checks linked trace approvals, so the read-only views match
// Python; downloads keep using inspectSource and fail closed for those sources.
func (a *api) inspectOpen(ctx context.Context, ws workspace, store sourceStore, manifest object) object {
	var result object
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		result = inspectSource(ctx, q, ws.tenant, store, manifest)
		if truthy(manifest["trace_source"]) {
			result = inspectTraceSource(ctx, q, ws.tenant, manifest)
		}
		return nil
	})
	if err != nil {
		return sourceResult("unavailable", "Source approval cannot be checked. Retry when storage is available.")
	}
	return result
}

// followUpOptions is follow_ups.follow_up_options.
func followUpOptions(store sourceStore, manifest object) (object, error) {
	files, _ := manifest["files"].(object)
	counts := obj(manifest["counts"])
	total := 0
	for _, n := range counts {
		total += number(n)
	}
	if !truthy(manifest["reviewed_upload"]) || obj(manifest["spec"])["metric"] != "exact_match" || files["train.dpo.jsonl"] != nil || total >= 1000 {
		return object{}, nil
	}
	const name = "train.sft.jsonl"
	folder, err := store.folder("datasets", str(manifest["id"]))
	if err != nil {
		return nil, err
	}
	content, err := os.ReadFile(filepath.Join(folder, name))
	if err != nil {
		return nil, err
	}
	if files[name] == nil {
		return nil, apiError{404, "Resource not found"}
	}
	if sha(content) != files[name] {
		return nil, conflict("Check the training file before reviewing replies")
	}
	if !utf8.Valid(content) {
		return nil, valueError("Invalid training file")
	}
	var train []object
	for _, line := range pySplitLines(string(content)) {
		row, ok := strictJSON(line)
		if !ok {
			return nil, valueError("%s", pyJSONMessage(line))
		}
		train = append(train, obj(row))
	}
	if replyTargets(train) {
		return object{"follow_ups_available": true}, nil
	}
	return object{}, nil
}

func normalizeText(s string) string {
	return cases.Fold().String(strings.Join(pyFields(s), " "))
}

// structuredText is reviewed_uploads.structured.
func structuredText(text string) bool {
	if !strings.HasPrefix(text, "{") && !strings.HasPrefix(text, "[") {
		return false
	}
	value, ok := strictJSON(text)
	if !ok {
		return false
	}
	switch value.(type) {
	case object, []any:
		return true
	}
	return false
}

// replyTargets is follow_ups.reply_targets.
func replyTargets(train []object) bool {
	replies := map[string]bool{}
	for _, row := range train {
		replies[normalizeText(str(row["completion"]))] = true
	}
	if len(replies)*2 <= len(train) {
		return false
	}
	for _, row := range train {
		reply := str(row["completion"])
		if structuredText(reply) || len(pyFields(reply)) < 3 || !strings.ContainsFunc(reply, unicode.IsLetter) {
			return false
		}
	}
	return true
}

// artifactView is source_api.artifact: the verified manifest, the flags a
// reviewed upload advertises, and the current source eligibility.
func (a *api) artifactView(ctx context.Context, ws workspace, store sourceStore, kind, identifier string) (object, error) {
	manifest, err := store.load(kind, identifier)
	if err != nil {
		return nil, err
	}
	view := object{}
	for key, value := range manifest {
		view[key] = value
	}
	if truthy(manifest["reviewed_upload"]) {
		view["withdrawal_supported"] = true
		options, err := followUpOptions(store, manifest)
		if err != nil {
			return nil, err
		}
		for key, value := range options {
			view[key] = value
		}
	}
	view["source_eligibility"] = a.inspectOpen(ctx, ws, store, manifest)
	return view, nil
}

func (a *api) artifact(w http.ResponseWriter, r *http.Request, ws workspace, kind, identifier string) {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	view, err := a.artifactView(r.Context(), ws, a.sources(ws), kind, identifier)
	if errors.Is(err, fs.ErrNotExist) {
		reject(w, 404, "Artifact not found")
		return
	}
	if err != nil {
		sourceError(w, err)
		return
	}
	respond(w, 200, view)
}

// starletteETag matches FileResponse: md5 of "<st_mtime>-<st_size>".
func starletteETag(info os.FileInfo) string {
	// Python computes sec + nsec * 1e-9; the conversion stops Go fusing the multiply and add.
	seconds := float64(float64(info.ModTime().Nanosecond())*1e-9) + float64(info.ModTime().Unix())
	sum := md5.Sum([]byte(formatFloat(seconds) + "-" + strconv.FormatInt(info.Size(), 10)))
	return `"` + hex.EncodeToString(sum[:]) + `"`
}

func (a *api) download(w http.ResponseWriter, r *http.Request, ws workspace, p principal, kind, identifier, filename string) {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	ctx, store := r.Context(), a.sources(ws)
	view, err := a.artifactView(ctx, ws, store, kind, identifier)
	if errors.Is(err, fs.ErrNotExist) {
		reject(w, 404, "Artifact not found")
		return
	}
	if err != nil {
		sourceError(w, err)
		return
	}
	if files, _ := view["files"].(object); filename != "manifest.json" && files[filename] == nil {
		reject(w, 404, "Artifact file not found")
		return
	}
	actor := actorOf(p)
	err = a.db.Write(ctx, ws.schema, func(q database.Queries) error {
		status := inspectSource(ctx, q, ws.tenant, store, view)
		if truthy(view["trace_source"]) {
			status = inspectTraceSource(ctx, q, ws.tenant, view)
		}
		if status["usable"] != true {
			return conflict(str(status["reason"]))
		}
		if _, err := q.Exec(ctx, "INSERT INTO download_authorizations(tenant,kind,artifact_id,filename,actor,authorized_at) VALUES($1,$2,$3,$4,$5,$6)",
			ws.tenant, kind, identifier, filename, actor, timestamp(time.Now())); err != nil {
			return err
		}
		// Each linked trace records that its data left the operator.
		traces, _ := status["traces"].([]any)
		for _, item := range traces {
			detail := object{"artifact_id": view["id"], "file": filename}
			if err := traceEvent(ctx, q, str(obj(item)["id"]), "artifact_download_authorized", actor, detail); err != nil {
				return err
			}
		}
		return nil
	})
	var denied apiError
	switch {
	case errors.As(err, &denied):
		reject(w, denied.code, denied.message)
		return
	case err != nil:
		reject(w, 503, "Could not authorize the download; check operator storage")
		return
	}
	folder, _ := store.folder(kind, identifier)
	f, err := os.OpenFile(filepath.Join(folder, filename), os.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if err != nil {
		http.Error(w, "Internal Server Error", 500)
		return
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() {
		http.Error(w, "Internal Server Error", 500)
		return
	}
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("Content-Disposition", `attachment; filename="`+filename+`"`)
	w.Header().Set("ETag", starletteETag(info))
	http.ServeContent(w, r, filename, info.ModTime(), f)
}

// previewJSON is json.dumps(value, ensure_ascii=False) for a parsed value.
func previewJSON(v any) string {
	var b strings.Builder
	var write func(any)
	write = func(v any) {
		switch t := v.(type) {
		case string:
			b.WriteByte('"')
			for _, c := range t {
				switch {
				case c == '"':
					b.WriteString(`\"`)
				case c == '\\':
					b.WriteString(`\\`)
				case c == '\n':
					b.WriteString(`\n`)
				case c == '\r':
					b.WriteString(`\r`)
				case c == '\t':
					b.WriteString(`\t`)
				case c == '\b':
					b.WriteString(`\b`)
				case c == '\f':
					b.WriteString(`\f`)
				case c < 0x20:
					fmt.Fprintf(&b, `\u%04x`, c)
				default:
					b.WriteRune(c)
				}
			}
			b.WriteByte('"')
		case []any:
			b.WriteByte('[')
			for i, item := range t {
				if i > 0 {
					b.WriteString(", ")
				}
				write(item)
			}
			b.WriteByte(']')
		case *omap:
			b.WriteByte('{')
			for i, key := range t.keys {
				if i > 0 {
					b.WriteString(", ")
				}
				write(key)
				b.WriteString(": ")
				write(t.vals[key])
			}
			b.WriteByte('}')
		default:
			b.WriteString(pyDumps(v))
		}
	}
	write(v)
	return b.String()
}

func valueKind(v any) string {
	switch v.(type) {
	case nil:
		return "null"
	case *omap:
		return "object"
	case []any:
		return "array"
	case bool:
		return "boolean"
	case pyInt, pyFloat:
		return "number"
	}
	return "string"
}

var previewRoles = []struct {
	role    string
	aliases []string
}{
	{"input_field", []string{"input", "prompt", "question", "request", "instruction"}},
	{"target_field", []string{"expected", "answer", "completion", "corrected_output"}},
	{"group_field", []string{"entity", "entity_id", "group_id", "order_id"}},
	{"rejected_field", []string{"rejected", "original_output"}},
}

// previewSource is source_preview.preview_source.
func previewSource(store sourceStore, identifier string) (object, error) {
	manifest, err := store.load("snapshots", identifier)
	if err != nil {
		return nil, err
	}
	folder, _ := store.folder("snapshots", identifier)
	f, err := os.Open(filepath.Join(folder, "records.jsonl"))
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var rows []any
	reader := bufio.NewReader(f)
	for len(rows) < 50 {
		line, err := reader.ReadString('\n')
		if err != nil && err != io.EOF {
			return nil, err
		}
		if line != "" {
			record, perr := parseStrict([]byte(line))
			if perr != nil {
				return nil, valueError("%s", pyJSONMessage(line))
			}
			entry, ok := record.(*omap)
			if !ok {
				return nil, valueError("Invalid artifact file inventory")
			}
			content, _ := entry.get("content")
			rows = append(rows, content)
		}
		if err == io.EOF {
			break
		}
	}
	var paths []string
	types := map[string]map[string]bool{}
	var walk func(value any, prefix string, depth int)
	walk = func(value any, prefix string, depth int) {
		m, ok := value.(*omap)
		if !ok || depth > 5 {
			return
		}
		for _, key := range m.keys {
			if strings.Contains(key, ".") {
				continue // a literal dot cannot be addressed by the field-path syntax
			}
			path := prefix + key
			if types[path] == nil && len(types) >= 100 {
				continue
			}
			if types[path] == nil {
				types[path] = map[string]bool{}
				paths = append(paths, path)
			}
			item := m.vals[key]
			types[path][valueKind(item)] = true
			if _, nested := item.(*omap); nested {
				walk(item, path+".", depth+1)
			}
		}
	}
	for _, row := range rows {
		walk(row, "", 0)
	}
	sortedTypes := func(path string) []string {
		out := make([]string, 0, len(types[path]))
		for kind := range types[path] {
			out = append(out, kind)
		}
		sort.Strings(out)
		return out
	}
	suggestions := object{}
	for _, role := range previewRoles {
		var matches []string
		for _, path := range paths {
			last := path[strings.LastIndex(path, ".")+1:]
			if slices.Contains(role.aliases, strings.ToLower(last)) {
				matches = append(matches, path)
			}
		}
		if len(matches) == 1 {
			suggestions[role.role] = matches[0]
		}
	}
	if target, ok := suggestions["target_field"].(string); ok {
		metric := "exact_match"
		if len(types[target]) > 0 && types[target]["string"] == false && types[target]["number"] == false &&
			types[target]["boolean"] == false && types[target]["null"] == false {
			metric = "json_match"
		}
		suggestions["metric"] = metric
	}
	sample := []any{}
	for _, row := range rows[:min(5, len(rows))] {
		cells := object{}
		for _, path := range paths {
			value := row
			for part := range strings.SplitSeq(path, ".") {
				if m, ok := value.(*omap); ok {
					value, _ = m.get(part)
				} else {
					value = nil
				}
			}
			cell, ok := value.(string)
			if !ok {
				cell = previewJSON(value)
			}
			if r := []rune(cell); len(r) > 500 {
				cell = string(r[:500])
			}
			cells[path] = cell
		}
		sample = append(sample, cells)
	}
	fields := []any{}
	for _, path := range paths {
		fields = append(fields, object{"path": path, "types": toAny(sortedTypes(path))})
	}
	return object{
		"id": identifier, "record_count": manifest["record_count"], "sampled_records": len(rows),
		"fields": fields, "sample": sample, "suggestions": suggestions,
		"limits": object{"profile_records": 50, "display_records": 5, "fields": 100, "cell_characters": 500},
		"note":   "Sample-based suggestions. Review mappings and entity groups before building.",
	}, nil
}

func (a *api) preview(w http.ResponseWriter, r *http.Request, ws workspace, identifier string) {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	store := a.sources(ws)
	manifest, err := store.metadata("snapshots", identifier)
	if err == nil {
		status := a.inspectOpen(r.Context(), ws, store, manifest)
		if status["usable"] != true {
			reject(w, 409, str(status["reason"]))
			return
		}
		var result object
		if result, err = previewSource(store, identifier); err == nil {
			respond(w, 200, result)
			return
		}
	}
	if errors.Is(err, fs.ErrNotExist) {
		reject(w, 404, "Source snapshot not found")
		return
	}
	sourceError(w, err)
}
