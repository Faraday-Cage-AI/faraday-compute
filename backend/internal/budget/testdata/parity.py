"""Let the Python operator read and write the database a Go test prepared.

    parity.py URL read          print what Python reports for the workspace budget
    parity.py URL save JSON     save a policy revision through Python, print the report
    parity.py URL create NAME   create an inference budget through Python

The Go tests compare the output with their own. Set PARITY_NOW (ISO date-time) to
fix the clock.
"""

import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))
from faraday_compute import workspace_budget as monthly
from faraday_compute.config import Settings
from faraday_compute.inference_budget import BudgetLedger, InferenceBudget
from faraday_compute.store import Store

if os.environ.get("PARITY_NOW"):
    fixed = datetime.fromisoformat(os.environ["PARITY_NOW"])
    monthly.utc_now = lambda: fixed

url, command = sys.argv[1], sys.argv[2]
with tempfile.TemporaryDirectory() as data:
    settings = Settings(
        data_dir=Path(data), token="x" * 40, database_url=url, database_schema="home"
    )
    store = Store(settings)
    ledger = BudgetLedger(store)
    if command == "read":
        out = {
            "read": monthly.read(store, history=True, include_projects=True),
            "plain": monthly.read(store),
            "preview": monthly.preview(store, 20, include_projects=True),
            "notice": monthly.notice(store),
            "budgets": ledger.list(),
        }
    elif command == "save":
        change = monthly.Change.model_validate_json(sys.argv[3])
        out = monthly.save(store, change, "python-actor")
    elif command == "create":
        out = ledger.create(
            InferenceBudget(
                name=sys.argv[3],
                project="proj",
                max_usd="7.50",
                reserve_per_request_usd="1.25",
                max_concurrency=3,
                approval_ref="python",
            )
        )
    else:
        raise SystemExit("unknown command")
    print(json.dumps(out, sort_keys=True, default=str))
