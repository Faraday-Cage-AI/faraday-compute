"""One reviewed destination per workspace. No external provider clients."""

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_managed_kube import setup
from test_managed_sagemaker import ACCOUNT, Session, evaluating
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import operator, stdio, tool
from test_workspaces import login
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.customer_compute import check_cluster, cluster_binding
from faraday_compute.kubernetes import ClusterError
from faraday_compute.managed_cli import managed
from faraday_compute.managed_models import ManagedProfile
from faraday_compute.managed_serving import SavedServing
from faraday_compute.source_data import encode, sha


def connect(runs, cloud, monkeypatch, tmp_path, space="home", method="container-role"):
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    monkeypatch.setattr("botocore.session.Session", lambda: Session(cloud, method))
    raw = runs.profile.model_dump(mode="json")
    assert "customer_cloud" not in raw and sha(encode(raw)) == runs.profile_sha256()
    if space != "home":
        raw["tenant"] = space
    profile = tmp_path / "reviewed.json"
    profile.write_bytes(encode(raw))
    path = tmp_path / "customer.json"
    res = CliRunner().invoke(
        managed,
        [
            "connect",
            str(profile),
            "--provider",
            "aws",
            "--tenant",
            raw["tenant"],
            "--workspace",
            space,
            "--out",
            str(path),
        ],
    )
    return path, res


def test_connect_and_dispatch_only_with_reviewed_identity(aws_managed, monkeypatch, tmp_path):
    runs, backend, cloud, request = aws_managed
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0, (result.output, result.exception)
    assert not path.stat().st_mode & 0o077
    assert [call[0] for call in cloud.calls] == [
        "get_caller_identity",
        "get_public_access_block",
        "get_bucket_encryption",
        "get_bucket_location",
    ]
    assert all(body["ExpectedBucketOwner"] == ACCOUNT for _, body in cloud.calls[1:])
    assert ACCOUNT not in result.output and "arn:" not in result.output
    old = runs.profile_sha256()
    runs.profile.customer_cloud = ManagedProfile.model_validate_json(
        path.read_bytes()
    ).customer_cloud
    backend.preflight()
    new = runs.profile_sha256()
    assert new != old and json.loads(result.output)["profile_sha256"] == new
    app = create_app(replace(runs.settings, managed_profile=path))
    runs = app.state.managed_runs
    monkeypatch.setattr(runs.controller, "accepting", lambda: True)
    api = TestClient(app, headers={"Authorization": "Bearer " + runs.settings.token})
    root = "/v1/managed-runs"
    visible = dict(
        owner="customer", provider="aws", workspace="home", reference_suffix=ACCOUNT[-4:]
    )
    catalog = api.get(root + "/catalog").json()
    assert catalog["customer_compute"] == visible

    async def mcp_preview(remote):
        async with stdio(remote, runs.settings) as client:
            targets = await tool(client, "list_compute_targets")
            assert targets["targets"][0]["customer_compute"] == visible
            offered = await tool(client, "training_catalog")
            assert offered["customer_compute"] == visible
            review = await tool(
                client,
                "quote_training",
                name="example",
                dataset=request.source.id,
                model=request.model,
                method="sft",
                serving_requests=2,
                inspect_only=True,
            )
            assert review["customer_compute"] == visible
            assert not review["reserved"] and ACCOUNT not in str(review)

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(mcp_preview(remote))
    body = request.model_dump(mode="json")
    quote = api.post(root + "/prepare", json=body)
    assert quote.status_code == 200, quote.text
    assert quote.json()["customer_compute"] == visible
    for token in (None, old):
        headers = {"X-Faraday-Profile-SHA256": token} if token else {}
        assert api.post(root, json=body, headers=headers).status_code == 409
    assert not runs.list()["items"]
    headers = {"X-Faraday-Profile-SHA256": new}
    assert (
        api.post(root, json={**body, "customer_cloud": visible}, headers=headers).status_code == 422
    )
    receipt = api.post(root, json=body, headers=headers)
    assert receipt.status_code == 202, receipt.text
    assert receipt.json()["customer_compute"] == visible
    assert api.post(root, json=body, headers=headers).json()["id"] == receipt.json()["id"]
    assert len(runs.list()["items"]) == 1
    assert ACCOUNT not in str([quote.json(), catalog, receipt.json()])
    assert not any(op.startswith("create_") for op, _ in cloud.calls)
    identifier = receipt.json()["id"]
    for _ in range(3):
        runs.controller.tick(identifier)
    jobs = [body for op, body in cloud.calls if op == "create_training_job"]
    assert len(jobs) == 1 and jobs[0]["RoleArn"] == runs.profile.compute.aws.execution_role_arn
    assert jobs[0]["EnableNetworkIsolation"]
    assert runs.get(identifier)["customer_compute"] == visible
    assert runs.get(identifier)["phase"] == "training"


