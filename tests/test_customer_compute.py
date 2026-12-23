"""One reviewed destination per workspace. No external provider clients."""

import asyncio
import json
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_managed_kube import setup
from test_managed_sagemaker import ACCOUNT, Session, evaluating, review_session
from test_managed_sagemaker import aws_managed as aws_managed
from test_training_drafts import choice, planning
from test_training_drafts import sources as sources
from test_workspace_mcp import operator, stdio, tool
from test_workspaces import login
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.compute_policy import cloud_only
from faraday_compute.customer_compute import CustomerCloud, check_cluster, cluster_binding
from faraday_compute.customer_connect import connect_profile, reviewed_profile
from faraday_compute.kubernetes import ClusterError, Kubernetes
from faraday_compute.managed_cli import managed
from faraday_compute.managed_models import ManagedProfile, ManagedRunCreate
from faraday_compute.managed_serving import SavedServing
from faraday_compute.mcp.operator import Problem
from faraday_compute.mcp.serving import Recheck, Serving, _recheck_plan, serving_plan
from faraday_compute.mcp.training import review_blocks
from faraday_compute.source_data import encode, sha
from faraday_compute.store import Conflict
from faraday_compute.training_draft_models import TrainingDraftCreate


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


def test_aws_rate_template_matches_pool_and_hides_profile(aws_managed, monkeypatch, tmp_path):
    runs, _, cloud, _ = aws_managed
    monkeypatch.delenv("FARADAY_SAGEMAKER_RATES", raising=False)
    path = tmp_path / "profile.json"
    sheet = tmp_path / "rates.json"
    path.write_bytes(encode(runs.profile.model_dump(mode="json")))

    def check(*args):
        return CliRunner().invoke(managed, ["rates", str(path), *args])

    assert check().exit_code != 0
    made = check("--template", str(sheet))
    assert made.exit_code == 0 and json.loads(made.output)["status"] == "template"
    assert ACCOUNT not in made.output + sheet.read_text()
    assert not sheet.stat().st_mode & 0o077
    price = json.loads(sheet.read_text())
    placeholders = {k: "REPLACE_USD_PER_HOUR" for k in runs.profile.compute.aws.instance_types}
    assert price == {
        "region": runs.profile.compute.aws.region,
        "reviewed_on": "REPLACE_YYYY-MM-DD",
        "training": placeholders,
        "serving": placeholders,
    }
    monkeypatch.setenv("FARADAY_SAGEMAKER_RATES", str(sheet))
    assert check().exit_code != 0
    price.update(
        reviewed_on="2026-12-01",
        training={k: "1.2" for k in placeholders},
        serving={k: "1.1" for k in placeholders},
    )
    sheet.write_text(json.dumps(price))
    assert check("--template", str(sheet)).exit_code != 0
    assert json.loads(sheet.read_text()) == price
    verified = check()
    assert verified.exit_code == 0 and not cloud.calls
    assert json.loads(verified.output) == {
        "basis": "reviewed_rates",
        "instances": 2,
        "reviewed_on": "2026-12-01",
    }
    output, connected = connect(runs, cloud, monkeypatch, tmp_path)
    assert connected.exit_code == 0 and output.is_file()
    assert json.loads(connected.output)["pricing"] == json.loads(verified.output)
    assert json.loads(CliRunner().invoke(managed, ["rates", str(output)]).output) == json.loads(
        verified.output
    )
    assert "reviewed_on" not in output.read_text()


@pytest.mark.parametrize(
    "fault", ["missing", "secret", "wrong_pool", "over_ceiling", "region", "duplicate"]
)
def test_aws_rejects_bad_price_file_before_connect(aws_managed, monkeypatch, tmp_path, fault):
    runs, _, cloud, _ = aws_managed
    sheet = tmp_path / "sensitive-operator-path"
    table = {k: "1.2" for k in runs.profile.compute.aws.instance_types}
    price = {
        "region": runs.profile.compute.aws.region,
        "reviewed_on": "2026-12-01",
        "training": table,
        "serving": table,
    }
    if fault == "secret":
        price["private-material"] = "sensitive-text"
    elif fault == "wrong_pool":
        price["training"] = {"ml.g5.xlarge": "1"}
    elif fault == "over_ceiling":
        price["serving"] = {k: "999" for k in table}
    elif fault == "region":
        price["region"] = "us-west-2"
    if fault != "missing":
        data = json.dumps(price)
        sheet.write_text(data if fault != "duplicate" else '{"region":"bad",' + data[1:])
    monkeypatch.setenv("FARADAY_SAGEMAKER_RATES", str(sheet))
    output, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code != 0 and "FARADAY_SAGEMAKER_RATES" in result.output
    assert not cloud.calls and not output.exists()
    assert "private-material" not in result.output and "sensitive-" not in result.output


