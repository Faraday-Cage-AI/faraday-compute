"""Exercise target isolation through a real MCP client and independent local operators."""

import asyncio
import json
import sys
from dataclasses import replace

import pytest
from mcp import Client, StdioServerParameters
from test_inference import config
from test_inference import wire as wire
from test_managed_kube import setup
from test_synthetic_suites import RECIPE
from test_workspace_mcp import REVIEW, approval, operator, refused, tool

from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.inference import InferenceService
from faraday_compute.managed_runs import ManagedRuns
from faraday_compute.mcp.compute import load_targets
from faraday_compute.mcp.operator import Operator


def client(api, settings, targets):
    filename = settings.data_dir / "targets.json"
    filename.write_text(json.dumps({"tenant": settings.tenant, "targets": targets}))
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp"],
            env={
                "FARADAY_URL": str(api.base_url),
                "FARADAY_API_TOKEN": settings.token,
                "FARADAY_WORKSPACE": "home",
                "FARADAY_MCP_TARGETS_FILE": str(filename),
                "FARADAY_MCP_MAX_HOLD_USD": "0.05",
            },
        )
    )


def target(api, settings, limit=None):
    filename = settings.data_dir / "token"
    filename.write_text(settings.token)
    spec = {"url": str(api.base_url), "token_file": str(filename)}
    if limit is not None:
        spec["max_hold_usd"] = limit
    return spec


def test_parallel_discovery_isolated_previews_and_per_target_approvals(
    settings, wire, another_database
):
    other = replace(
        settings,
        data_dir=settings.data_dir / "second",
        token="canary" + "b" * 40,
        database_url=another_database(),
    )
    wrong = replace(
        settings,
        data_dir=settings.data_dir / "third",
        tenant="wrong",
        database_url=another_database(),
    )
    service = InferenceService(settings)
    service.register(config(wire))
    service.close()

    async def exercise():
        targets = {"cluster": target(second, other, "1"), "wrong": target(third, wrong)}
        async with client(api, settings, targets) as c:
            tools = {t.name: t.input_schema for t in (await c.list_tools()).tools}
            assert "compute_target" not in tools["list_compute_targets"]["properties"]
            for name, schema in tools.items():
                if name != "list_compute_targets":
                    assert "compute_target" in schema["required"]
                    assert schema["properties"]["compute_target"]["enum"] == [
                        "default",
                        "cluster",
                        "wrong",
                    ]
            found = await tool(c, "list_compute_targets")
            assert found["selection_required"] and found["model_requests_made"] == 0
            rows = found["targets"]
            assert [r["connected"] for r in rows] == [True, True, False]
            assert rows[1]["per_action_hold_usd"] == "0.05" and not rows[2]["starts_enabled"]
            assert not any(x in str(found) for x in ("canary", "127.0.0.1", "token_file"))
            await refused(c, "workspace")
            for bad in ("unknown", "wrong", None, str(second.base_url)):
                await refused(c, "workspace", compute_target=bad)
            await refused(c, "preview_paste", compute_target="default", content=other.token)
            a, b = await asyncio.gather(
                tool(c, "preview_synthetic", **RECIPE, count=16, compute_target="default"),
                tool(c, "preview_synthetic", **RECIPE, count=16, compute_target="cluster"),
            )
            assert a["compute_target"] == "default" and b["compute_target"] == "cluster"
            body = {**REVIEW, "preview_id": b["preview_id"]}
            await refused(c, "save_data", compute_target="default", **body)
            saved = await tool(c, "save_data", compute_target="cluster", **body)
            assert saved["compute_target"] == "cluster"
            assert not (await tool(c, "workspace", compute_target="default"))["items"]
            assert (await tool(c, "workspace", compute_target="cluster"))["items"]
            plan = await tool(
                c,
                "quote_inference",
                compute_target="default",
                model="test-model",
                prompts=["hello"],
                max_tokens=8,
            )
            await refused(c, "start_inference", compute_target="cluster", **approval(plan))
            assert not wire["requests"]
            result = await tool(c, "start_inference", compute_target="default", **approval(plan))
            assert result["compute_target"] == "default" and len(wire["requests"]) == 1

    with operator(settings) as api, operator(other) as second, operator(wrong) as third:
        asyncio.run(exercise())


