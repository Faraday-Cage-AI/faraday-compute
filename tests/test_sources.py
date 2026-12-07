import json
import subprocess

import pytest
import yaml
from typer.testing import CliRunner

from faraday_compute.cli import app
from faraday_compute.connectors import read_source
from faraday_compute.data import check_overlap, read_dataset
from faraday_compute.source_data import SourceStore, jsonl
from faraday_compute.source_models import DatasetSpec, SourceSpec


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "erp.jsonl"
    path.write_bytes(
        jsonl(
            [
                {
                    "id": f"{group}-{event}",
                    "entity": f"part-{group}",
                    "question": f"Review part {group} event {event}",
                    "answer": {"review": True},
                    "wrong": {"review": False},
                    "private_note": "omit-me",
                }
                for group in range(60)
                for event in range(2)
            ]
        )
    )
    return SourceSpec(
        name="erp",
        kind="erp_jsonl",
        path=str(path),
        evidence_kind="synthetic",
        policy={
            "tenant": "demo",
            "project": "inventory",
            "principals": ["reviewer"],
            "allowed_uses": ["training", "evaluation"],
            "approved_by": "fixture-author",
            "rights_ref": "Synthetic test records",
        },
        include_fields=["entity", "question", "answer", "wrong"],
    )


def dataset(snapshot_ids, **kwargs):
    return DatasetSpec(
        name="review",
        snapshot_ids=snapshot_ids,
        input_field="question",
        target_field="answer",
        group_field="entity",
        rejected_field="wrong",
        metric="json_match",
        **kwargs,
    )


def test_immutable_snapshot_and_grouped_exports(tmp_path, source):
    store = SourceStore(tmp_path / "store")
    snapshot = store.snapshot(source)
    assert store.snapshot(source) == snapshot
    assert "path" not in snapshot["source"]
    records_path = tmp_path / "store/snapshots" / snapshot["id"] / "records.jsonl"
    assert "omit-me" not in records_path.read_text()
    spec = dataset([snapshot["id"]])
    result = store.build(spec)
    assert store.build(spec) == result
    folder = tmp_path / "store/datasets" / result["id"]
    splits = {}
    for line in (folder / "lineage.jsonl").read_text().splitlines():
        item = json.loads(line)
        assert item["snapshot_id"] == snapshot["id"]
        splits.setdefault(item["group"], set()).add(item["split"])
    assert len(splits) == 60 and all(len(values) == 1 for values in splits.values())
    assert sum(result["counts"].values()) == 120
    assert sum(result["group_counts"].values()) == 60
    for split in ("dev", "test"):
        for kind in ("sft", "dpo"):
            assert check_overlap(
                folder / f"train.{kind}.jsonl", folder / f"{split}.eval.jsonl", kind
            )["passed"]
    read_dataset(folder / "train.dpo.jsonl", "dpo")
    # Input reordering does not change an artifact, while a changed label does.
    rows = [json.loads(line) for line in source_path(source).read_text().splitlines()]
    source_path(source).write_bytes(jsonl(list(reversed(rows))))
    assert store.snapshot(source)["id"] == snapshot["id"]
    rows[0]["answer"] = {"review": False}
    source_path(source).write_bytes(jsonl(rows))
    changed = store.snapshot(source)
    assert changed["id"] != snapshot["id"]
    assert store.load("snapshots", snapshot["id"]) == snapshot


def source_path(source):
    from pathlib import Path

    return Path(source.path)


@pytest.mark.parametrize("file_name", ["manifest.json", "records.jsonl"])
def test_tampering_fails_without_repairing_old_artifact(tmp_path, source, file_name):
    store = SourceStore(tmp_path / "store")
    snapshot = store.snapshot(source)
    path = tmp_path / "store/snapshots" / snapshot["id"] / file_name
    path.write_text('{"corrupt":true}\n')
    with pytest.raises(ValueError, match="integrity"):
        store.load("snapshots", snapshot["id"])
    with pytest.raises(ValueError, match="integrity"):
        store.snapshot(source)
    assert path.read_text() == '{"corrupt":true}\n'


