"""Small, verified previews and conservative field suggestions. No model calls."""

import json

from .source_data import SourceStore


def preview_source(store: SourceStore, identifier: str) -> dict:
    manifest = store.load("snapshots", identifier)
    rows = []
    with (store.directory / "snapshots" / identifier / "records.jsonl").open() as handle:
        for line in handle:
            rows.append(json.loads(line)["content"])
            if len(rows) == 50:
                break
    fields = {}

    def walk(value, prefix="", depth=0):
        if not isinstance(value, dict) or depth > 5:
            return
        for key, item in value.items():
            if not isinstance(key, str) or "." in key:
                continue  # A literal dot cannot be addressed by the dataset field-path syntax.
            path = prefix + key
            if path not in fields and len(fields) >= 100:
                continue
            kind = (
                "null"
                if item is None
                else "object"
                if isinstance(item, dict)
                else "array"
                if isinstance(item, list)
                else "boolean"
                if isinstance(item, bool)
                else "number"
                if isinstance(item, (int, float))
                else "string"
            )
            fields.setdefault(path, set()).add(kind)
            if isinstance(item, dict):
                walk(item, path + ".", depth + 1)

    for row in rows:
        walk(row)
    suggestions = {}
    for role, aliases in {
        "input_field": {"input", "prompt", "question", "request", "instruction"},
        "target_field": {"expected", "answer", "completion", "corrected_output"},
        "group_field": {"entity", "entity_id", "group_id", "order_id"},
        "rejected_field": {"rejected", "original_output"},
    }.items():
        matches = [key for key in fields if key.split(".")[-1].lower() in aliases]
        if len(matches) == 1:
            suggestions[role] = matches[0]
    target = suggestions.get("target_field")
    if target:
        suggestions["metric"] = (
            "json_match" if fields[target] <= {"object", "array"} else "exact_match"
        )
    sample = []
    for row in rows[:5]:
        cells = {}
        for path in fields:
            value = row
            for part in path.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            cells[path] = (
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            )[:500]
        sample.append(cells)
    return {
        "id": identifier,
        "record_count": manifest["record_count"],
        "sampled_records": len(rows),
        "fields": [{"path": key, "types": sorted(value)} for key, value in fields.items()],
        "sample": sample,
        "suggestions": suggestions,
        "limits": {
            "profile_records": 50,
            "display_records": 5,
            "fields": 100,
            "cell_characters": 500,
        },
        "note": "Sample-based suggestions. Review mappings and entity groups before building.",
    }