def test_target_config_fails_closed(tmp_path, monkeypatch):
    token = tmp_path / "key"
    token.write_text("t" * 48)
    spec = {"url": "https://compute.test", "token_file": str(token)}
    filename = tmp_path / "targets.json"
    monkeypatch.setenv("FARADAY_MCP_TARGETS_FILE", str(filename))
    op = Operator("https://primary.test", "p" * 48, "ws-" + "a" * 16, "0.04")
    for alias, changes in (
        ("default", {}),
        (" compute", {}),
        ("bad/path", {}),
        ("cluster", {"url": "https://primary.test/"}),
        ("cluster", {"url": "http://compute.test"}),
        ("cluster", {"token": "canary"}),
        ("cluster", {"token_file": "relative"}),
        ("cluster", {"token_file": str(tmp_path / "missing")}),
        ("cluster", {"max_hold_usd": "-1"}),
    ):
        filename.write_text(
            json.dumps({"tenant": op.workspace, "targets": {alias: spec | changes}})
        )
        with pytest.raises(SystemExit, match="FARADAY_MCP_TARGETS_FILE"):
            load_targets(op)
    filename.write_text(json.dumps({"tenant": "wrong", "targets": {"cloud": spec}}))
    with pytest.raises(SystemExit):
        load_targets(op)
    filename.write_text('{"tenant":"demo","tenant":"demo","targets":{}}')
    with pytest.raises(SystemExit):
        load_targets(op)
    asyncio.run(op.http.aclose())


def test_cluster_compute_catalog_exposes_capabilities_without_mounts(settings):
    backend, _, _ = setup(settings)
    service = InferenceService(settings)
    try:
        runs = ManagedRuns(settings, backend.profile, service)
        row = runs.catalog()
        if cloud_only():
            assert row == {"available": False, "reason": CLOUD_REQUIRED, "models": []}
            return
        assert row["execution"] == "kubernetes"
        assert row["compute"]["device"] == "gpu" and row["compute"]["gpu_count"] == 1
        assert not row["compute"]["serve_saved"]
        assert len(row["compute"]["profile_sha256"]) == 64
        assert str(backend.compute.shared_root) not in str(row)
    finally:
        service.close()


