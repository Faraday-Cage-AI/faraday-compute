"""Refresh or check the operator route inventory in docs/operator-inventory/.

    uv run python scripts/operator_inventory.py --check   # check routes and field names
    uv run python scripts/operator_inventory.py --write   # refresh OpenAPI and Go fields

The app needs a migrated scratch Postgres (FARADAY_DATABASE_URL) and an operator token
(FARADAY_API_TOKEN, at least 32 characters). Never point it at a shared database.
It always exports the default home operator: local LoRA, managed profile and private
MCP settings from the environment are cleared so they cannot add or hide routes.
--write updates openapi.json and the Go validation fields. Edit routes.json by hand
to keep, replace or retire routes. --check lists the routes to add or remove.
"""

import json
import re
import sys
from dataclasses import replace
from pathlib import Path

from fastapi.routing import APIRoute

from faraday_compute.api import create_app
from faraday_compute.config import Settings
from faraday_compute.validation import schema_fields

FOLDER = Path(__file__).resolve().parents[1] / "docs" / "operator-inventory"
GO_FIELDS = FOLDER.parents[1] / "backend" / "cmd" / "operator" / "schema_fields.go"
METHODS = {"get", "post", "put", "patch", "delete"}


def operations(spec):
    return {
        f"{method.upper()} {path}"
        for path, item in spec["paths"].items()
        for method in item
        if method in METHODS
    }


def handlers(routes, prefix=""):
    """Handler of every API route. Included routers are nested lazily in this FastAPI."""
    for route in routes:
        if isinstance(route, APIRoute):
            path = re.sub(r"\{([^}:]+):[^}]+\}", r"{\1}", prefix + route.path)
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield (
                    f"{method} {path}",
                    f"{route.endpoint.__module__}:{route.endpoint.__qualname__}",
                )
        elif hasattr(route, "original_router"):
            yield from handlers(route.original_router.routes, prefix + route.include_context.prefix)


def go_fields(spec):
    keys = [json.dumps(name) + ":" for name in sorted(schema_fields(spec))]
    width = max(map(len, keys)) + 1
    rows = "".join(f"\t{key:<{width}}true,\n" for key in keys)
    return (
        """// Code generated from docs/operator-inventory/openapi.json; DO NOT EDIT.
// Regenerate with python scripts/operator_inventory.py --write.

package main

// schemaFields are every property name FastAPI's error handler would keep in a
// validation location. Other names are reported as "field".
var schemaFields = map[string]bool{
"""
        + rows
        + "}\n"
    )


def main(argv):
    if argv not in (["--check"], ["--write"]):
        sys.exit(__doc__)
    settings = replace(
        Settings.from_env(),
        local_lora_python=None,
        local_dataset_lora=False,
        managed_profile=None,
        private_mcp=False,
    )
    app = create_app(settings)
    spec = app.openapi()
    live = operations(spec)
    if argv == ["--write"]:
        text = json.dumps(spec, indent=1, sort_keys=True) + "\n"
        (FOLDER / "openapi.json").write_text(text)
        GO_FIELDS.write_text(go_fields(spec))
        print(f"Wrote {len(live)} operations to {FOLDER / 'openapi.json'}")
        return
    listed = {
        f"{row['method']} {row['path']}"
        for row in json.loads((FOLDER / "routes.json").read_text())
        if not row.get("conditional")
    }
    snapshot = json.loads((FOLDER / "openapi.json").read_text())
    exported = operations(snapshot)
    where = dict(handlers(app.routes))
    problems = [
        *(f"not in routes.json: {key}  ({where.get(key, '?')})" for key in sorted(live - listed)),
        *(f"in routes.json but gone: {key}" for key in sorted(listed - live)),
        *(f"openapi.json is stale: {key}" for key in sorted(live ^ exported)),
    ]
    if schema_fields(spec) != schema_fields(snapshot) or GO_FIELDS.read_text() != go_fields(spec):
        problems.append("Validation fields changed. Run scripts/operator_inventory.py --write")
    print("\n".join(problems) or f"{len(live)} operations, inventory is current")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main(sys.argv[1:])
