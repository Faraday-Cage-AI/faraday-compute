package main

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"reflect"
	"slices"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
	"golang.org/x/text/cases"
)

const maxTraceExports = 1000

// uuid5 matches Python's uuid.uuid5 with the URL namespace.
func uuid5(name string) string {
	namespace := [16]byte{0x6b, 0xa7, 0xb8, 0x11, 0x9d, 0xad, 0x11, 0xd1, 0x80, 0xb4, 0x00, 0xc0, 0x4f, 0xd4, 0x30, 0xc8}
	sum := sha1.Sum(append(namespace[:], name...))
	b := sum[:16]
	b[6] = b[6]&0x0f | 0x50
	b[8] = b[8]&0x3f | 0x80
	h := hex.EncodeToString(b)
	return h[:8] + "-" + h[8:12] + "-" + h[12:16] + "-" + h[16:20] + "-" + h[20:]
}

type traceExport struct {
	name string
	ids  []string
}

func parseExport(body object) (traceExport, validationErrors) {
	var errs validationErrors
	var spec traceExport
	spec.name, _ = text(&errs, body, "name", true, 0, 1<<30, nameShape)
	raw, present := body["trace_ids"]
	switch list, isList := raw.([]any); {
	case !present:
		errs.add("missing", "trace_ids")
	case !isList:
		errs.add("list_type", "trace_ids")
	case len(list) < 1:
		errs.add("too_short", "trace_ids")
	case len(list) > 100:
		errs.add("too_long", "trace_ids")
	default:
		for i, item := range list {
			s, isString := item.(string)
			if !isString {
				errs.add("uuid_type", "trace_ids", i)
				continue
			}
			id := traceUUID(s)
			if id == "" {
				errs.add("uuid_parsing", "trace_ids", i)
				continue
			}
			spec.ids = append(spec.ids, id)
		}
	}
	extras(&errs, body, "name", "trace_ids")
	if len(errs) == 0 {
		seen := map[string]bool{}
		for _, id := range spec.ids {
			if seen[id] {
				errs.add("value_error")
				break
			}
			seen[id] = true
		}
	}
	slices.Sort(spec.ids)
	return spec, errs
}

// exportContent verifies every selected trace and assembles the reviewed
// snapshot. It mirrors TraceService._export_content, in the same order, so
// the same trace set produces the same digest.
func exportContent(ctx context.Context, q database.Queries, name string, ids []string) (object, error) {
	var records []object
	for _, id := range ids {
		record, err := readTrace(ctx, q, id)
		if err != nil {
			return nil, err
		}
		records = append(records, record)
	}
	for _, record := range records {
		if record["status"] != "approved" {
			return nil, traceConflict("Every exported trace must be approved, unexpired and not withdrawn")
		}
	}
	var boundaries []any
	var tasks []any
	var inputs []string
	digests := make([]any, 0, len(records))
	lineage := make([]any, 0, len(records))
	for _, record := range records {
		body := obj(record["body"])
		if digest(body) != record["digest"] {
			return nil, corruptTrace
		}
		policy := obj(obj(body["consent"])["policy"])
		uses, _ := policy["allowed_uses"].([]any)
		if !slices.Contains(uses, any("training")) || !slices.Contains(uses, any("evaluation")) {
			return nil, traceConflict("Export requires permission for both training and evaluation")
		}
		boundaries = append(boundaries, []any{body["workflow"], body["evidence_kind"], policy})
		if record["comparison"] != nil {
			return nil, traceConflict(comparisonBoundary)
		}
		task, err := workflowTask(record, obj(record["review"]))
		if err != nil {
			return nil, err
		}
		tasks = append(tasks, task)
		inputs = append(inputs, cases.Fold().String(strings.Join(strings.Fields(str(task["input"])), " ")))
		digests = append(digests, record["digest"])
		lineage = append(lineage, object{"id": record["id"], "digest": record["digest"], "review": record["review"]})
	}
	for _, boundary := range boundaries[1:] {
		if !reflect.DeepEqual(boundary, boundaries[0]) {
			return nil, traceConflict("Export one workflow, evidence kind and identical data-use policy at a time")
		}
	}
	seen := map[string]bool{}
	for _, input := range inputs {
		if seen[input] {
			return nil, traceConflict("Select one reviewed trace per input before exporting")
		}
		seen[input] = true
	}
	first := boundaries[0].([]any)
	spec := object{
		"name": name, "evidence_kind": first[1], "policy": first[2],
		"source_ref": "trace-export:" + digest(digests),
		"format":     "tasks", "train_fraction": json.Number("0.6"), "dev_fraction": json.Number("0.2"),
		"split_seed": "faraday-workflow-v1",
	}
	return object{"spec": spec, "tasks": tasks, "lineage": lineage}, nil
}