@pytest.mark.parametrize("allow", [False, True])
def test_cluster_upload_to_lora_quote_without_gpu(settings, monkeypatch, allow):
    from test_managed_runs import create_budget
    from test_reviewed_uploads import upload

    from faraday_compute.managed_controller import ManagedController
    from faraday_compute.managed_models import ManagedProfile

    # Exercise the real authenticated API and quote. No controller or GPU calls in CI.
    backend, _, _ = setup(settings)
    profile = backend.profile.model_dump(mode="json")
    assert "kubernetes_customer_uploads" not in profile["compute"]
    profile["compute"]["kubernetes_customer_uploads"] = allow
    profile = ManagedProfile.model_validate(profile)
    file = settings.data_dir / "cluster.json"
    file.write_text(profile.model_dump_json())
    settings = replace(backend.settings, managed_profile=file)
    create_budget(settings).close()
    monkeypatch.setattr(ManagedController, "start", lambda self: None)
    monkeypatch.setattr(ManagedController, "accepting", lambda self: True)
    for changes in (
        {"network_policy_verified": False},
        {"apply_enabled": False},
        {"context": "other"},
    ):
        assert not profile.compute.customer_uploads_enabled(replace(settings, **changes))
    assert profile.compute.customer_uploads_enabled(settings) is allow

    async def exercise():
        from test_workspace_mcp import stdio

        async with stdio(api, settings) as c:
            row = (await tool(c, "list_compute_targets"))["targets"][0]
            if cloud_only():
                assert row["connected"] and not row["training_available"]
                assert "execution" not in row and "compute" not in row
                assert "managed_worker_unavailable" in row["customer_preflight"]["blockers"]
                return
            assert row["customer_uploads"] is allow and row["execution"] == "kubernetes"
            assert row["instance_choices"] == ["auto"]
            content = json.dumps(
                [
                    dict(
                        id=str(i),
                        prompt="Synthetic order " + str(i),
                        answer="ship" if i % 2 else "hold",
                    )
                    for i in range(40)
                ]
            )
            for kind in ("synthetic", "customer"):
                preview = await tool(
                    c, "preview_paste", content=content, format="json", evidence_kind=kind
                )
                body = {**REVIEW, "preview_id": preview["preview_id"], "project": row["project"]}
                if kind == "customer" and not allow:
                    await refused(c, "save_data", **body)
                    assert api.post("/v1/data/reviewed-uploads", json=upload()).status_code == 409
                    continue
                saved = await tool(c, "save_data", **body)
                quote = await tool(
                    c,
                    "quote_training",
                    name="order-check",
                    method="sft",
                    model="tiny",
                    dataset=saved["dataset"]["id"],
                    serving_requests=4,
                )
                assert quote["execution"] == "kubernetes" and not quote["reserved"]
                assert quote["compute"] == row["compute"] and quote["data_origin"] == kind
                assert quote["request"]["recipe"]["method"] == "sft"
            assert not api.get("/v1/managed-runs").json()["items"]

    with operator(settings) as api:
        asyncio.run(exercise())


@pytest.mark.parametrize("retain", [False, True])
def test_mcp_pins_the_permitted_cluster_before_sending_rows(settings, retain):
    import httpx
    from test_reviewed_uploads import upload

    from faraday_compute.mcp.data import Save, save_data
    from faraday_compute.mcp.operator import Problem

    profile = "e" * 64
    owner = dict(owner="customer", workspace="home", provider="azure", reference_suffix="1234")
    catalog = dict(
        customer_compute=owner,
        project="inventory-review",
        execution="kubernetes",
        customer_uploads=True,
        synthetic_only=False,
    )
    posts = []

    def handle(request):
        if request.method == "GET":
            assert request.url.path == "/v1/managed-runs/catalog"
            return httpx.Response(200, json=catalog)
        posts.append(request)
        return httpx.Response(201, json={"snapshot": {}, "dataset": {}})

    async def exercise():
        op = Operator(
            "http://localhost", settings.token, "home", transport=httpx.MockTransport(handle)
        )
        async with op.http:
            preview = op.remember("data", upload())
            save = Save(
                **{
                    **REVIEW,
                    "preview_id": preview,
                    "project": catalog["project"],
                    "approve_retained_copy": retain,
                }
            )
            with pytest.raises(Problem):
                await save_data(op, save)
            catalog["compute"] = {"profile_sha256": profile}
            owner["workspace"] = "ws-a1234567890abcde"
            with pytest.raises(Problem):
                await save_data(op, save)
            assert not posts
            owner["workspace"] = "home"
            await save_data(op, save)
            assert len(posts) == 1
            assert posts[0].headers["X-Faraday-Profile-SHA256"] == profile
            route = "eval-suites" if retain else "reviewed-uploads"
            assert posts[0].url.path == "/v1/data/" + route

    asyncio.run(exercise())