def test_never_write_a_profile_for_static_aws_keys(aws_managed, monkeypatch, tmp_path):
    runs, _, cloud, _ = aws_managed
    path, result = connect(runs, cloud, monkeypatch, tmp_path, method="env")
    assert result.exit_code != 0 and "workload role" in result.output
    assert not path.exists() and not cloud.calls


def test_customer_workspace_does_not_lend_its_profile_to_home_or_neighbors(
    access, aws_managed, monkeypatch, tmp_path
):
    runs, _, cloud, _ = aws_managed
    settings = access[0]
    headers = login(access)
    with TestClient(create_app(settings), headers=headers) as api:
        a, b = (
            api.post("/v1/workspaces", json={"name": name}).json()["id"]
            for name in ("My cloud", "Second")
        )
    runs.profile.compute.aws.synthetic_only = True
    path, result = connect(runs, cloud, monkeypatch, tmp_path, space=a)
    assert result.exit_code == 0, (result.output, result.exception)
    bound = replace(settings, managed_profile=path, apply_enabled=True)
    with TestClient(create_app(bound), headers=headers) as api:
        root = "/v1/managed-runs/catalog"
        for prefix in ("", f"/w/{b}"):
            response = api.get(prefix + root)
            assert response.status_code == 200 and response.json()["available"] is False
            assert "customer_compute" not in response.json()
        catalog = api.get(f"/w/{a}" + root)
        assert catalog.status_code == 200, catalog.text
        assert catalog.json()["available"] and catalog.json()["customer_compute"]["workspace"] == a
        assert (
            api.get(f"/w/{a}" + root, headers=login(access, "guest@example.com")).status_code == 403
        )
        info = api.get(f"/w/{a}/v1/data/workspace").json()
        assert info["synthetic_only"] and not info["apply_enabled"] and not info["cluster_context"]
        assert not api.app.state.managed_runs.profile
        assert ACCOUNT not in catalog.text
    assert not any(op.startswith("create_") for op, _ in cloud.calls)


@pytest.mark.parametrize(
    "provider,account,prefix",
    [
        (
            "azure",
            "31b5dc8e-f896-43d2-9512-89568b370830",
            "azure:///subscriptions/{}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/1",
        ),
        ("gcp", "project-27", "gce://{}/us-central1-b/worker"),
        ("kubernetes", None, ""),
    ],
)
def test_attest_both_pools_and_detect_recreated_storage(settings, provider, account, prefix):
    backend, _, _ = setup(settings)
    profile = backend.profile

    def uid():
        return str(uuid4())

    volume = uid()
    ns = uid()
    pools = []

    class Probe:
        def run(self, *args):
            assert args[0] == "get"
            if args[1] == "namespace":
                return json.dumps(
                    dict(metadata=dict(uid=ns, labels={"faraday.compute/tenant": profile.tenant}))
                )
            if args[1] == "pvc":
                return json.dumps(
                    dict(
                        metadata=dict(uid=volume),
                        status=dict(phase="Bound"),
                        spec=dict(accessModes=["ReadWriteMany"]),
                    )
                )
            assert args[1] == "nodes"
            pools.append(args[3])
            return json.dumps(dict(items=[dict(spec=dict(providerID=prefix.format(account)))]))

    probe = Probe()
    profile.customer_cloud = cluster_binding(probe, profile, "home", provider, account)
    check_cluster(probe, profile)
    trusted = replace(backend.settings, context=profile.compute.context)
    assert profile.synthetic_only(trusted)
    profile.compute.kubernetes_customer_uploads = True
    assert not profile.synthetic_only(trusted)
    assert profile.synthetic_only(replace(trusted, context="stale"))
    if account:
        assert set(pools) == {"faraday.compute/pool=training", "faraday.compute/pool=inference"}
        with pytest.raises(ClusterError):
            cluster_binding(
                probe, profile, "home", provider, account.replace("3", "4").replace("27", "33")
            )
    assert not account or account not in str(profile.customer_cloud.summary())
    volume = uid()
    with pytest.raises(ClusterError, match="changed"):
        check_cluster(probe, profile)


def test_customer_compute_stays_pinned_through_evaluation_reuse_and_shutdown(
    aws_managed, monkeypatch, tmp_path
):
    runs, backend, cloud, _ = aws_managed
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    runs.profile.customer_cloud = ManagedProfile.model_validate_json(
        path.read_bytes()
    ).customer_cloud
    backend.preflight()
    account = runs.profile.customer_cloud.summary()
    run, endpoint = evaluating(aws_managed, monkeypatch)
    identifier = run["id"]
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "serving"
    assert runs.get(identifier)["customer_compute"] == account
    saved = SavedServing(runs)
    warm = saved.quote(identifier, 900, 5, prefer_warm=True)
    assert warm["action"] == "reuse" and warm["customer_compute"] == account
    assert warm["additional_compute_hold_usd"] == "0"
    runs.stop(identifier, "operator")
    runs.controller.tick(identifier)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopped"
    again = saved.quote(identifier, 900, 5, prefer_warm=True)
    assert again["action"] == "start" and again["customer_compute"] == account
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1