func (a *api) exportTraces(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	body, errs, ok := decodeJSONObject(w, r)
	if !ok {
		return
	}
	var spec traceExport
	if errs == nil {
		spec, errs = parseExport(body)
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	actor := actorOf(p)
	var receipt object
	err := a.db.Write(r.Context(), ws.schema, func(q database.Queries) error {
		ctx := r.Context()
		if err := checkTraceState(ctx, q, ws.tenant); err != nil {
			return err
		}
		if _, err := expireTraces(ctx, q, maxTraceRecords, "retention"); err != nil {
			return err
		}
		content, err := exportContent(ctx, q, spec.name, spec.ids)
		if err != nil {
			return err
		}
		sum := digest(content)
		receipt = object{"id": uuid5("faraday-traces:" + sum), "digest": sum, "trace_ids": spec.ids}
		var exists bool
		if err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM trace_exports WHERE id=$1)", receipt["id"]).Scan(&exists); err != nil {
			return err
		}
		if !exists {
			var total int
			if err := q.QueryRow(ctx, "SELECT COUNT(*) FROM trace_exports").Scan(&total); err != nil {
				return err
			}
			if total >= maxTraceExports {
				return traceConflict("Export capacity reached; operator maintenance is required before new exports")
			}
		}
		ids, _ := json.Marshal(spec.ids)
		inserted, err := q.Exec(ctx, "INSERT INTO trace_exports(id,name,created_at,digest,trace_ids) VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING",
			receipt["id"], spec.name, timestamp(time.Now()), sum, string(ids))
		if err != nil {
			return err
		}
		if inserted.RowsAffected() > 0 {
			for _, id := range spec.ids {
				if err := traceEvent(ctx, q, id, "exported", actor, object{"export_id": receipt["id"]}); err != nil {
					return err
				}
			}
		}
		return nil
	})
	traceResult(w, 201, receipt, err)
}

func (a *api) downloadExport(w http.ResponseWriter, r *http.Request, ws workspace, p principal, raw string) {
	id, ok := pathTraceID(w, raw)
	if !ok {
		return
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	actor := actorOf(p)
	var archive []byte
	err := a.db.Write(r.Context(), ws.schema, func(q database.Queries) error {
		ctx := r.Context()
		if err := checkTraceState(ctx, q, ws.tenant); err != nil {
			return err
		}
		if _, err := expireTraces(ctx, q, maxTraceRecords, "retention"); err != nil {
			return err
		}
		rows, err := traceRows(ctx, q, "SELECT id,name,digest,trace_ids FROM trace_exports WHERE id=$1", id)
		if err != nil {
			return err
		}
		if len(rows) == 0 {
			return pgx.ErrNoRows
		}
		row := rows[0]
		var ids []string
		if json.Unmarshal([]byte(str(row["trace_ids"])), &ids) != nil {
			return traceConflict("Export integrity check failed")
		}
		content, err := exportContent(ctx, q, str(row["name"]), ids)
		if err != nil {
			return err
		}
		if digest(content) != row["digest"] {
			return traceConflict("Export integrity check failed")
		}
		archive, err = exportArchive(content, id, str(row["digest"]))
		if err != nil {
			return err
		}
		// Authorize this exact ZIP in the consent transaction.
		_, err = q.Exec(ctx, "INSERT INTO download_authorizations(tenant,kind,artifact_id,filename,actor,authorized_at) VALUES($1,'trace_exports',$2,$3,$4,$5)",
			ws.tenant, id, "traces-"+id+".zip", actor, timestamp(time.Now()))
		return err
	})
	var conflict traceConflict
	var failure apiError
	switch {
	case err == nil:
		w.Header().Set("Content-Type", "application/zip")
		w.Header().Set("Content-Disposition", `attachment; filename="traces-`+id+`.zip"`)
		// The workspace middleware already sets no-store, which Python keeps.
		w.Header().Set("Content-Length", fmt.Sprint(len(archive)))
		w.Write(archive)
	case errors.As(err, &conflict), errors.As(err, &failure), errors.Is(err, pgx.ErrNoRows):
		traceResult(w, 200, nil, err)
	default:
		reject(w, 503, "Could not authorize this export. Check operator storage.")
	}
}

func exportArchive(content object, id, sum string) ([]byte, error) {
	var out bytes.Buffer
	archive := zip.NewWriter(&out)
	add := func(name string, data []byte) error {
		entry, err := archive.CreateHeader(&zip.FileHeader{Name: name, Method: zip.Deflate, Modified: time.Now()})
		if err != nil {
			return err
		}
		_, err = entry.Write(data)
		return err
	}
	indented := func(value any) []byte {
		var b bytes.Buffer
		enc := json.NewEncoder(&b)
		enc.SetEscapeHTML(false)
		enc.SetIndent("", "  ")
		enc.Encode(value)
		return bytes.TrimSuffix(b.Bytes(), []byte("\n"))
	}
	var tasks bytes.Buffer
	for _, task := range content["tasks"].([]any) {
		enc := json.NewEncoder(&tasks)
		enc.SetEscapeHTML(false)
		if err := enc.Encode(task); err != nil {
			return nil, err
		}
	}
	readme := "Reviewed trace snapshot. Contains private source content.\n" +
		"Build on the original operator: faraday env build environment.json tasks.jsonl --trace-export " + id + "\n" +
		"Enough independent business groups are required for every split.\n" +
		"These records are not independent quality evidence by themselves.\n" +
		"Withdrawal blocks future downloads and linked operator-managed use. Downloaded copies, " +
		"datasets, trained artifacts and backups require separate removal/review.\n" +
		"Export ID: " + id + "\nDigest: " + sum + "\n"
	for _, file := range []struct {
		name string
		data []byte
	}{
		{"environment.json", indented(content["spec"])},
		{"tasks.jsonl", tasks.Bytes()},
		{"lineage.json", indented(content["lineage"])},
		{"README.txt", []byte(readme)},
	} {
		if err := add(file.name, file.data); err != nil {
			return nil, err
		}
	}
	if err := archive.Close(); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}