@pytest.mark.parametrize("conflict", [False, True])
def test_duplicate_prompts_are_rejected_even_across_groups(tmp_path, source, conflict):
    rows = [json.loads(line) for line in source_path(source).read_text().splitlines()]
    rows[1]["question"] = "  " + rows[0]["question"].upper() + "\n"
    rows[1]["entity"] = "different-entity"
    if conflict:
        rows[1]["answer"] = {"review": False}
        rows[1]["wrong"] = {"review": True}
    source_path(source).write_bytes(jsonl(rows))
    store = SourceStore(tmp_path / "store")
    snapshot = store.snapshot(source)
    with pytest.raises(ValueError, match="Conflicting|Duplicate normalized"):
        store.build(dataset([snapshot["id"]]))
    assert not (tmp_path / "store/datasets").exists()


def test_missing_fields_and_insufficient_groups_fail(tmp_path, source):
    source_path(source).write_bytes(
        jsonl([{"id": "one", "entity": "one", "question": "Q", "answer": {}, "wrong": {"a": 1}}])
    )
    store = SourceStore(tmp_path / "store")
    snapshot = store.snapshot(source)
    with pytest.raises(ValueError, match="Empty"):
        store.build(dataset([snapshot["id"]]))
    spec = dataset([snapshot["id"]]).model_copy(update={"input_field": "missing"})
    with pytest.raises(ValueError, match="missing mapped field"):
        store.build(spec)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"allowed_uses": ["reference"]}, "permit training"),
        ({"tenant": "other"}, "boundaries"),
        ({"project": "other"}, "boundaries"),
        ({"principals": ["other"]}, "common authorized"),
    ],
)
def test_policy_blocks_ineligible_or_cross_boundary_sources(tmp_path, source, change, message):
    store = SourceStore(tmp_path / "store")
    first = store.snapshot(source)
    policy = source.policy.model_copy(update=change)
    second = store.snapshot(source.model_copy(update={"policy": policy, "name": "other"}))
    with pytest.raises(ValueError, match=message):
        store.build(dataset([first["id"], second["id"]]))


def test_synthetic_and_customer_sources_cannot_mix(tmp_path, source):
    store = SourceStore(tmp_path / "store")
    first = store.snapshot(source)
    second = store.snapshot(source.model_copy(update={"evidence_kind": "customer"}))
    with pytest.raises(ValueError, match="mix customer and synthetic"):
        store.build(dataset([first["id"], second["id"]]))


def test_csv_projection_and_malformed_input(tmp_path, source):
    path = tmp_path / "erp.csv"
    path.write_text('id,question,answer,secret\n1,"Hello, world",yes,private\n')
    spec = source.model_copy(
        update={"kind": "erp_csv", "path": str(path), "include_fields": ["question", "answer"]}
    )
    rows, _ = read_source(spec)
    assert rows == [{"external_id": "1", "content": {"question": "Hello, world", "answer": "yes"}}]
    for content in (
        "id,id\n1,2\n",
        "id,question\n1\n",
        "id,question\n1,a,extra\n",
        'id,question\n1,"unclosed\n',
    ):
        path.write_text(content)
        with pytest.raises(ValueError, match="CSV"):
            read_source(spec)


@pytest.mark.parametrize("content", ['{"id":1,"id":2}', '{"id":1,"score":NaN}'])
def test_ambiguous_json_is_rejected(tmp_path, source, content):
    source_path(source).write_text(content)
    with pytest.raises(ValueError, match="JSON"):
        read_source(source)


def test_document_snapshot_excludes_secrets_symlinks_and_binary(tmp_path, source):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("Approved procedure")
    (docs / "secrets.json").write_text("private")
    (docs / ".env").write_text("private")
    (docs / "binary.txt").write_bytes(b"\x00text")
    (docs / "external.md").symlink_to(source_path(source))
    (docs / "dir-link").symlink_to(tmp_path, target_is_directory=True)
    spec = source.model_copy(update={"kind": "documents", "path": str(docs), "include_fields": []})
    records, revision = read_source(spec)
    assert [row["external_id"] for row in records] == ["guide.md"]
    assert revision["skipped_files"] == 5
    store = SourceStore(tmp_path / "store")
    snapshot = store.snapshot(spec)
    with pytest.raises(ValueError, match="explicitly labeled"):
        store.build(dataset([snapshot["id"]]))


