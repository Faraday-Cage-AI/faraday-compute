"""Create an older Python installation, then upgrade it with the real owner CLI logic."""

import os
import sys
from pathlib import Path
from unittest.mock import patch

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from faraday_compute import db

url = os.environ["FIXTURE_DATABASE_URL"]
if sys.argv[1] == "seed":
    migrations = db._migrations

    def previous(kind):
        files = migrations(kind)
        return files[:-1] if kind == "workspace" else files

    with patch.object(db, "_migrations", previous):
        db.migrate(url)
        with psycopg.connect(url) as conn:
            conn.execute(
                "INSERT INTO control.workspaces(id,name,normalized) "
                "VALUES ('ws-0123456789abcdef','Other','other')"
            )
            conn.execute(
                "INSERT INTO home.active_capabilities(name,capability_id) "
                "VALUES ('seed','original')"
            )
        db.migrate(url)
        with psycopg.connect(url) as conn:
            conn.execute(
                "INSERT INTO ws_0123456789abcdef.active_capabilities(name,capability_id) "
                "VALUES ('seed','other')"
            )
else:
    db.migrate(url)
