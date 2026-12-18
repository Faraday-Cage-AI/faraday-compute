import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from db_faults import add_fault, drop_fault
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.db import DatabaseError
from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.environment_demo import example
from faraday_compute.service import Service
from faraday_compute.source_demo import run_data_demo
from faraday_compute.store import Conflict
from faraday_compute.training_draft_models import (
    BOUND_FIELDS,
    TrainingDraftCreate,
    TrainingDraftPlan,
    TrainingDraftSpec,
    TrainingDraftUpdate,
)
from faraday_compute.training_drafts import TRAINING_FILES, TrainingDrafts


@pytest.fixture
def drafts(settings, service):
    return TrainingDrafts(settings, service)


@pytest.fixture
def sources(settings):
    store = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
    spec, content = example(settings.tenant)
    environment = store.build_environment(spec, content)
    dataset = run_data_demo(settings.data_dir / "example-input", store, settings.tenant)["dataset"]
    return {"environments": environment, "datasets": dataset}


def choice(sources=None, method="sft_env", **changes):
    kind = "environments" if method in {"sft_env", "grpo_env"} else "datasets"
    return TrainingDraftSpec.model_validate(
        {
            "name": "shipment-learning",
            "method": method,
            "source": {"kind": kind, "id": sources[kind]["id"]} if sources else None,
            "model_choice": "synthetic-tiny-model@revision-1",
            **changes,
        }
    )


def setup(training, **changes):
    body = {k: v for k, v in training.model_dump().items() if k not in BOUND_FIELDS}
    return {
        **body,
        "compute_budget": {
            "gpu_hourly_usd": 2,
            "max_compute_usd": 4,
            "price_ref": "Synthetic test rate",
        },
        **changes,
    }


def planning(draft, training, **changes):
    return TrainingDraftPlan(expected_digest=draft["digest"], setup=setup(training, **changes))


def test_save_without_data_model_compute_or_cluster_survives_reopen(settings, driver):
    settings = replace(settings, context="")
    service = Service(settings, driver)
    drafts = TrainingDrafts(settings, service)
    request = TrainingDraftCreate(spec=choice(model_choice=None))
    saved = drafts.create(request, "reviewer@example.test")
    reopened = TrainingDrafts(settings).get(saved["id"])
    assert reopened == saved
    assert saved["missing"] == ["Choose reviewed data", "Choose a base model and revision"]
    assert saved["plan_id"] is None and saved["status"] == "learning_draft"
    assert not service.list() and driver.applies == 0
    assert drafts.create(request)["id"] == saved["id"]
    assert len(drafts.events(saved["id"])) == 1
    assert drafts.events(saved["id"])[0]["actor"] == "reviewer@example.test"
    with pytest.raises(Conflict, match="different choices"):
        drafts.create(TrainingDraftCreate(id=request.id, spec=choice(name="another-choice")))
    with pytest.raises(KeyError):
        service.approve(saved["id"], saved["digest"])


@pytest.mark.parametrize("method", TRAINING_FILES)
def test_every_method_uses_its_verified_training_partition(drafts, sources, training, method):
    saved = drafts.create(TrainingDraftCreate(spec=choice(sources, method)))
    changes = {}
    if method == "reward":
        changes = {"feedback_origin": "synthetic", "feedback_ref": "Synthetic test preferences"}
    elif method == "grpo":
        changes = {
            "reward_model_pvc": "reward",
            "reward_model_path": "/rewards/model",
            "reward_model_sha256": "a" * 64,
        }
    request = planning(saved, training, **changes)
    plan = drafts.plan(saved["id"], request, "reviewer@example.test")
    assert plan["status"] == "draft" and plan["spec"]["method"] == method
    assert plan["spec"]["dataset_path"].endswith("/" + TRAINING_FILES[method])
    assert plan["spec"]["dataset_sha256"] == saved["source"]["sha256"]
    assert plan["provenance"]["source"] == saved["source"]
    assert plan["provenance"]["model_choice"] == saved["spec"]["model_choice"]
    assert drafts.get(saved["id"])["plan_id"] == plan["id"]
    assert drafts.events(saved["id"])[-1]["actor"] == "reviewer@example.test"
    assert drafts.plan(saved["id"], request)["id"] == plan["id"]
    assert len(drafts.service.list()) == 1
    assert drafts.service.store.events(plan["id"])[0]["action"] == "planned"
    with pytest.raises(Conflict, match="approved"):
        drafts.service.apply(plan["id"])