def test_no_sagemaker_file_for_cluster(settings, tmp_path):
    backend, driver, _ = setup(settings)
    path = tmp_path / "cluster.json"
    path.write_bytes(encode(backend.profile.model_dump(mode="json")))
    sheet = tmp_path / "rates.json"
    result = CliRunner().invoke(managed, ["rates", str(path), "--template", str(sheet)])
    assert result.exit_code != 0 and "profile hourly rate" in result.output
    assert not sheet.exists() and not driver.objects


def test_connect_and_dispatch_only_with_reviewed_identity(aws_managed, monkeypatch, tmp_path):
    runs, backend, cloud, request = aws_managed
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0, (result.output, result.exception)
    assert json.loads(result.output)["pricing"] == {"basis": "unpriced"}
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


@pytest.mark.parametrize(
    "provider,account",
    [
        ("aws", None),
        ("azure", "31b5dc8e-f896-43d2-9512-89568b370830"),
        ("gcp", "customer-prod-a1"),
        ("kubernetes", None),
    ],
)
def test_check_local_only_reads_the_profile(
    aws_managed, settings, tmp_path, monkeypatch, provider, account
):
    runs, _, cloud, _ = aws_managed
    profile = runs.profile if provider == "aws" else setup(settings)[0].profile
    source = tmp_path / "profile-review.json"
    source.write_bytes(encode(profile.model_dump(mode="json")))
    original = source.read_bytes()

    def forbid(*args, **kwargs):
        pytest.fail(
            "File checks must not load operator secrets, contact providers or persist a binding"
        )

    monkeypatch.setattr("faraday_compute.managed_cli.Settings.from_env", forbid)
    for target in ("Kubernetes", "SageMakerBackend", "pricing", "write_once"):
        monkeypatch.setattr("faraday_compute.customer_connect." + target, forbid)
    argv = [
        "connect",
        str(source),
        "--provider",
        provider,
        "--workspace",
        "home",
        "--tenant",
        profile.tenant,
    ]
    if account:
        argv += ["--account", account]
    runner = CliRunner()
    argv += ["--project", profile.project]
    result = runner.invoke(managed, [*argv, "--check-local"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["status"] == "profile_checked" and data["provider"] == provider
    assert data["provider_checked"] is False and data["profile_written"] is False
    assert (account or ACCOUNT) not in result.output and profile.approval_ref not in result.output
    out = tmp_path / "connection.json"
    mismatch = [*argv[:-1], "different-project"]
    for options in (["--check-local"], ["--out", str(out)]):
        if "--out" in options:
            # Connecting loads operator settings, but a mismatch must stop before provider access.
            monkeypatch.setattr("faraday_compute.managed_cli.Settings.from_env", lambda: settings)
        error = runner.invoke(managed, [*mismatch, *options])
        assert error.exit_code == 1 and "project" in error.output
        assert profile.project not in error.output and not out.exists() and not cloud.calls
    for options in ([], ["--check-local", "--out", str(out)]):
        error = runner.invoke(managed, [*argv, *options])
        assert error.exit_code == 1 and "either" in error.output
    assert source.read_bytes() == original and not out.exists() and not cloud.calls


def test_check_local_reports_only_safe_setup_issues(settings, tmp_path):
    profile = setup(settings)[0].profile
    source = tmp_path / "company-profile.json"
    args = ["connect", str(source), "--check-local", "--tenant", profile.tenant]

    def rejected(message, provider="kubernetes", workspace="home", *extra):
        result = CliRunner().invoke(
            managed, [*args, "--provider", provider, "--workspace", workspace, *extra]
        )
        assert result.exit_code == 1 and message in result.output, result.output
        assert "private-value" not in result.output

    data = profile.model_dump(mode="json")
    source.write_bytes(
        encode({**data, "approval_ref": "REPLACE_APPROVAL", "private-value": "REPLACE_SECRET"})
    )
    rejected("approval_ref")
    source.write_bytes(encode(data))
    rejected("workspace ID", "kubernetes", "private-value")
    rejected("tenant", "kubernetes", "ws-0123456789abcdef")
    rejected("SageMaker", "aws")
    rejected("Omit --account", "kubernetes", "home", "--account", "private-value")
    rejected("--account", "gcp")
    rejected("--account", "azure", "home", "--account", "private-value")
    data["compute"]["network_policy_verified"] = False
    source.write_bytes(encode(data))
    rejected("compute.network_policy_verified")


def test_setup_rejects_unfilled_approvals_duplicate_keys_and_hides_bad_input(settings, tmp_path):
    backend, _, _ = setup(settings)
    data = backend.profile.model_dump(mode="json")
    path = tmp_path / "profile.json"
    path.write_bytes(encode({**data, "approval_ref": "REPLACE_APPROVAL_REFERENCE"}))
    with pytest.raises(ValueError, match="REPLACE_"):
        reviewed_profile(path)
    path.write_text('{"project":"another",' + json.dumps(data)[1:])
    with pytest.raises(ValueError, match="duplicate keys"):
        reviewed_profile(path)
    path.write_bytes(encode({**data, "tenant": "sensitive value", "private input": True}))
    with pytest.raises(ValueError, match="tenant") as error:
        reviewed_profile(path)
    assert "sensitive" not in str(error.value) and "private input" not in str(error.value)


def test_wrong_account_stops_before_reading_storage(aws_managed, monkeypatch, tmp_path):
    runs, _, cloud, _ = aws_managed
    monkeypatch.setattr(cloud, "get_caller_identity", lambda: {"Account": "999999999999"})
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code != 0 and "workload role" in result.output
    assert not path.exists() and not cloud.calls


def test_never_write_a_profile_for_static_aws_keys(aws_managed, monkeypatch, tmp_path):
    runs, _, cloud, _ = aws_managed
    path, result = connect(runs, cloud, monkeypatch, tmp_path, method="env")
    assert result.exit_code != 0 and "workload role" in result.output
    assert not path.exists() and not cloud.calls


@pytest.mark.parametrize("enabled", [False, True])
def test_customer_workspace_does_not_lend_its_profile_to_home_or_neighbors(
    access, aws_managed, monkeypatch, tmp_path, enabled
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
    bound = replace(settings, managed_profile=path, apply_enabled=enabled)
    with TestClient(create_app(bound), headers=headers) as api:
        root = "/v1/managed-runs/catalog"
        for prefix in ("", f"/w/{b}"):
            response = api.get(prefix + root)
            assert response.status_code == 200 and response.json()["available"] is False
            assert "customer_compute" not in response.json()
            assert "compute_profile" not in api.get(prefix + "/v1/workspace-budget").json()
        budget = api.get(f"/w/{a}/v1/workspace-budget").json()["compute_profile"]
        assert budget["customer_compute"]["workspace"] == a
        assert ACCOUNT not in str(budget)
        with monkeypatch.context() as configured:
            configured.setattr("faraday_compute.config.Settings.from_env", lambda: bound)
            result = CliRunner().invoke(
                managed,
                [
                    "workspace-budget",
                    "--workspace",
                    a,
                    "--profile-sha256",
                    budget["profile_sha256"],
                ],
            )
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["compute_profile"] == budget
        catalog = api.get(f"/w/{a}" + root)
        assert catalog.status_code == 200, catalog.text
        assert catalog.json()["available"] is enabled
        assert catalog.json().get("customer_setup_only", False) is not enabled
        assert catalog.json()["customer_compute"]["workspace"] == a
        assert "workspace_policy" not in catalog.json()
        for prefix in ("", f"/w/{a}", f"/w/{b}"):
            refresh = api.get(prefix + root, params={"include_workspace_policy": True})
            assert refresh.status_code == 200
            assert "no-store" in refresh.headers["cache-control"]
            workspace = api.get(prefix + "/v1/data/workspace").json()
            assert refresh.json()["workspace_policy"] == {
                key: workspace[key]
                for key in ("tenant", "workspace_role", "synthetic_only", "eval_suites")
            }
            assert refresh.json()["workspace_policy"]["synthetic_only"] == (prefix == f"/w/{a}")
        assert catalog.json()["minimum_text_budget_blocks"] == []
        # The operator must inspect the bound workspace even with launches off.
        assert (
            api.post(
                f"/w/{a}/v1/workspace-budget",
                json={
                    "expected_profile_sha256": budget["profile_sha256"],
                    "limit_usd": "0",
                    "storage_reserve_usd": "0",
                    "projects": [],
                    "reset_day": 1,
                    "expected_revision": 0,
                },
            ).status_code
            == 200
        )
        seen = list(cloud.calls)
        blocks = api.get(f"/w/{a}" + root).json()["minimum_text_budget_blocks"]
        assert len(blocks) == 1 and blocks[0]["reason"] == "workspace"
        with monkeypatch.context() as configured:
            configured.setattr("faraday_compute.config.Settings.from_env", lambda: bound)
            result = CliRunner().invoke(managed, ["training-minimum"])
        assert result.exit_code == 0, result.output
        report = json.loads(result.stdout)
        assert report["workspace"] == a and report["minimum_text_budget_blocks"] == blocks
        assert api.get("/v1/workspace-budget").json()["revision"] == 0
        assert cloud.calls == seen
        assert (
            api.get(f"/w/{a}" + root, headers=login(access, "guest@example.com")).status_code == 403
        )
        verify = "/v1/managed-runs/verify-connection"
        pin = {"X-Faraday-Profile-SHA256": catalog.json()["compute"]["profile_sha256"]}
        seen = list(cloud.calls)
        for prefix in ("", f"/w/{b}"):
            assert api.post(prefix + verify, headers=pin).status_code == 409
            assert (
                api.post(prefix + verify, headers=pin, json={"gpu_quotas": True}).status_code == 409
            )
        assert cloud.calls == seen
        verified = api.post(f"/w/{a}" + verify, headers=pin)
        assert verified.status_code == 200, verified.text
        assert verified.json()["customer_compute"] == catalog.json()["customer_compute"]
        assert verified.json().get("customer_setup_only", False) is not enabled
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
        ("gcp", "customer-prod-a1", "gce://{}/us-central1-b/worker"),
        ("kubernetes", None, ""),
    ],
)
def test_attest_both_pools_and_detect_recreated_storage(
    settings, provider, account, prefix, tmp_path, monkeypatch
):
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
    trusted = replace(backend.settings, context=profile.compute.context)
    expected = cluster_binding(probe, profile, "home", provider, account)
    monkeypatch.setattr("faraday_compute.customer_connect.Kubernetes", lambda _: probe)
    source = tmp_path / "profile.json"
    source.write_bytes(encode(profile.model_dump(mode="json")))
    dest = tmp_path / "bound.json"
    args = (trusted, source, provider, "home", profile.tenant, account, dest)
    if cloud_only():
        with pytest.raises(ValueError, match="SageMaker"):
            connect_profile(*args)
        assert not dest.exists()
    else:
        result = connect_profile(*args)
        assert result["customer_compute"] == expected.summary()
        assert reviewed_profile(dest).customer_cloud == expected
        from faraday_compute.customer_compute import destination_checks
        from faraday_compute.customer_connect import verify_connection

        monkeypatch.setattr("faraday_compute.customer_compute.Kubernetes", lambda _: probe)
        proof = verify_connection(trusted, reviewed_profile(dest), "home", result["profile_sha256"])
        assert proof["customer_compute"] == expected.summary()
        assert proof["checks"] == destination_checks(provider)
        assert volume not in str(proof) and ns not in str(proof)
        previous = volume
        volume = uid()
        with pytest.raises(Conflict, match="cluster"):
            verify_connection(trusted, reviewed_profile(dest), "home", result["profile_sha256"])
        volume = previous
        assert volume not in str(result) and ns not in str(result)
    profile.customer_cloud = expected
    check_cluster(probe, profile)
    assert profile.synthetic_only(trusted)
    profile.compute.kubernetes_customer_uploads = True
    assert not profile.synthetic_only(trusted)
    assert profile.synthetic_only(replace(trusted, context="stale"))
    if account:
        assert set(pools) == {"faraday.compute/pool=training", "faraday.compute/pool=inference"}
        other = ("4" if provider == "azure" else "d") + account[1:]
        assert other != account and other[-4:] == account[-4:]
        with pytest.raises(ClusterError):
            cluster_binding(probe, profile, "home", provider, other)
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
    proposal = ManagedRunCreate.model_validate(runs.journal.get(identifier)["request"])
    proposal = proposal.model_copy(update={"id": uuid4()})
    base = runs.files.starting_folder(runs.journal.get(identifier))
    retired = tmp_path / "retired"
    base.rename(retired)
    preview = runs.prepare(proposal, include_blocked=True)
    assert preview["saved_model"]["action"] == "reuse"
    assert preview["launch_blocked"] == {"reason": "model_files"}
    assert preview["reserved"] is False
    retired.rename(base)
    runs.stop(identifier, "operator")
    runs.controller.tick(identifier)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopped"
    monkeypatch.setenv(
        "FARADAY_SAGEMAKER_BASE_EVAL_DIGEST",
        runs.serving_digest or runs.profile.compute.aws.serving_image.split("@")[1],
    )
    assert saved.quote_evaluation(identifier, "base", 900)["target"] == "base"
    base.rename(retired)
    preview = runs.prepare(proposal, include_blocked=True)
    assert preview["saved_model"]["action"] == "start"
    assert preview["saved_model"]["run_id"] == identifier
    assert preview["launch_blocked"] == {"reason": "model_files"}
    assert preview["next_action"] == "restore_model_files"
    assert preview["reserved"] is False
    review_blocks(preview, True, customer_training=True)
    with pytest.raises(Problem):
        review_blocks(preview, False, customer_training=True)
    with pytest.raises(Problem):
        review_blocks(preview, True)
    with pytest.raises(Conflict, match="base model files"):
        saved.quote_evaluation(identifier, "base", 900)
    assert saved.quote_evaluation(identifier, "checkpoint", 900)["target"] == "checkpoint"
    again = saved.quote(identifier, 900, 5, prefer_warm=True)
    assert again["action"] == "start" and again["customer_compute"] == account
    request = review_session(runs, identifier)
    before = runs.catalog()
    with monkeypatch.context() as changed:
        changed.setattr(
            cloud, "get_bucket_location", lambda **kwargs: {"LocationConstraint": "changed"}
        )
        with pytest.raises(Conflict):
            saved.submit(identifier, request, "operator")
    assert runs.catalog() == before
    assert len(runs.list()["items"]) == 1
    restarted = saved.submit(identifier, request, "operator")
    assert restarted["phase"] == "queued" and restarted["customer_compute"] == account
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1


def test_customer_cluster_can_plan_without_granting_cluster_writes(
    settings, tmp_path, training, sources
):
    backend, _, _ = setup(settings)
    profile = backend.profile
    profile.customer_cloud = CustomerCloud(
        workspace="home", provider="kubernetes", namespace_uid=str(uuid4()), claim_uid=str(uuid4())
    )
    path = tmp_path / "customer.json"
    path.write_bytes(encode(profile.model_dump(mode="json")))
    app = create_app(replace(backend.settings, managed_profile=path))
    api = TestClient(app, headers={"Authorization": "Bearer " + settings.token})
    info = api.get("/v1/data/workspace").json()
    assert info["synthetic_only"] and not info["apply_enabled"] and not info["cluster_context"]
    assert app.state.managed_runs.settings.context == profile.compute.context
    route = "/v1/training-drafts"
    request = TrainingDraftCreate(spec=choice(sources))
    saved = api.post(route, json=request.model_dump(mode="json")).json()
    endpoint = f"{route}/{saved['id']}/plan"
    body = planning(saved, training).model_dump(mode="json")
    response = api.post(endpoint, json=body)
    assert response.status_code == 201, response.text
    plan = response.json()
    assert plan["target_context"] == profile.compute.context
    assert api.post(endpoint, json=body).json()["id"] == plan["id"]
    assert api.post(f"/v1/plans/{plan['id']}/apply").status_code == 409


def test_home_customer_policy_is_private_to_home(access, aws_managed, monkeypatch, tmp_path):
    settings = access[0]
    headers = login(access)
    runs, _, cloud, _ = aws_managed
    runs.profile.compute.aws.synthetic_only = True
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    with TestClient(
        create_app(replace(settings, managed_profile=path, apply_enabled=True)), headers=headers
    ) as api:
        other = api.post("/v1/workspaces", json={"name": "Other"}).json()["id"]
        assert api.get("/v1/data/workspace").json()["synthetic_only"]
        assert not api.get(f"/w/{other}/v1/data/workspace").json()["synthetic_only"]


def test_mcp_keeps_the_payer_for_rechecks_and_warm_cluster_sessions():
    identifier = uuid4()
    owner = dict(owner="customer", workspace="home", provider="aws", reference_suffix="1234")
    quote = dict(
        run_id=str(identifier),
        target="base",
        serving_seconds=900,
        serving_requests=0,
        max_serving_usd="0.75",
        customer_compute=owner,
        **{
            key + "_sha256": "b" * 64 for key in ("base", "checkpoint", "artifact", "test", "quote")
        },
    )

    class Operator:
        workspace = "home"
        max_hold = Decimal("1")

        async def request(self, path):
            return quote

    op = Operator()
    args = Recheck(run_id=identifier, target="base")
    assert asyncio.run(_recheck_plan(op, args))["customer_compute"] == owner
    op.max_hold = None
    disabled = asyncio.run(_recheck_plan(op, args))
    assert disabled["inspect_only"] and "quote_sha256" not in disabled
    assert disabled["customer_compute"] == owner and "studio_path" not in disabled
    assert disabled["next_action"] == "review_host_limit"
    op.max_hold = Decimal("1")
    op.workspace = "ws-" + "1" * 16
    with pytest.raises(Problem, match="destination"):
        asyncio.run(_recheck_plan(op, args))
    op.workspace = "home"
    owner.update(provider="gcp", reference_suffix="d-a1")
    quote["execution"] = "kubernetes"
    with pytest.raises(Problem, match="destination"):
        asyncio.run(_recheck_plan(op, args))
    # A warm session has no evaluation-only target.
    quote.pop("target")
    quote.pop("quote_sha256")
    quote.update(action="reuse", serving={"available": True})
    with pytest.raises(Problem, match="missing its compute profile"):
        asyncio.run(serving_plan(op, Serving(run_id=identifier)))
    quote["profile_sha256"] = "c" * 64
    warm = asyncio.run(serving_plan(op, Serving(run_id=identifier)))
    assert warm["customer_compute"] == owner and warm["action"] == "reuse"
    assert "approval_digest" not in warm
    quote["execution"] = "aws-sagemaker"
    with pytest.raises(Problem, match="destination"):
        asyncio.run(serving_plan(op, Serving(run_id=identifier)))


def storage_probe(monkeypatch, profile):
    ids = {
        "namespace": profile.customer_cloud.namespace_uid,
        "pvc": profile.customer_cloud.claim_uid,
    }

    def get(driver, verb, kind, *args):
        assert driver.settings.context == profile.compute.context
        assert verb == "get"
        if kind == "namespace":
            return json.dumps(
                {
                    "metadata": {
                        "uid": ids[kind],
                        "labels": {"faraday.compute/tenant": profile.tenant},
                    }
                }
            )
        assert kind == "pvc"
        return json.dumps(
            {
                "metadata": {"uid": ids[kind]},
                "status": {"phase": "Bound"},
                "spec": {"accessModes": ["ReadWriteMany"]},
            }
        )

    monkeypatch.setattr(Kubernetes, "run", get)
    return ids


def test_cluster_setup_only_checks_the_bound_storage_on_an_eligible_host(
    settings, tmp_path, monkeypatch
):
    backend, driver, _ = setup(settings)
    profile = backend.profile
    profile.compute.kubernetes_customer_uploads = True
    profile.customer_cloud = CustomerCloud(
        workspace="home", provider="kubernetes", namespace_uid=str(uuid4()), claim_uid=str(uuid4())
    )
    path = tmp_path / "customer.json"
    path.write_bytes(encode(profile.model_dump(mode="json")))
    ids = storage_probe(monkeypatch, profile)
    cfg = replace(backend.settings, managed_profile=path, apply_enabled=False)
    with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + cfg.token}) as api:
        root = "/v1/managed-runs"
        runs = api.app.state.managed_runs
        catalog = api.get(root + "/catalog").json()
        headers = {"X-Faraday-Profile-SHA256": runs.profile_sha256()}
        assert not catalog["available"] and not runs.controller.accepting()
        refresh = api.get(root + "/catalog?include_workspace_policy=true").json()
        assert refresh.pop("workspace_policy") == {
            "tenant": cfg.tenant,
            "workspace_role": "admin",
            "synthetic_only": True,
            "eval_suites": False,
        }
        assert refresh == catalog
        route = root + "/verify-connection"
        assert api.post(route, headers=headers, json={"gpu_quotas": True}).status_code == 409
        if cloud_only():
            assert "customer_setup_only" not in catalog
            assert api.post(route, headers=headers).status_code == 409
        else:
            assert catalog["customer_setup_only"] and catalog["synthetic_only"]
            assert not catalog["customer_uploads"]
            assert api.post(route, headers=headers).json()["customer_setup_only"] is True
            ids["pvc"] = str(uuid4())
            assert api.post(route, headers=headers).status_code == 409
    assert not driver.creates


