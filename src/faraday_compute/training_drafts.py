"""Resumable learning drafts and atomic handoff to unapproved training job plans."""

import json

from .models import TrainingSpec
from .service import Service
from .source_data import SourceStore, encode, sha
from .source_eligibility import SourceBlocked
from .source_models import SourcePolicy
from .store import Conflict, now
from .training_draft_models import TrainingDraftCreate, TrainingDraftPlan, TrainingDraftUpdate

TRAINING_FILES = {
    "sft": "train.sft.jsonl",
    "sft_env": "train.grpo.jsonl",
    "dpo": "train.dpo.jsonl",
    "reward": "train.dpo.jsonl",
    "grpo": "train.rl.jsonl",
    "grpo_env": "train.grpo.jsonl",
}
MAX_DRAFTS = 1000
MAX_REVISIONS = 1000


class TrainingDrafts:
    def __init__(self, settings, service=None):
        self.settings = settings
        self.service = service or Service(settings)
        self.store = self.service.store
        self.eligibility = self.service.eligibility
        self.artifacts = SourceStore(settings.data_dir / settings.tenant / "sources")
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS training_drafts (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                    create_digest TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS training_draft_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, draft_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL,
                    actor TEXT NOT NULL, detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS training_draft_plans (
                    draft_id TEXT NOT NULL, draft_digest TEXT NOT NULL,
                    setup_digest TEXT NOT NULL, plan_id TEXT NOT NULL UNIQUE,
                    PRIMARY KEY (draft_id, draft_digest)
                );
            """)

    def _source(self, spec, db=None, *, verify_files=True):
        if spec.source is None:
            return None
        read = self.artifacts.load if verify_files else self.artifacts.metadata
        manifest = read(spec.source.kind, spec.source.id)
        self.eligibility.require(manifest, db)
        policies = (
            [manifest["policy"]]
            if spec.source.kind == "environments"
            else [source["policy"] for source in manifest["sources"]]
        )
        policies = [SourcePolicy.model_validate(p).model_dump(mode="json") for p in policies]
        if not policies or any(
            p["tenant"] != self.settings.tenant
            or not {"training", "evaluation"} <= set(p["allowed_uses"])
            for p in policies
        ):
            raise Conflict(
                "Use this workspace's data with explicit training and evaluation approval"
            )
        if len({p["project"] for p in policies}) != 1:
            raise Conflict("Keep a learning draft within one approved project")
        filename = TRAINING_FILES[spec.method]
        if spec.method in {"sft_env", "grpo_env"} and spec.source.kind != "environments":
            raise Conflict("Choose a workflow environment for this training method")
        if filename not in manifest["files"]:
            raise Conflict(
                "This data does not contain the training examples required by this method"
            )
        if not all(manifest["counts"].get(split, 0) > 0 for split in ("train", "dev", "test")):
            raise Conflict(
                "Use reviewed data with separate training, development and test partitions"
            )
        return {
            "id": manifest["id"],
            "kind": spec.source.kind,
            "name": manifest["spec"]["name"],
            "evidence_kind": manifest["evidence_kind"],
            "policies": policies,
            "counts": manifest["counts"],
            "group_counts": manifest["group_counts"],
            "file": filename,
            "sha256": manifest["files"][filename],
            "trace_source": manifest.get("trace_source"),
        }

    def _row(self, db, identifier):
        row = db.execute(
            "SELECT * FROM training_drafts WHERE id=? AND tenant=?",
            (str(identifier), self.settings.tenant),
        ).fetchone()
        if row is None:
            raise KeyError(identifier)
        try:
            body = json.loads(row["body"])
            if not isinstance(body, dict):
                raise ValueError()
            digest = body.pop("digest")
            if (
                sha(encode(body)) != digest
                or body["tenant"] != self.settings.tenant
                or body["id"] != str(identifier)
            ):
                raise ValueError()
            return {**body, "digest": digest}, row["create_digest"]
        except (ValueError, TypeError, KeyError):
            raise Conflict("Learning draft integrity check failed") from None

    def owns_revision(self, identifier, digest):
        """Verify a receipt without opening the dataset or requiring an active source."""
        with self.store.connection() as db:
            current, _ = self._row(db, identifier)
            if current["digest"] == digest:
                return True
            # Draft IDs are globally unique. _row checks the current tenant first.
            rows = db.execute(
                "SELECT detail FROM training_draft_events WHERE draft_id=? "
                "AND action IN ('created','revised')",
                (str(identifier),),
            )
            return any(json.loads(row["detail"])["digest"] == digest for row in rows)

    def _event(self, db, identifier, action, actor, detail):
        db.execute(
            "INSERT INTO training_draft_events(draft_id,at,action,actor,detail) VALUES(?,?,?,?,?)",
            (identifier, now(), action, actor, json.dumps(detail)),
        )

    def _save(self, db, body, action, actor):
        body["digest"] = sha(encode(body))
        db.execute("UPDATE training_drafts SET body=? WHERE id=?", (json.dumps(body), body["id"]))
        self._event(
            db,
            body["id"],
            action,
            actor,
            {
                "revision": body["revision"],
                "digest": body["digest"],
                "spec": body["spec"],
                "source_digest": sha(encode(body["source"])) if body["source"] else None,
            },
        )

    def create(self, request: TrainingDraftCreate, actor="local-operator"):
        identifier = str(request.id)
        spec = request.spec.model_dump(mode="json")
        create_digest = sha(encode(spec))
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM training_drafts WHERE id=?", (identifier,)).fetchone():
                _, original = self._row(db, identifier)
                if original != create_digest:
                    raise Conflict("This request ID already saved different choices; use a new ID")
            else:
                count = db.execute("SELECT COUNT(*) FROM training_drafts").fetchone()[0]
                if count >= MAX_DRAFTS:
                    raise Conflict(
                        "Learning draft capacity reached; operator maintenance is required"
                    )
                source = self._source(request.spec, db)
                at = now()
                body = {
                    "id": identifier,
                    "tenant": self.settings.tenant,
                    "revision": 1,
                    "created_at": at,
                    "updated_at": at,
                    "spec": spec,
                    "source": source,
                    "previous_digest": None,
                }
                db.execute(
                    "INSERT INTO training_drafts VALUES(?,?,?,?)",
                    (identifier, self.settings.tenant, create_digest, "{}"),
                )
                self._save(db, body, "created", actor)
        return self.get(identifier)

    def update(self, identifier, request: TrainingDraftUpdate, actor="local-operator"):
        identifier = str(identifier)
        spec = request.spec.model_dump(mode="json")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current, _ = self._row(db, identifier)
            if current["digest"] != request.expected_digest:
                # A response may have been lost after a successful save. Replay only
                # that exact edit; an unrelated stale editor cannot overwrite it.
                if current["previous_digest"] != request.expected_digest or current["spec"] != spec:
                    raise Conflict("This draft changed. Reopen it before saving your choices")
            else:
                if current["revision"] >= MAX_REVISIONS:
                    raise Conflict("Draft revision limit reached; start a new learning draft")
                source = self._source(request.spec, db)
                body = {
                    **current,
                    "revision": current["revision"] + 1,
                    "updated_at": now(),
                    "spec": spec,
                    "source": source,
                    "previous_digest": current["digest"],
                }
                del body["digest"]
                self._save(db, body, "revised", actor)
        return self.get(identifier)

    def get(self, identifier, *, source_cache=None):
        from .training_draft_models import TrainingDraftSpec

        with self.store.connection() as db:
            body, _ = self._row(db, identifier)
            link = db.execute(
                "SELECT plan_id FROM training_draft_plans WHERE draft_id=? AND draft_digest=?",
                (str(identifier), body["digest"]),
            ).fetchone()
        missing = []
        if body["source"] is None:
            missing.append("Choose reviewed data")
        else:
            key = (body["source"]["kind"], body["source"]["id"], body["spec"]["method"])
            try:
                if source_cache is not None and key in source_cache:
                    source = source_cache[key]
                else:
                    source = self._source(TrainingDraftSpec.model_validate(body["spec"]))
                    if source_cache is not None:
                        source_cache[key] = source
                if isinstance(source, SourceBlocked):
                    raise source
                if source != body["source"]:
                    raise ValueError()
            except SourceBlocked as error:
                if source_cache is not None:
                    source_cache[key] = error
                missing.append(str(error))
            except (OSError, ValueError, KeyError):
                if source_cache is not None:
                    source_cache[key] = None
                missing.append("Restore or replace the unavailable data version")
        if not body["spec"]["model_choice"]:
            missing.append("Choose a base model and revision")
        return {
            **body,
            "plan_id": link["plan_id"] if link else None,
            "missing": missing,
            "ready_for_setup": not missing,
            "status": "job_planned" if link else "learning_draft",
        }

    def list(self, *, include_source=False):
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT id FROM training_drafts WHERE tenant=? ORDER BY rowid DESC LIMIT 201",
                (self.settings.tenant,),
            ).fetchall()
        items, errors, source_cache = [], [], {}
        for row in rows[:200]:
            try:
                draft = self.get(row["id"], source_cache=source_cache)
                # Large approval/lineage snapshots belong in the detail response.
                items.append(
                    draft
                    if include_source
                    else {key: value for key, value in draft.items() if key != "source"}
                )
            except (ValueError, KeyError):
                errors.append({"id": row["id"], "error": "Learning draft integrity check failed"})
        return {"items": items, "errors": errors, "truncated": len(rows) > 200}

    def events(self, identifier):
        with self.store.connection() as db:
            self._row(db, identifier)
            rows = db.execute(
                "SELECT * FROM training_draft_events WHERE draft_id=? ORDER BY seq",
                (str(identifier),),
            ).fetchall()
        return [{**dict(row), "detail": json.loads(row["detail"])} for row in rows]

    def plan(self, identifier, request: TrainingDraftPlan, actor="local-operator"):
        from .training_draft_models import TrainingDraftSpec

        identifier = str(identifier)
        setup = request.setup.model_dump(mode="json")
        setup_digest = sha(encode({"setup": setup, "context": self.settings.context}))
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            draft, _ = self._row(db, identifier)
            if request.expected_digest != draft["digest"]:
                raise Conflict("This draft changed. Reopen it before connecting compute")
            existing = db.execute(
                "SELECT * FROM training_draft_plans WHERE draft_id=? AND draft_digest=?",
                (identifier, draft["digest"]),
            ).fetchone()
            if existing:
                if existing["setup_digest"] != setup_digest:
                    raise Conflict(
                        "This revision already has a job plan. "
                        "Revise the learning draft to use another setup"
                    )
                plan_id = existing["plan_id"]
            else:
                spec = TrainingDraftSpec.model_validate(draft["spec"])
                if not spec.source or not spec.model_choice:
                    raise Conflict(
                        "Choose reviewed data and a base model before connecting compute"
                    )
                source = self._source(spec, db)
                if source != draft["source"]:
                    raise Conflict("The data version changed; revise the learning draft")
                if not self.settings.context:
                    raise Conflict(
                        "Configure the operator's cluster context before creating a job plan"
                    )
                training = TrainingSpec.model_validate(
                    {
                        **setup,
                        "kind": "training",
                        "tenant": self.settings.tenant,
                        "name": spec.name,
                        "method": spec.method,
                        "max_steps": spec.max_steps,
                        "dataset_path": f"/datasets/{source['id']}/{source['file']}",
                        "dataset_sha256": source["sha256"],
                    }
                )
                plan = self.service.prepare(
                    training,
                    provenance={
                        "learning_draft_id": identifier,
                        "learning_draft_digest": draft["digest"],
                        "revision": draft["revision"],
                        "model_choice": spec.model_choice,
                        "source": source,
                        "verification": (
                            "Local data hashes checked. Model identity, cluster inputs "
                            "and readiness require verification before running."
                        ),
                    },
                )
                plan_id = plan["id"]
                self.store.insert(db, plan)
                db.execute(
                    "INSERT INTO training_draft_plans VALUES(?,?,?,?)",
                    (identifier, draft["digest"], setup_digest, plan_id),
                )
                self._event(
                    db,
                    identifier,
                    "job_planned",
                    actor,
                    {
                        "draft_digest": draft["digest"],
                        "plan_id": plan_id,
                        "plan_digest": plan["digest"],
                    },
                )
        return self.service.get(plan_id)
