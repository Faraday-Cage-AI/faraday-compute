package main

import (
	"cmp"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strconv"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// Match source_api.workspace: pin the interleaved inventory before filtering,
// then verify only the requested page. Corrupt entries still consume slots.
func (s sourceStore) recent(kind string) ([]string, error) {
	entries, err := os.ReadDir(filepath.Join(s.dir, kind))
	if err != nil && !os.IsNotExist(err) {
		return nil, err
	}
	ids := []string{}
	stamps := map[string]int64{}
	for _, entry := range entries {
		id := entry.Name()
		if !policyHash.MatchString(id) {
			continue
		}
		ids = append(ids, id)
		if kind != "environments" {
			if info, err := entry.Info(); err == nil {
				stamps[id] = info.ModTime().UnixNano()
			}
		}
	}
	if kind != "environments" {
		slices.SortFunc(ids, func(a, b string) int { return cmp.Or(cmp.Compare(stamps[b], stamps[a]), cmp.Compare(b, a)) })
	}
	return ids, nil
}

func inventoryItem(m object) object {
	out := object{}
	for _, key := range []string{"id", "kind", "counts", "group_counts", "evidence_kind", "dataset_id", "metric", "tool_names"} {
		if v, ok := m[key]; ok {
			out[key] = v
		}
	}
	spec := obj(m["spec"])
	out["name"] = spec["name"]
	out["project"] = obj(m["policy"])["project"]
	if m["kind"] == "snapshots" {
		source := obj(m["source"])
		out["name"] = source["name"]
		out["project"] = obj(source["policy"])["project"]
		out["counts"] = object{"records": m["record_count"]}
		out["evidence_kind"] = source["evidence_kind"]
	} else if m["kind"] == "datasets" {
		out["metric"] = spec["metric"]
	}
	return out
}

func (a *api) inventory(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return
	}
	if !a.available(w) {
		return
	}
	store := a.sources(ws)
	errors := []object{}
	items := []object{}
	if r.URL.Path == "/v1/environments" {
		ids, err := store.recent("environments")
		if err != nil {
			reject(w, 503, unavailable.detail)
			return
		}
		for _, id := range ids[:min(len(ids), 200)] {
			m, err := store.load("environments", id)
			if err != nil || m["tool_names"] == nil || m["metric"] == nil || m["group_counts"] == nil {
				errors = append(errors, object{"id": id, "error": "Integrity check failed"})
				continue
			}
			item := inventoryItem(m)
			item["source_eligibility"] = a.inspectOpen(r.Context(), ws, store, m)
			items = append(items, item)
		}
		respond(w, 200, object{"items": items, "errors": errors, "truncated": len(ids) > 200})
		return
	}
	q := r.URL.Query()
	kind := q.Get("kind")
	offset, limit := 0, 200
	var err error
	if q.Has("offset") {
		offset, err = strconv.Atoi(q.Get("offset"))
	}
	if err == nil && q.Has("limit") {
		limit, err = strconv.Atoi(q.Get("limit"))
	}
	if err != nil || offset < 0 || limit < 1 || limit > 200 || q.Has("kind") && kind != "datasets" && kind != "snapshots" || q.Has("inventory") && !policyHash.MatchString(q.Get("inventory")) {
		reject(w, 422, "Invalid inventory page")
		return
	}
	var name string
	if err := a.db.Read(r.Context(), "control", func(q database.Queries) error {
		return q.QueryRow(r.Context(), "SELECT name FROM workspaces WHERE id=$1", ws.space).Scan(&name)
	}); err != nil {
		reject(w, 503, unavailable.detail)
		return
	}
	datasets, err := store.recent("datasets")
	if err != nil {
		reject(w, 503, unavailable.detail)
		return
	}
	snapshots, err := store.recent("snapshots")
	if err != nil {
		reject(w, 503, unavailable.detail)
		return
	}
	entries := make([][2]string, 0, len(datasets)+len(snapshots))
	for i := 0; i < max(len(datasets), len(snapshots)); i++ {
		if i < len(datasets) {
			entries = append(entries, [2]string{"datasets", datasets[i]})
		}
		if i < len(snapshots) {
			entries = append(entries, [2]string{"snapshots", snapshots[i]})
		}
	}
	revision := digest(entries)
	if q.Has("inventory") && q.Get("inventory") != revision {
		reject(w, 409, "Saved data changed. Refresh the workspace before loading more.")
		return
	}
	if kind != "" {
		entries = slices.DeleteFunc(entries, func(e [2]string) bool { return e[0] != kind })
	}
	start := min(offset, len(entries))
	end := start + min(limit, len(entries)-start)
	for _, e := range entries[start:end] {
		m, err := store.load(e[0], e[1])
		if err != nil {
			errors = append(errors, object{"id": e[1], "kind": e[0], "error": "Integrity check failed"})
			continue
		}
		items = append(items, inventoryItem(m))
	}
	var next any
	if end < len(entries) {
		next = end
	}
	respond(w, 200, object{"tenant": ws.tenant, "workspace_name": name, "workspace_role": p.role, "artifacts": items, "errors": errors, "inventory": revision, "total": len(entries), "offset": offset, "limit": limit, "next_offset": next, "truncated": next != nil})
}