def test_guided_upload_checks_the_bound_profile_before_accepting_rows(
    settings, tmp_path, monkeypatch
):
    from test_dataset_checks import endpoint
    from test_managed_runs import create_budget
    from test_reviewed_uploads import URL, upload

    backend, driver, _ = setup(settings)
    profile = backend.profile
    profile.compute.kubernetes_customer_uploads = True
    profile.customer_cloud = CustomerCloud(
        workspace="home", provider="kubernetes", namespace_uid=str(uuid4()), claim_uid=str(uuid4())
    )
    path = tmp_path / "customer.json"
    path.write_bytes(encode(profile.model_dump(mode="json")))
    create_budget(settings).close()
    app = create_app(replace(backend.settings, managed_profile=path))
    # No controller startup. Admission and the evaluation use the workspace API.
    api = TestClient(app, headers={"Authorization": "Bearer " + settings.token})
    runs = app.state.managed_runs
    runs.controller.accepting = lambda: True
    header = "X-Faraday-Profile-SHA256"
    pin = runs.profile_sha256()
    ids = storage_probe(monkeypatch, profile)
    policy = api.get("/v1/managed-runs/catalog?include_workspace_policy=true").json()
    assert policy["workspace_policy"]["synthetic_only"] is False
    assert not driver.creates
    for values in [["a" * 64], ["bad"], [pin, pin]]:
        rejected = api.post(URL, json=upload(), headers=[(header, value) for value in values])
        assert rejected.status_code == 409
        assert "Compute settings changed" in rejected.json()["detail"]
    ids["pvc"] = str(uuid4())
    for route, body in [
        (URL, upload()),
        ("/v1/data/eval-suites", dict(upload(), approve_retained_copy=True)),
    ]:
        params = app.openapi()["paths"][route]["post"]["parameters"]
        assert any(item["in"] == "header" and item["name"] == header for item in params)
        assert api.post(route, json=body).status_code == 409
        stale = api.post(route, json=body, headers={header: pin})
        assert stale.status_code == 409
        assert "cluster verification failed" in stale.json()["detail"]
    assert not api.get("/v1/data/workspace").json()["artifacts"]
    ids["pvc"] = profile.customer_cloud.claim_uid
    saved = api.post(URL, json=upload(), headers={header: pin})
    assert saved.status_code == 201, saved.text
    dataset = saved.json()["dataset"]
    report = api.post(endpoint(dataset["id"]), json={})
    assert report.status_code == 200, report.text
    assert report.json()["model_requests"] == 0
    quote = api.post(
        "/v1/managed-runs/prepare?include_blocked=true",
        json=dict(
            id=str(uuid4()),
            name=dataset["name"],
            dataset=dataset["id"],
            model="tiny",
            method="auto",
        ),
        headers={header: pin},
    )
    if cloud_only():
        assert quote.status_code == 409
    else:
        assert quote.status_code == 200, quote.text
        body = quote.json()
        assert not body["reserved"] and body["profile_sha256"] == pin
        # This cluster fixture has storage but no model. Keep the data preview
        # available without presenting the draft as ready for approval.
        assert body["launch_blocked"] == {"reason": "model_files"}
        assert body["next_action"] == "restore_model_files"
        assert body["customer_compute"] == profile.customer_cloud.summary()
        assert body["request"]["recipe"]["method"] == "sft"
        assert body["request"]["serving_requests"] > 0
    assert not api.get("/v1/managed-runs").json()["items"]
    ids["namespace"] = str(uuid4())
    identifier = uuid4().hex
    with pytest.raises(Conflict, match="cluster verification failed"):
        runs.files.stage({"id": identifier})
    assert not runs.files.folder(identifier).exists()
    assert not driver.creates


