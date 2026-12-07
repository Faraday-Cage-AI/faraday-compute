"""Customer-owned corrections, immutable capability versions and evidence-bound activation."""

import hashlib
import json
import uuid
from importlib.metadata import distribution
from pathlib import Path

from . import portable_runtime
from .config import Settings
from .learning_models import Activation, CapabilitySpec, Correction, Deactivation, Review
from .portable_runtime import content_digest, matching_lessons, verify_bundle
from .store import Conflict, Store, now


class LearningService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = Store(settings.data_dir)
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS learning_owner (tenant TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS corrections (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS capabilities (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL,
                    status TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(name, version)
                );
                CREATE TABLE IF NOT EXISTS active_capabilities (
                    name TEXT PRIMARY KEY, capability_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS learning_reports (
                    id TEXT PRIMARY KEY, capability_id TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS learning_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, resource_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT tenant FROM learning_owner").fetchone()
            if owner is not None and owner["tenant"] != settings.tenant:
                raise Conflict(
                    "Learning state belongs to another tenant; use a separate data directory"
                )
            db.execute("INSERT OR IGNORE INTO learning_owner VALUES (?)", (settings.tenant,))

    @staticmethod
    def _event(db, resource_id: str, action: str, detail: dict):
        db.execute(
            "INSERT INTO learning_events (resource_id, at, action, detail) VALUES (?, ?, ?, ?)",
            (resource_id, now(), action, json.dumps(detail)),
        )

    def record(self, correction: Correction) -> dict:
        content = correction.model_dump()
        record = {
            "id": uuid.uuid4().hex,
            "created_at": now(),
            "digest": content_digest(content),
            "content": content,
            "review": None,
        }
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO corrections VALUES (?, ?, ?)",
                (record["id"], "pending", json.dumps(record)),
            )
            self._event(db, record["id"], "correction_recorded", {"digest": record["digest"]})
        return self.correction(record["id"])

    def correction(self, correction_id: str) -> dict:
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM corrections WHERE id = ?", (correction_id,)).fetchone()
        if row is None:
            raise KeyError(correction_id)
        return {**json.loads(row["body"]), "status": row["status"]}

    def corrections(self) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute("SELECT * FROM corrections ORDER BY rowid DESC LIMIT 200").fetchall()
        return [{**json.loads(row["body"]), "status": row["status"]} for row in rows]

    def review(self, correction_id: str, review: Review) -> dict:
        record = self.correction(correction_id)
        if review.digest != record["digest"] or content_digest(record["content"]) != review.digest:
            raise Conflict("Correction digest differs from the reviewed content")
        record.pop("status")
        record["review"] = {**review.model_dump(), "at": now()}
        status = "approved" if review.decision == "approve" else "rejected"
        with self.store.connection() as db:
            result = db.execute(
                "UPDATE corrections SET status = ?, body = ? WHERE id = ? AND status = 'pending'",
                (status, json.dumps(record), correction_id),
            )
            if result.rowcount != 1:
                raise Conflict(
                    "Correction was already reviewed; submit a new correction to revise it"
                )
            self._event(db, correction_id, status, review.model_dump())
        return self.correction(correction_id)

    def build(self, spec: CapabilitySpec) -> dict:
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            lessons, examples, example_keys = [], [], set()
            for correction_id in sorted(spec.correction_ids):
                row = db.execute(
                    "SELECT * FROM corrections WHERE id = ?", (correction_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(correction_id)
                record = json.loads(row["body"])
                content = record["content"]
                if row["status"] != "approved":
                    raise Conflict("Only approved corrections can enter a capability")
                if content_digest(content) != record["digest"]:
                    raise Conflict("Stored correction integrity check failed")
                if content["workflow"] != spec.workflow:
                    raise Conflict("Corrections must belong to the capability workflow")
                example_key = content_digest(
                    {
                        "scope": content["scope"],
                        "input": " ".join(content["input"].split()).casefold(),
                    }
                )
                if example_key in example_keys:
                    raise Conflict(
                        "Select one correction per scoped input before exporting training data"
                    )
                example_keys.add(example_key)
                for existing in lessons:
                    shared = existing["scope"].keys() & content["scope"].keys()
                    if existing["key"] == content["lesson_key"] and all(
                        existing["scope"][key] == content["scope"][key] for key in shared
                    ):
                        raise Conflict("Select one revision per lesson key in overlapping scopes")
                lessons.append(
                    {
                        "correction_id": correction_id,
                        "key": content["lesson_key"],
                        "scope": content["scope"],
                        "lesson": content["lesson"],
                        "reason": content["reason"],
                        "source_ref": content["source_ref"],
                        "review": record["review"],
                    }
                )
                examples.append(
                    {
                        "correction_id": correction_id,
                        "scope": content["scope"],
                        "input": content["input"],
                        "original_output": content["original_output"],
                        "corrected_output": content["corrected_output"],
                    }
                )
            previous = db.execute(
                "SELECT body FROM capabilities WHERE name = ? ORDER BY version DESC LIMIT 1",
                (spec.name,),
            ).fetchone()
            if previous and json.loads(previous["body"])["content"]["workflow"] != spec.workflow:
                raise Conflict("A capability name cannot change workflows")
            version = db.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM capabilities WHERE name = ?",
                (spec.name,),
            ).fetchone()[0]
            content = {
                "schema_version": 1,
                "tenant": self.settings.tenant,
                "name": spec.name,
                "workflow": spec.workflow,
                "version": version,
                "created_at": now(),
                "lessons": lessons,
                "examples": examples,
            }
            capability = {
                "id": uuid.uuid4().hex,
                "digest": content_digest(content),
                "content": content,
            }
            db.execute(
                "INSERT INTO capabilities VALUES (?, ?, ?, ?, ?)",
                (capability["id"], spec.name, version, "draft", json.dumps(capability)),
            )
            self._event(db, capability["id"], "capability_built", {"digest": capability["digest"]})
        return self.capability(capability["id"])

    def capability(self, capability_id: str) -> dict:
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM capabilities WHERE id = ?", (capability_id,)).fetchone()
        if row is None:
            raise KeyError(capability_id)
        result = {**json.loads(row["body"]), "status": row["status"]}
        verify_bundle(result)
        return result

    def capabilities(self) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute("SELECT * FROM capabilities ORDER BY rowid DESC LIMIT 200").fetchall()
        return [{**json.loads(row["body"]), "status": row["status"]} for row in rows]

    def save_report(self, capability_id: str, report: dict) -> dict:
        capability = self.capability(capability_id)
        if report["capability_digest"] != capability["digest"]:
            raise Conflict("Report does not evaluate this capability")
        record = {
            **report,
            "id": uuid.uuid4().hex,
            "capability_id": capability_id,
            "created_at": now(),
        }
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO learning_reports VALUES (?, ?, ?)",
                (record["id"], capability_id, json.dumps(record)),
            )
            self._event(
                db,
                capability_id,
                "comparison_recorded",
                {"report_id": record["id"], "gate_passed": record["gate_passed"]},
            )
        return record

    def report(self, report_id: str) -> dict:
        with self.store.connection() as db:
            row = db.execute(
                "SELECT body FROM learning_reports WHERE id = ?", (report_id,)
            ).fetchone()
        if row is None:
            raise KeyError(report_id)
        return json.loads(row["body"])

    def reports(self) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT body FROM learning_reports ORDER BY rowid DESC LIMIT 200"
            ).fetchall()
        return [json.loads(row["body"]) for row in rows]

    def activate(self, capability_id: str, approval: Activation) -> dict:
        capability = self.capability(capability_id)
        report = self.report(approval.report_id)
        if approval.digest != capability["digest"]:
            raise Conflict("Approval digest differs from the reviewed capability")
        if (
            report["capability_id"] != capability_id
            or report["capability_digest"] != approval.digest
        ):
            raise Conflict("Evaluation evidence belongs to another capability")
        if not report["gate_passed"]:
            raise Conflict("Comparison did not pass its quality and regression gates")
        if report["transport"] != "http" or report["evidence_kind"] != "customer":
            raise Conflict("Activation requires HTTP evaluation on a customer-labeled suite")
        name = capability["content"]["name"]
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            last_active_version = db.execute(
                "SELECT COALESCE(MAX(version), 0) FROM capabilities "
                "WHERE name = ? AND status IN ('active', 'retired')",
                (name,),
            ).fetchone()[0]
            if last_active_version >= capability["content"]["version"]:
                raise Conflict("Cannot activate an older version; build a new reviewed revision")
            updated = db.execute(
                "UPDATE capabilities SET status = 'active' WHERE id = ? AND status = 'draft'",
                (capability_id,),
            )
            if updated.rowcount != 1:
                raise Conflict("Only a draft capability can be activated")
            previous = db.execute(
                "SELECT capability_id FROM active_capabilities WHERE name = ?", (name,)
            ).fetchone()
            if previous:
                db.execute(
                    "UPDATE capabilities SET status = 'retired' WHERE id = ?",
                    (previous["capability_id"],),
                )
                self._event(
                    db, previous["capability_id"], "retired", {"replaced_by": capability_id}
                )
            db.execute(
                "INSERT INTO active_capabilities VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET capability_id = excluded.capability_id",
                (name, capability_id),
            )
            self._event(db, capability_id, "activated", approval.model_dump())
        return self.capability(capability_id)

    def deactivate(self, capability_id: str, request: Deactivation) -> dict:
        capability = self.capability(capability_id)
        if request.digest != capability["digest"]:
            raise Conflict("Deactivation digest differs from the reviewed capability")
        with self.store.connection() as db:
            removed = db.execute(
                "DELETE FROM active_capabilities WHERE capability_id = ?", (capability_id,)
            )
            if removed.rowcount != 1:
                raise Conflict("Only the current active capability can be deactivated")
            db.execute("UPDATE capabilities SET status = 'retired' WHERE id = ?", (capability_id,))
            self._event(db, capability_id, "deactivated", request.model_dump())
        return self.capability(capability_id)

    def context(self, name: str, workflow: str, scope: dict[str, str]) -> dict:
        with self.store.connection() as db:
            row = db.execute(
                "SELECT capability_id FROM active_capabilities WHERE name = ?", (name,)
            ).fetchone()
        if row is None:
            raise KeyError(name)
        capability = self.capability(row["capability_id"])
        return {
            "capability_id": capability["id"],
            "digest": capability["digest"],
            "version": capability["content"]["version"],
            "lessons": matching_lessons(capability, workflow, scope),
        }

    def events(self, resource_id: str) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT * FROM learning_events WHERE resource_id = ? ORDER BY seq", (resource_id,)
            ).fetchall()
        return [{**dict(row), "detail": json.loads(row["detail"])} for row in rows]

    def export(self, capability_id: str, destination: Path) -> dict:
        capability = self.capability(capability_id)
        runtime_license = distribution("faraday-compute").read_text("licenses/LICENSE")
        if not runtime_license:
            raise ValueError("The installed package is missing its runtime license")
        bundle = {"digest": capability["digest"], "content": capability["content"]}
        content = bundle["content"]
        training, preferences, regressions = [], [], []
        for example in content["examples"]:
            prompt = json.dumps(
                {
                    "workflow": content["workflow"],
                    "scope": example["scope"],
                    "request": example["input"],
                },
                sort_keys=True,
            )
            training.append({"prompt": prompt, "completion": example["corrected_output"]})
            preferences.append(
                {
                    "prompt": prompt,
                    "chosen": example["corrected_output"],
                    "rejected": example["original_output"],
                }
            )
            regressions.append(
                {
                    "id": example["correction_id"],
                    "input": prompt,
                    "expected": example["corrected_output"],
                }
            )
        files = {
            "bundle.json": json.dumps(bundle, indent=2) + "\n",
            "runtime.py": Path(portable_runtime.__file__).read_text(),
            "LICENSE": runtime_license,
            "sft.jsonl": "".join(json.dumps(row) + "\n" for row in training),
            "dpo.jsonl": "".join(json.dumps(row) + "\n" for row in preferences),
            "regressions.jsonl": "".join(json.dumps(row) + "\n" for row in regressions),
            "README.md": (
                "# Customer-owned capability\n\n"
                f"Workflow: {content['workflow']}. Version: {content['version']}.\n\n"
                'Use `python3 runtime.py --workflow WORKFLOW --scope \'{"key":"value"}\'`. '
                "Add `--input 'your request'` to build model messages. No Faraday service or "
                "package is required. The customer application supplies scope "
                "from trusted records.\n\n"
                "The training and regression files contain the SAME reviewed examples. "
                "Regression results are not held-out evidence. Keep independent evaluation data. "
                "The runtime applies scoped guidance; it does not train or call a model.\n\n"
                "This export contains private source material. Store it in customer-controlled "
                "storage. SHA-256 detects accidental changes; it is not a publisher signature. "
                "Export does not imply approval or permission to change production.\n"
                "\nRuntime software: Apache-2.0; see LICENSE. "
                "Source: https://github.com/Faraday-Cage-AI/faraday-compute . "
                "This software license does not change the rights to customer data.\n"
            ),
        }
        files["SHA256SUMS"] = "".join(
            f"{hashlib.sha256(body.encode()).hexdigest()}  {name}\n" for name, body in files.items()
        )
        destination.mkdir(parents=True, mode=0o700, exist_ok=False)
        for name, body in files.items():
            path = destination / name
            with path.open("x") as handle:
                handle.write(body)
            path.chmod(0o600)
        with self.store.connection() as db:
            self._event(db, capability_id, "exported", {"digest": bundle["digest"]})
        return {
            "directory": str(destination.resolve()),
            "digest": bundle["digest"],
            "files": sorted(files),
            "examples": len(training),
        }
