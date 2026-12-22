import json
import re

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app


def client_for(settings):
    return TestClient(create_app(settings), headers={"Authorization": f"Bearer {settings.token}"})


def test_studio_is_public_but_every_data_operation_requires_auth(settings):
    with TestClient(create_app(settings)) as client:
        page = client.get("/studio/")
        assert page.status_code == 200, page.text
        assert "Faraday Compute" in page.text
        assert settings.token not in page.text
        policy = page.headers["content-security-policy"]
        script_src = next(part for part in policy.split("; ") if part.startswith("script-src "))
        assert "'self'" in script_src and "'sha256-" in script_src, policy
        assert page.headers["cache-control"] == "no-cache"
        asset = re.search(r'"(/studio/_app/immutable/[^"]+)"', page.text)
        assert asset, page.text
        immutable = client.get(asset.group(1))
        assert immutable.status_code == 200, immutable.text
        assert immutable.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert client.get("/v1/data/workspace").status_code == 401
        assert client.post("/v1/data/demo").status_code == 401
        assert client.post("/v1/data/imports", json={}).status_code == 401
        assert client.post("/v1/data/datasets", json={}).status_code == 401
        assert client.get("/v1/data/artifacts/datasets/abc/files/manifest.json").status_code == 401


def test_studio_demo_persists_inspectable_downloadable_artifacts(settings):
    with client_for(settings) as client:
        workspace_response = client.get("/v1/data/workspace")
        assert workspace_response.json()["artifacts"] == []
        assert workspace_response.headers["cache-control"] == "no-store"
        response = client.post("/v1/data/demo")
        assert response.status_code == 201, response.text
        result = response.json()
        assert result["dataset"]["counts"] == {"train": 92, "dev": 18, "test": 10}
        assert client.post("/v1/data/demo").json()["dataset"]["id"] == result["dataset"]["id"]
        workspace = client.get("/v1/data/workspace").json()
        assert len(workspace["artifacts"]) == 2 and not workspace["errors"]
        identifier = result["dataset"]["id"]
        base = f"/v1/data/artifacts/datasets/{identifier}"
        manifest = client.get(base).json()
        assert manifest["policy"]["tenant"] == settings.tenant
        downloaded = client.get(base + "/files/test.eval.jsonl")
        assert downloaded.status_code == 200
        assert "attachment" in downloaded.headers["content-disposition"]
        assert len(downloaded.text.splitlines()) == 10
        assert client.get(base + "/files/not-an-artifact").status_code == 404
        assert client.get("/v1/data/artifacts/snapshots/" + "a" * 64).status_code == 404


def import_body():
    return {
        "name": "approved-export",
        "kind": "erp_jsonl",
        "project": "quote-review",
        "content": "\n".join(
            json.dumps(
                {
                    "id": str(i),
                    "entity": f"part-{i}",
                    "input": f"Review part {i}",
                    "expected": "review",
                }
            )
            for i in range(60)
        ),
        "evidence_kind": "synthetic",
        "principals": ["operator"],
        "rights_ref": "Generated test data",
        "approved_by": "test-author",
        "approved_for_training_and_evaluation": True,
    }


def test_unseeded_import_recovers_empty_test_split_without_moving_pinned_groups(settings):
    endpoint = "/v1/data/datasets"
    with client_for(settings) as client:

        def dataset(indices, label):
            source = import_body()
            source["content"] = "\n".join(
                json.dumps(
                    {
                        "id": str(i),
                        "entity": f"orders-705952a1-customer-{i % 40}",
                        "input": f"Review order {i}",
                        "expected": label,
                    }
                )
                for i in indices
            )
            imported = client.post("/v1/data/imports", json=source)
            assert imported.status_code == 201, imported.text
            return {
                "name": "order-evals",
                "snapshot_ids": [imported.json()["id"]],
                "input_field": "input",
                "target_field": "expected",
                "group_field": "entity",
            }

        def build(body):
            response = client.post(endpoint, json=body)
            assert response.status_code == 201, response.text
            return response.json()["id"]

        def assignments(identifier):
            url = f"/v1/data/artifacts/datasets/{identifier}/files/lineage.jsonl"
            rows = [json.loads(line) for line in client.get(url).text.splitlines()]
            return {(row["group"], row["split"]) for row in rows}

        body = dataset(range(40), "review")
        pinned = client.post(endpoint, json={**body, "split_seed": "faraday-v1"})
        assert pinned.status_code == 422 and "Empty test split" in pinned.text
        identifier = build(body)
        manifest = client.get(f"/v1/data/artifacts/datasets/{identifier}").json()
        assert manifest["counts"] == {"train": 28, "dev": 4, "test": 8}
        seed = manifest["spec"]["split_seed"]
        assert seed == "faraday-upload-v1-1"
        assert build(body) == build({**body, "split_seed": seed}) == identifier
        # Reverse the order, replace every label and add a second row for one customer.
        original = assignments(identifier)
        assert len(original) == 40
        assert assignments(build(dataset(reversed(range(41)), "hold"))) == original
        too_few = client.post(endpoint, json=dataset(range(2), "review"))
        assert too_few.status_code == 422 and "three independent groups" in too_few.text