def test_customer_cluster_uses_approved_upload_policy_for_trial_offers(
    settings, tmp_path, monkeypatch
):
    from test_cpu_trial import save

    from faraday_compute import cpu_trial

    backend, _, _ = setup(settings)
    profile = backend.profile
    profile.compute.kubernetes_customer_uploads = True
    profile.customer_cloud = CustomerCloud(
        workspace="home", provider="kubernetes", namespace_uid=str(uuid4()), claim_uid=str(uuid4())
    )
    path = tmp_path / "customer.json"
    path.write_bytes(encode(profile.model_dump(mode="json")))
    app = create_app(replace(backend.settings, managed_profile=path))
    api = TestClient(app, headers={"Authorization": "Bearer " + settings.token})
    storage_probe(monkeypatch, profile)
    api.headers["X-Faraday-Profile-SHA256"] = app.state.managed_runs.profile_sha256()
    original = cpu_trial.permitted
    checks = []

    def observe(dataset, selected, active, restricted):
        checks.append((active.compute.customer_uploads_enabled(selected), restricted))
        return original(dataset, selected, active, restricted)

    monkeypatch.setattr(cpu_trial, "permitted", observe)
    report = save(api, project=profile.project, evidence_kind="customer")
    assert checks and all(c == (True, False) for c in checks)
    assert ("cpu_trial" in report) is (not cloud_only())