def test_revision_cas_retries_and_immutable_earlier_plan(drafts, sources, training):
    first = drafts.create(TrainingDraftCreate(spec=choice(sources)))
    plan = drafts.plan(first["id"], planning(first, training))
    spec = choice(sources, model_choice="synthetic-tiny-model@revision-2")
    change = TrainingDraftUpdate(expected_digest=first["digest"], spec=spec)
    second = drafts.update(first["id"], change, "second-reviewer")
    assert second["revision"] == 2 and second["plan_id"] is None
    assert drafts.update(first["id"], change) == second
    with pytest.raises(Conflict, match="changed"):
        drafts.update(
            first["id"],
            TrainingDraftUpdate(
                expected_digest=first["digest"], spec=choice(sources, max_steps=10)
            ),
        )
    with pytest.raises(Conflict, match="changed"):
        drafts.plan(first["id"], planning(first, training))
    assert drafts.service.get(plan["id"])["provenance"]["model_choice"].endswith("revision-1")
    assert [e["action"] for e in drafts.events(first["id"])] == [
        "created",
        "job_planned",
        "revised",
    ]


def test_concurrent_creates_edits_and_job_handoffs_are_not_duplicated(drafts, sources, training):
    request = TrainingDraftCreate(spec=choice(sources))
    with ThreadPoolExecutor(max_workers=4) as pool:
        saved = list(pool.map(lambda _: drafts.create(request), range(4)))
    assert len({d["id"] for d in saved}) == 1
    first = saved[0]
    change = TrainingDraftUpdate(
        expected_digest=first["digest"], spec=choice(sources, max_steps=25)
    )
    with ThreadPoolExecutor(max_workers=4) as pool:
        edited = list(pool.map(lambda _: drafts.update(first["id"], change), range(4)))
    assert {d["revision"] for d in edited} == {2}
    second = edited[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        plans = list(
            pool.map(lambda _: drafts.plan(second["id"], planning(second, training)), range(4))
        )
    assert len({p["id"] for p in plans}) == 1
    assert len(drafts.service.list()) == 1
    assert len(drafts.events(first["id"])) == 3


def test_failed_handoff_rolls_back_plan_link_and_both_audits(drafts, sources, training):
    saved = drafts.create(TrainingDraftCreate(spec=choice(sources)))
    with drafts.store.connection() as db:
        add_fault(
            db, "fail_handoff", "training_draft_events", "private-storage-error", "job_planned"
        )
    with pytest.raises(DatabaseError):
        drafts.plan(saved["id"], planning(saved, training))
    assert not drafts.service.list() and drafts.get(saved["id"])["plan_id"] is None
    with drafts.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
        drop_fault(db, "fail_handoff", "training_draft_events")
    assert drafts.plan(saved["id"], planning(saved, training))["status"] == "draft"


@pytest.mark.parametrize("change", ["missing", "corrupt", "foreign", "incompatible"])
def test_invalid_sources_cannot_become_jobs(drafts, sources, training, settings, change):
    first = drafts.create(TrainingDraftCreate(spec=choice(sources)))
    if change in {"missing", "corrupt"}:
        path = (
            drafts.artifacts._folder("environments", first["source"]["id"])
            / first["source"]["file"]
        )
        path.unlink() if change == "missing" else path.write_text("unreviewed replacement")
        assert not drafts.get(first["id"])["ready_for_setup"]
        with pytest.raises((ValueError, OSError)):
            drafts.plan(first["id"], planning(first, training))
    elif change == "foreign":
        foreign_spec, content = example("another-tenant")
        source = EnvironmentStore(drafts.artifacts.directory).build_environment(
            foreign_spec, content
        )
        with pytest.raises(Conflict, match="workspace"):
            drafts.create(
                TrainingDraftCreate(
                    spec=choice(sources, source={"kind": "environments", "id": source["id"]})
                )
            )
        other = TrainingDrafts(replace(settings, tenant="another-tenant"))
        assert not other.list()["items"]
        with pytest.raises(KeyError):
            other.get(first["id"])
    else:
        with pytest.raises(Conflict, match="workflow environment"):
            drafts.create(
                TrainingDraftCreate(
                    spec=choice(
                        sources, source={"kind": "datasets", "id": sources["datasets"]["id"]}
                    )
                )
            )
    assert not drafts.service.list()


def test_compute_handoff_requires_budget_context_and_unsubstituted_source(
    drafts, sources, training, settings
):
    saved = drafts.create(TrainingDraftCreate(spec=choice(sources)))
    for invalid in [None, {"gpu_hourly_usd": 2, "max_compute_usd": 1, "price_ref": "Synthetic"}]:
        with pytest.raises(ValueError):
            drafts.plan(saved["id"], planning(saved, training, compute_budget=invalid))
    for field, value in [
        ("dataset_path", "/datasets/test.eval.jsonl"),
        ("dataset_sha256", "a" * 64),
        ("method", "grpo_env"),
        ("name", "different"),
    ]:
        with pytest.raises(ValueError):
            planning(saved, training, **{field: value})
    disconnected = TrainingDrafts(replace(settings, context=""))
    with pytest.raises(Conflict, match="cluster context"):
        disconnected.plan(saved["id"], planning(saved, training))
    assert not drafts.service.list()
    plan = drafts.plan(saved["id"], planning(saved, training))
    with pytest.raises(Conflict, match="another setup"):
        drafts.plan(saved["id"], planning(saved, training, output_pvc="different-output"))
    # Provenance is inside the approval digest, not an editable side note.
    with drafts.store.connection() as db:
        stored = json.loads(
            db.execute("SELECT body FROM plans WHERE id=?", (plan["id"],)).fetchone()[0]
        )
        stored["provenance"]["model_choice"] = "changed"
        db.execute("UPDATE plans SET body=? WHERE id=?", (json.dumps(stored), plan["id"]))
    with pytest.raises(Conflict, match="integrity"):
        drafts.service.approve(plan["id"], plan["digest"])


def test_api_cli_reopen_and_authenticated_atomic_plan(
    drafts, sources, training, settings, monkeypatch, tmp_path
):
    request = TrainingDraftCreate(spec=choice(sources))
    with TestClient(create_app(settings, drafts.service)) as client:
        route = "/v1/training-drafts"
        assert client.post(route, json=request.model_dump(mode="json")).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        response = client.post(route, json=request.model_dump(mode="json"))
        assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
        saved = response.json()
        assert client.get(f"{route}/{saved['id']}").json() == saved
        assert client.get(route).json()["items"][0]["id"] == saved["id"]
        assert client.patch(f"{route}/{saved['id']}", content="x" * 65_537).status_code == 413
        plan = client.post(
            f"{route}/{saved['id']}/plan", json=planning(saved, training).model_dump(mode="json")
        )
        assert plan.status_code == 201 and plan.json()["status"] == "draft"
        assert client.post(f"/v1/plans/{plan.json()['id']}/apply").status_code == 409
        assert client.get(f"{route}/{saved['id']}/events").json()[-1]["action"] == "job_planned"
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    monkeypatch.setenv("FARADAY_KUBE_CONTEXT", settings.context)
    runner = CliRunner()
    reopened = runner.invoke(app, ["train", "show", saved["id"]])
    assert reopened.exit_code == 0, reopened.output
    assert json.loads(reopened.output)["plan_id"] == plan.json()["id"]
    file = tmp_path / "draft.json"
    file.write_text(choice(model_choice=None).model_dump_json())
    identifier = str(uuid4())
    created = runner.invoke(app, ["train", "draft", str(file), "--request-id", identifier])
    assert created.exit_code == 0, created.output
    assert json.loads(created.output)["id"] == identifier
    assert (
        runner.invoke(app, ["train", "draft", str(file), "--request-id", identifier]).exit_code == 0
    )
    file.write_text(choice(sources).model_dump_json())
    revised = runner.invoke(
        app,
        [
            "train",
            "update",
            identifier,
            str(file),
            "--expected-digest",
            json.loads(created.output)["digest"],
        ],
    )
    assert revised.exit_code == 0, revised.output
    revision = json.loads(revised.output)
    compute_file = tmp_path / "compute.json"
    compute_file.write_text(json.dumps(setup(training)))
    command = [
        "train",
        "plan",
        identifier,
        str(compute_file),
        "--expected-digest",
        revision["digest"],
    ]
    planned = runner.invoke(app, command)
    assert planned.exit_code == 0, planned.output
    assert json.loads(planned.output)["status"] == "draft"
    assert runner.invoke(app, command).output == planned.output
    assert drafts.get(identifier)["plan_id"] == json.loads(planned.output)["id"]


def test_api_revision_conflict_and_storage_failure_do_not_leak_or_lose_choices(
    drafts, sources, training, settings
):
    with TestClient(
        create_app(settings, drafts.service),
        headers={"Authorization": f"Bearer {settings.token}"},
    ) as client:
        first = drafts.create(TrainingDraftCreate(spec=choice()))
        route = f"/v1/training-drafts/{first['id']}"
        edit = TrainingDraftUpdate(expected_digest=first["digest"], spec=choice(sources))
        response = client.patch(route, json=edit.model_dump(mode="json"))
        assert response.status_code == 200
        second = response.json()
        assert second["revision"] == 2
        assert client.patch(route, json=edit.model_dump(mode="json")).json() == second
        stale = edit.model_dump(mode="json")
        stale["spec"]["max_steps"] = 20
        assert client.patch(route, json=stale).status_code == 409
        assert client.get(route).json() == second
        with drafts.store.connection() as db:
            add_fault(
                db,
                "fail_public_handoff",
                "training_draft_events",
                "private-storage-canary",
                "job_planned",
            )
        failed = client.post(
            route + "/plan", json=planning(second, training).model_dump(mode="json")
        )
        assert failed.status_code == 503 and "private-storage-canary" not in failed.text
        assert failed.headers["cache-control"] == "no-store"
        assert client.get(route).json() == second
        assert not drafts.service.list()
        with drafts.store.connection() as db:
            drop_fault(db, "fail_public_handoff", "training_draft_events")
        assert (
            client.post(
                route + "/plan", json=planning(second, training).model_dump(mode="json")
            ).status_code
            == 201
        )


def test_source_approval_and_holdouts_are_required_even_for_intact_artifacts(drafts, sources):
    original = sources["environments"]
    folder = drafts.artifacts._folder("environments", original["id"])
    files = {name: (folder / name).read_bytes() for name in original["files"]}
    for change in ["permission", "holdout"]:
        metadata = json.loads(json.dumps(original))
        for key in ("id", "schema_version", "kind", "files"):
            del metadata[key]
        if change == "permission":
            metadata["policy"]["allowed_uses"] = ["evaluation"]
        else:
            metadata["counts"]["test"] = 0
        artifact = drafts.artifacts._write("environments", metadata, files)
        with pytest.raises(Conflict, match="approval|partitions"):
            drafts.create(
                TrainingDraftCreate(
                    spec=choice(source={"kind": "environments", "id": artifact["id"]})
                )
            )
    assert not drafts.list()["items"]


def test_store_bounds_and_corrupt_drafts_are_visible_without_discarding_history(
    drafts, monkeypatch
):
    request = TrainingDraftCreate(spec=choice())
    first = drafts.create(request)
    monkeypatch.setattr("faraday_compute.training_drafts.MAX_DRAFTS", 1)
    monkeypatch.setattr("faraday_compute.training_drafts.MAX_REVISIONS", 1)
    assert drafts.create(request) == first
    with pytest.raises(Conflict, match="capacity"):
        drafts.create(TrainingDraftCreate(spec=choice(name="second-draft")))
    with pytest.raises(Conflict, match="revision limit"):
        drafts.update(
            first["id"], TrainingDraftUpdate(expected_digest=first["digest"], spec=choice())
        )
    assert len(drafts.events(first["id"])) == 1
    with drafts.store.connection() as db:
        db.execute("UPDATE training_drafts SET body='[]' WHERE id=?", (first["id"],))
    assert not drafts.list()["items"]
    assert drafts.list()["errors"] == [
        {"id": first["id"], "error": "Learning draft integrity check failed"}
    ]