def test_verified_source_preview_and_training_only_rl_export(settings):
    with client_for(settings) as client:
        imported = client.post("/v1/data/imports", json=import_body()).json()
        endpoint = f"/v1/data/snapshots/{imported['id']}/preview"
        response = client.get(endpoint)
        preview = response.json()
        assert response.headers["cache-control"] == "no-store"
        assert len(preview["sample"]) == 5 and preview["sampled_records"] == 50
        assert preview["suggestions"] == {
            "input_field": "input",
            "target_field": "expected",
            "group_field": "entity",
            "metric": "exact_match",
        }
        built = client.post(
            "/v1/data/datasets",
            json={
                "name": "preview-built",
                "snapshot_ids": [imported["id"]],
                "input_field": "input",
                "target_field": "expected",
                "group_field": "entity",
            },
        ).json()
        base = f"/v1/data/artifacts/datasets/{built['id']}/files/"
        assert client.get(base + "manifest.json").json()["spec"]["split_seed"] == "faraday-v1"
        prompts = [
            json.loads(line)["prompt"]
            for line in client.get(base + "train.rl.jsonl").text.splitlines()
        ]
        heldout = [
            json.loads(line)["input"]
            for line in client.get(base + "test.eval.jsonl").text.splitlines()
        ]
        assert len(prompts) == built["counts"]["train"] and not set(prompts) & set(heldout)
        client.headers.pop("Authorization")
        assert client.get(endpoint).status_code == 401


def test_ambiguous_fields_are_not_automatically_guessed(settings):
    body = import_body()
    body["content"] = json.dumps(
        {"id": "1", "prompt": "q", "question": "q2", "answer": {"ok": True}}
    )
    with client_for(settings) as client:
        imported = client.post("/v1/data/imports", json=body).json()
        preview = client.get(f"/v1/data/snapshots/{imported['id']}/preview").json()
        assert "input_field" not in preview["suggestions"]
        assert "group_field" not in preview["suggestions"]  # Record ID is not an entity ID.
        assert preview["suggestions"]["metric"] == "json_match"


def test_browser_import_build_and_input_boundary(settings):
    with client_for(settings) as client:
        body = import_body()
        for override in (
            {"approved_for_training_and_evaluation": False},
            {"approved_for_training_and_evaluation": 1},
            {"path": "/etc/passwd"},
            {"tenant": "other"},
        ):
            assert client.post("/v1/data/imports", json={**body, **override}).status_code == 422
        snapshot = client.post("/v1/data/imports", json=body)
        assert snapshot.status_code == 201, snapshot.text
        assert "Review part" not in snapshot.text
        built = client.post(
            "/v1/data/datasets",
            json={
                "name": "quote-review",
                "snapshot_ids": [snapshot.json()["id"]],
                "input_field": "input",
                "target_field": "expected",
                "group_field": "entity",
            },
        )
        assert built.status_code == 201, built.text
        assert built.json()["checks"]["group_overlap"] == 0
        assert (
            client.post("/v1/data/imports", content=b"x" * (2 * 1024 * 1024 + 1)).status_code == 413
        )


def test_workspace_surfaces_corruption_instead_of_claiming_success(settings):
    with client_for(settings) as client:
        result = client.post("/v1/data/demo").json()
        from pathlib import Path

        path = Path(result["snapshot"]["path"]) / "records.jsonl"
        path.write_text("corrupted")
        workspace = client.get("/v1/data/workspace").json()
        assert workspace["errors"][0]["id"] == result["snapshot"]["id"]
        response = client.get(f"/v1/data/artifacts/snapshots/{result['snapshot']['id']}")
        assert response.status_code == 422


def test_cli_and_studio_share_the_default_tenant_store(settings, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    with client_for(settings) as client:
        dataset = client.post("/v1/data/demo").json()["dataset"]
    result = CliRunner().invoke(app, ["data", "verify", "datasets", dataset["id"]])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["id"] == dataset["id"]


def test_workspace_pages_keep_saved_datasets_visible_among_many_sources(settings):
    from faraday_compute.source_data import SourceStore

    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    with client_for(settings) as client:
        demo = client.post("/v1/data/demo").raise_for_status().json()
        sources = {demo["snapshot"]["id"]}
        for i in range(205):
            sources.add(
                store._write("snapshots", {"record_count": i}, {"records.jsonl": b"{}"})["id"]
            )
        route = "/v1/data/workspace"
        first = client.get(route).raise_for_status().json()
        assert first["total"] == 207 and first["truncated"] and first["next_offset"] == 200
        assert first["artifacts"][0]["id"] == demo["dataset"]["id"]
        pin = {"inventory": first["inventory"]}
        more = {**pin, "offset": first["next_offset"]}
        second = client.get(route, params=more).raise_for_status().json()
        assert not second["truncated"] and second["next_offset"] is None
        rows = first["artifacts"] + second["artifacts"]
        assert len(rows) == 207 and {r["id"] for r in rows} == sources | {demo["dataset"]["id"]}
        filtered = client.get(route, params={**pin, "kind": "datasets"}).raise_for_status().json()
        assert filtered["total"] == 1 and filtered["artifacts"] == rows[:1]
        for invalid in (
            {"limit": 201},
            {"limit": 0},
            {"offset": -1},
            {"kind": "all"},
            {"inventory": "bad"},
        ):
            assert client.get(route, params=invalid).status_code == 422
        store._write("datasets", {"counts": {"train": 1}}, {"train.sft.jsonl": b"{}"})
        assert client.get(route, params=more).status_code == 409


def test_workspace_corrupted_page_consumes_a_slot_without_hiding_following_data(settings):
    from pathlib import Path

    with client_for(settings) as client:
        demo = client.post("/v1/data/demo").raise_for_status().json()
        Path(demo["dataset"]["path"], "manifest.json").write_text("{}")
        route = "/v1/data/workspace"
        first = client.get(route, params={"limit": 1}).raise_for_status().json()
        assert not first["artifacts"] and first["errors"][0]["id"] == demo["dataset"]["id"]
        second = (
            client.get(
                route,
                params={
                    "limit": 1,
                    "offset": first["next_offset"],
                    "inventory": first["inventory"],
                },
            )
            .raise_for_status()
            .json()
        )
        assert second["artifacts"][0]["id"] == demo["snapshot"]["id"] and not second["truncated"]