def test_customer_review_rejects_changed_aws_rates_before_launch(
    aws_managed, monkeypatch, tmp_path
):
    runs, _, cloud, request = aws_managed
    rates = {
        "region": "us-east-1",
        "reviewed_on": "2026-12-12",
        "training": {"ml.g5.xlarge": "1.1", "ml.g6.xlarge": "1.4"},
        "serving": {"ml.g5.xlarge": "1.2", "ml.g6.xlarge": "1.3"},
    }
    path = tmp_path / "rates.json"
    path.write_text(json.dumps(rates))
    monkeypatch.setenv("FARADAY_SAGEMAKER_RATES", str(path))
    profile, connected = connect(runs, cloud, monkeypatch, tmp_path)
    assert connected.exit_code == 0
    cfg = replace(runs.settings, managed_profile=profile)
    root = "/v1/managed-runs"

    def operator_client():
        app = create_app(cfg)
        monkeypatch.setattr(app.state.managed_runs.controller, "accepting", lambda: True)
        return TestClient(app, headers={"Authorization": "Bearer " + cfg.token})

    api = operator_client()

    async def quote_with_mcp(remote):
        async with stdio(remote, cfg, max_hold="99") as client:
            quote = await tool(
                client,
                "quote_training",
                name="example",
                dataset=request.source.id,
                model=request.model,
                method="sft",
                serving_requests=2,
                inspect_only=True,
            )
            assert quote["compute_rate"]["gpu_rates"] == rates
            prices = quote["training_pricing"]
            assert prices["training_seconds"] == quote["request"]["training_timeout_seconds"]
            assert prices["serving_seconds"] == quote["request"]["serving_seconds"]
            assert prices["training"][0]["instance_type"] == "ml.g5.xlarge"
            assert Decimal(prices["highest_compute_usd"]) < Decimal(quote["compute_hold_usd"])
            assert not quote["reserved"] and quote["workflow"]["version_sha256"]

    with operator(cfg, active_app=api.app) as remote:
        asyncio.run(quote_with_mcp(remote))

    original = api.post(root + "/prepare", json=request.model_dump(mode="json")).json()
    assert original["gpu_rates"] == rates
    headers = {
        "X-Faraday-Profile-SHA256": original["profile_sha256"],
        "X-Faraday-Workflow-SHA256": original["workflow"]["version_sha256"],
    }
    rates["training"]["ml.g5.xlarge"] = "1.5"
    path.write_text(json.dumps(rates))
    api = operator_client()
    before = api.get(root + "/catalog").json()["compute_allowance"]
    stale = api.post(root, headers=headers, json=original["request"])
    assert stale.status_code == 409
    assert api.get(root).json()["items"] == []
    assert api.get(root + "/catalog").json()["compute_allowance"] == before
    assert not any(op.startswith("create_") for op, _ in cloud.calls)
    assert api.post(root + "/prepare", headers=headers, json=original["request"]).status_code == 409
    assert (
        api.post(
            root,
            headers={"X-Faraday-Profile-SHA256": original["profile_sha256"]},
            json=original["request"],
        ).status_code
        == 409
    )
    refreshed = api.post(root + "/prepare", json=original["request"]).json()
    assert refreshed["profile_sha256"] == original["profile_sha256"]
    assert refreshed["workflow"]["limits_usd"] == original["workflow"]["limits_usd"]
    assert refreshed["workflow"]["version_sha256"] != headers["X-Faraday-Workflow-SHA256"]
    assert refreshed["gpu_rates"] == rates
    assert api.get(root + "/catalog").json()["compute_allowance"] == before
    headers["X-Faraday-Workflow-SHA256"] = refreshed["workflow"]["version_sha256"]
    accepted = api.post(root, headers=headers, json=original["request"])
    assert accepted.status_code == 202
    assert accepted.json()["gpu_rates"] == rates
    held = api.get(root + "/catalog").json()["compute_allowance"]["held_usd"]
    assert held == "4.000000"

    # Exact retries look up the original receipt even on an unpriced operator.
    monkeypatch.delenv("FARADAY_SAGEMAKER_RATES")
    api = operator_client()
    retried = api.post(root, headers=headers, json=original["request"])
    assert retried.status_code == 202 and retried.json() == accepted.json()
    another = {**original["request"], "id": str(uuid4())}
    assert api.post(root, headers=headers, json=another).status_code == 409
    assert len(api.get(root).json()["items"]) == 1
    assert api.get(root + "/catalog").json()["compute_allowance"]["held_usd"] == held
    assert not any(op.startswith("create_") for op, _ in cloud.calls)
