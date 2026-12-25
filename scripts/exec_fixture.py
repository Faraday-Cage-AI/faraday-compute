"""Build real fixtures for the Go adapter's integration tests (backend/internal/pyexec).

Creates a migrated scratch database, saves a reviewed CPU-trial dataset the way Studio
does, builds a Harbor environment, and prints one JSON object that names them. The Go
test drops the database afterwards.

    uv run --extra harbor python scripts/exec_fixture.py \
        --admin-url postgresql://user@host/postgres --data-dir /abs/dir
"""

import argparse
import json
import os
import sys
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg


def reviewed_rows():
    return {
        "name": "orders",
        "project": "workspace",
        "evidence_kind": "synthetic",
        "approved_by": "reviewer",
        "principals": ["reviewer"],
        "rights_ref": "Fixture only",
        "approved_for_training_and_evaluation": True,
        "approve_retained_copy": True,
        "rows": [
            {
                "row": i + 2,
                "prompt": f" Review order {i}  ",
                "answer": "hold" if i % 2 else "release",
                "group": sha256(str(i // 2).encode()).hexdigest(),
            }
            for i in range(60)
        ],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--admin-url", required=True)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--database", required=True, help="name of the scratch database to create")
    args = parser.parse_args()

    admin = urlsplit(args.admin_url)
    url = urlunsplit(admin._replace(path="/" + args.database))
    with psycopg.connect(args.admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{args.database}"')
    from faraday_compute import db

    db.migrate(url)
    os.environ["FARADAY_DATABASE_URL"] = url
    os.environ["FARADAY_CLOUD_ONLY"] = ""

    from fastapi.testclient import TestClient

    from faraday_compute.api import create_app
    from faraday_compute.config import Settings
    from faraday_compute.environment_demo import example
    from faraday_compute.environment_service import EnvironmentService

    settings = Settings(
        data_dir=args.data_dir.resolve(), token="fixture-" + "x" * 40, context="test-cluster"
    )
    with TestClient(
        create_app(settings), headers={"Authorization": f"Bearer {settings.token}"}
    ) as api:
        response = api.post("/v1/data/eval-suites", json=reviewed_rows())
        if response.status_code != 201:
            sys.exit(f"eval-suites {response.status_code}: {response.text}")
        report = response.json()["evaluation"]
    environments = EnvironmentService(settings)
    cpu = environments.artifacts.load("environments", report["environment_id"])
    spec, content = example(settings.tenant)
    harbor = environments.create(spec, content)
    tasks = environments.artifacts.tasks(harbor["id"], "dev")
    print(
        json.dumps(
            {
                "database_url": url,
                "data_dir": str(settings.data_dir),
                "tenant": settings.tenant,
                "cpu": {
                    "environment_id": cpu["id"],
                    "files": cpu["files"],
                    "dev_sha256": report["dev_sha256"],
                    "mode": report["cpu_trial"],
                    "dataset_id": report["dataset_id"],
                    "counts": cpu["counts"],
                },
                "harbor": {
                    "environment_id": harbor["id"],
                    "files": harbor["files"],
                    "dev_task_ids": [task["id"] for task in tasks],
                },
            }
        )
    )


if __name__ == "__main__":
    main()