def test_customer_preflight_separates_catalog_upload_capacity_and_permission():
    from decimal import Decimal

    from faraday_compute.mcp.compute import customer_preflight

    allowance = dict(active_runs=0, max_active_runs=1, available_usd="0.15", history_full=False)
    catalog = dict(
        available=True,
        execution="aws-sagemaker",
        synthetic_only=False,
        customer_uploads=True,
        compute=dict(device="gpu", gpu_count=1),
        compute_allowance=allowance,
        idle_limit_seconds=90,
    )
    cap = Decimal("0.10")
    ready = customer_preflight(catalog, cap)
    assert ready["ready_for_training_quote"] and ready["approval_required"]
    assert ready["idle_limit_seconds"] == 90 and not ready["inference_allowance_available"]
    for changes in (
        dict(available=False),
        dict(synthetic_only=True),
        dict(customer_uploads=False),
        dict(execution="local-qualification"),
        dict(compute=dict(device="cpu", gpu_count=0)),
        dict(compute_allowance=dict(allowance, active_runs=1)),
        dict(compute_allowance=dict(allowance, history_full=True)),
        dict(compute_allowance=dict(allowance, available_usd="NaN")),
    ):
        result = customer_preflight(dict(catalog, **changes), cap)
        assert result["blockers"] and not result["ready_for_training_quote"]
        blocked = customer_preflight(dict(catalog, **changes), None)
        assert blocked["host_blockers"] == ["starts_disabled"]
        assert blocked["operator_blockers"] == result["blockers"]
        assert not blocked["ready_for_studio_quote"]
    assert customer_preflight(catalog, None)["blockers"] == ["starts_disabled"]


@pytest.mark.parametrize("retain", [False, True])
def test_reviewed_upload_preview_pins_project_provider_and_profile(settings, retain):
    import httpx

    from faraday_compute.mcp.data import BoundPaste, Save, preview_paste, save_data
    from faraday_compute.mcp.operator import Problem

    pin = "e" * 64
    owner = dict(owner="customer", workspace="home", provider="azure", reference_suffix="1234")
    catalog = dict(
        customer_compute=owner,
        project="inventory-review",
        execution="kubernetes",
        customer_uploads=True,
        synthetic_only=False,
        reviewed_sft_only=True,
        compute={"profile_sha256": pin},
    )
    posts = []

    def handle(request):
        if request.method == "GET":
            assert request.url.path == "/v1/managed-runs/catalog" and not request.content
            return httpx.Response(200, json=catalog)
        posts.append(request)
        return httpx.Response(201, json={"snapshot": {}, "dataset": {}})

    async def exercise():
        op = Operator(
            "http://localhost", settings.token, "home", transport=httpx.MockTransport(handle)
        )
        async with op.http:
            content = "id,prompt,answer\n" + "".join(f"{i},example {i},yes\n" for i in range(30))
            paste = BoundPaste(content=content, evidence_kind="customer")

            def save(preview):
                return Save(
                    **{
                        **REVIEW,
                        "preview_id": preview["preview_id"],
                        "project": "inventory-review",
                        "approve_retained_copy": retain,
                        "expected_preview_sha256": preview["preview_sha256"],
                    }
                )

            local = await preview_paste(op, paste)
            with pytest.raises(Problem, match="profile_sha256"):
                await save_data(op, save(local))
            paste.profile_sha256 = pin
            catalog["customer_uploads"] = False
            with pytest.raises(Problem):
                await preview_paste(op, paste)
            catalog["customer_uploads"] = True
            preview = await preview_paste(op, paste)
            assert preview["save_destination"]["customer_compute"] == owner
            assert preview["preview_sha256"] == local["preview_sha256"]
            review = save(preview)
            for target, key, change in (
                (catalog["compute"], "profile_sha256", "a" * 64),
                (catalog, "project", "different"),
                (owner, "reference_suffix", "2345"),
                (catalog, "customer_uploads", False),
            ):
                old, target[key] = target[key], change
                with pytest.raises(Problem):
                    await save_data(op, review)
                target[key] = old
            assert not posts
            await save_data(op, review)
            assert len(posts) == 1 and posts[0].headers["X-Faraday-Profile-SHA256"] == pin
            assert len(json.loads(posts[0].content)["rows"]) == 30

    asyncio.run(exercise())