def test_git_reads_only_committed_blobs_and_ignores_inherited_git_dir(
    tmp_path, source, monkeypatch
):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return (
            subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
            .stdout.decode()
            .strip()
        )

    git("init", "-q")
    (repo / "app.py").write_text("committed = True\n")
    (repo / "secrets.json").write_text("hidden")
    (repo / "link.py").symlink_to("app.py")
    git("add", ".")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "fixture",
    )
    commit = git("rev-parse", "HEAD")
    (repo / "app.py").write_text("uncommitted = True\n")
    (repo / "new.py").write_text("untracked = True\n")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "does-not-exist"))
    spec = source.model_copy(update={"kind": "git", "path": str(repo), "include_fields": []})
    records, revision = read_source(spec)
    assert records == [
        {"external_id": "app.py", "content": {"path": "app.py", "text": "committed = True\n"}}
    ]
    assert revision["commit"] == commit and revision["skipped_files"] == 2
    assert (repo / "app.py").read_text() == "uncommitted = True\n"


def test_limits_and_duplicate_record_ids_fail(source):
    with pytest.raises(ValueError, match="limit exceeded"):
        read_source(source.model_copy(update={"max_records": 1}))
    with pytest.raises(ValueError, match="max_file_bytes"):
        read_source(source.model_copy(update={"max_file_bytes": 10}))
    rows = source_path(source).read_text().splitlines()
    source_path(source).write_text(rows[0] + "\n" + rows[0])
    with pytest.raises(ValueError, match="unique"):
        read_source(source)


def test_json_preferences_cannot_differ_only_in_formatting(tmp_path, source):
    rows = [json.loads(line) for line in source_path(source).read_text().splitlines()]
    rows[0]["wrong"] = ' { "review" : true } '
    source_path(source).write_bytes(jsonl(rows))
    store = SourceStore(tmp_path / "store")
    snapshot = store.snapshot(source)
    with pytest.raises(ValueError, match="DPO choices"):
        store.build(dataset([snapshot["id"]]))


def test_document_scan_permission_failure_is_not_silently_omitted(tmp_path, source, monkeypatch):
    from faraday_compute import connectors

    def unreadable(root, *, followlinks, onerror):
        onerror(PermissionError("unreadable subtree"))
        return iter(())

    monkeypatch.setattr(connectors.os, "walk", unreadable)
    spec = source.model_copy(
        update={"kind": "documents", "path": str(tmp_path), "include_fields": []}
    )
    with pytest.raises(ValueError, match="Could not read a source directory"):
        read_source(spec)


def test_cli_demo_is_offline_reproducible_and_does_not_print_examples(tmp_path, monkeypatch):
    import socket

    def no_network(*args, **kwargs):
        raise AssertionError("Demo tried to use network")

    monkeypatch.setattr(socket, "create_connection", no_network)
    runner = CliRunner()
    destination = tmp_path / "demo"
    result = runner.invoke(app, ["data", "demo", str(destination)])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["evidence_kind"] == "synthetic"
    assert "Classify the next" not in result.output
    artifact_store = str(destination / "artifacts")
    snap = runner.invoke(
        app, ["data", "snapshot", str(destination / "source.yaml"), "--store", artifact_store]
    )
    assert snap.exit_code == 0, snap.output
    assert json.loads(snap.output)["id"] == report["snapshot"]["id"]
    rebuilt = runner.invoke(
        app, ["data", "build", str(destination / "dataset.yaml"), "--store", artifact_store]
    )
    assert rebuilt.exit_code == 0, rebuilt.output
    assert json.loads(rebuilt.output)["id"] == report["dataset"]["id"]
    verified = runner.invoke(
        app, ["data", "verify", "datasets", report["dataset"]["id"], "--store", artifact_store]
    )
    assert verified.exit_code == 0, verified.output
    assert runner.invoke(app, ["data", "demo", str(destination)]).exit_code == 1
    assert (
        runner.invoke(
            app, ["data", "verify", "snapshots", "../../escape", "--store", artifact_store]
        ).exit_code
        == 1
    )
    # Explicit source permission is mandatory rather than defaulting to customer approval.
    config = yaml.safe_load((destination / "source.yaml").read_text())
    del config["policy"]
    (destination / "source.yaml").write_text(yaml.safe_dump(config))
    assert runner.invoke(app, ["data", "snapshot", str(destination / "source.yaml")]).exit_code == 1
