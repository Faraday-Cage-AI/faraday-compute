"""A connected CLI, Budgets and MCP must resolve the same workspace.

Per Datta in Roma FC-19, FC-60 and FC-63 on Dec 22, 2026, check placement
and project limits before committing a change on a customer operator.
"""

import json
from dataclasses import replace

import pytest
from test_checkpoint_comparison import second
from test_customer_compute import connect
from test_inference_budget import allowance, endpoint
from test_managed_sagemaker import ACCOUNT
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from test_request_holds import reserve
from test_workspace_budget import change, policy
from test_workspace_storage import put
from typer.testing import CliRunner

from faraday_compute import workspace_budget, workspace_storage
from faraday_compute.cli import app
from faraday_compute.db import workspace_schema
from faraday_compute.managed_models import ManagedProfile
from faraday_compute.store import Store
from faraday_compute.workspaces import WorkspaceDirectory


def call(*args, reject=False):
    result = CliRunner().invoke(app, ["managed", *args])
    if reject:
        assert result.exit_code != 0
        return result.output
    assert result.exit_code == 0, (result.output, result.exception)
    return json.loads(result.output)


class TestConnectedOperator:
    @pytest.fixture
    def settings(self, settings):
        self.root = settings
        space = WorkspaceDirectory(settings).create(None, "Customer cloud")["id"]
        return replace(
            settings,
            tenant=space,
            data_dir=settings.data_dir / "workspaces" / space,
            database_schema=workspace_schema(space),
        )

    @pytest.fixture
    def bound(self, aws_managed, monkeypatch, tmp_path):
        runs, _, cloud, _ = aws_managed
        self.space = runs.settings.tenant
        profile, result = connect(runs, cloud, monkeypatch, tmp_path, space=self.space)
        assert result.exit_code == 0
        runs.profile.customer_cloud = ManagedProfile.model_validate_json(
            profile.read_bytes()
        ).customer_cloud
        self.path = profile
        self.home = Store(self.root)
        change(self.home, "90")
        change(runs.store, "21")
        monkeypatch.setenv("FARADAY_TENANT", self.root.tenant)
        monkeypatch.setenv("FARADAY_DATABASE_SCHEMA", self.root.database_schema)
        monkeypatch.setenv("FARADAY_DATA_DIR", str(self.root.data_dir))
        monkeypatch.setenv("FARADAY_MANAGED_PROFILE", str(profile))
        cloud.calls.clear()
        return runs, cloud

    def test_budget_change_does_not_overwrite_home_at_same_revision(self, bound, tmp_path):
        runs, cloud = bound
        before = workspace_budget.read(self.home, history=True)
        path = tmp_path / "limit.json"
        path.write_text(json.dumps(policy("16", expected_revision=1)))
        saved = call("workspace-budget", "--set-from", str(path))
        assert workspace_budget.read(self.home, history=True) == before
        assert saved["revision"] == 2 and saved["limit_usd"] == "16.000000"
        assert workspace_budget.read(runs.store)["limit_usd"] == "16.000000"
        assert "changed" in call("workspace-budget", "--set-from", str(path), reject=True)
        assert not cloud.calls

    def test_budget_reads_show_only_the_connected_account(self, bound):
        runs, cloud = bound
        view = call("workspace-budget")
        assert view["limit_usd"] == "21.000000"
        assert view["compute_profile"]["customer_compute"] == runs.profile.customer_cloud.summary()
        assert ACCOUNT not in str(view)
        assert not cloud.calls

    def test_target_preview_preserves_connected_workspace_and_profile(self, bound):
        runs, cloud = bound
        draft = call("workspace-budget", "--desired-balance-usd", "100", "--workspace", self.space)
        assert draft["workspace"] == self.space
        assert draft["policy"]["expected_profile_sha256"] == runs.profile_sha256()
        small = call("workspace-budget", "--desired-balance-usd", "0.01", "--workspace", self.space)
        assert small["balance_target"]["compute_check"]["status"] == "covers_target"
        assert draft["balance_target"]["tighter_limits"][-1]["scope"] == "compute_profile"
        assert ACCOUNT not in str(draft)
        assert workspace_budget.read(runs.store)["revision"] == 1
        assert workspace_budget.read(self.home)["revision"] == 1
        assert not cloud.calls

    def test_storage_and_request_holds_belong_to_the_same_customer(self, bound):
        runs, cloud = bound
        put(self.root.data_dir / self.root.tenant / "sources/snapshots/home/source.csv", 33)
        runs.inference.budgets.create(allowance())
        runs.inference.register(endpoint())
        rid = reserve(runs.inference, "pending")
        page = call("request-holds", "--project", "pilot")
        assert [row["request_id"] for row in page["items"]] == [rid]
        volume = workspace_storage.measure(runs.settings, workspace_storage.Query())
        assert volume.bytes > 33
        assert call("workspace-storage")["bytes"] == volume.bytes
        assert not cloud.calls

    def test_compute_holds_model_and_run_history_share_one_scope(self, bound, request):
        runs, cloud = bound
        _, _, rid = request.getfixturevalue("stopped_model")
        assert call("compute-holds")["total"]["count"] == 2
        assert call("compute-holds")["total"]["held_usd"] == call("review-charges")["held_usd"]
        assert call("list") == runs.list()
        assert call("show", rid)["id"] == rid
        assert call("model", rid)["id"] == rid
        assert call("models")["items"][0]["id"] == rid
        assert not cloud.calls

    def test_copied_check_rejects_stale_workspace_and_replaced_profile(self, bound, tmp_path):
        runs, cloud = bound
        pin = runs.profile_sha256()
        path = tmp_path / "edit.json"
        path.write_text(json.dumps(policy("7", expected_revision=1)))
        read = ["workspace-budget", "--workspace", self.space, "--profile-sha256", pin]
        view = call(*read)
        assert view["workspace"] == self.space
        assert view["compute_profile"]["profile_sha256"] == pin
        with runs.store.connection() as db:
            assert not db.execute("SELECT * FROM managed_profiles").fetchone()
            runs.journal.profile(db, runs.profile)
        for option, wrong in (("--workspace", "home"), ("--profile-sha256", "a" * 64)):
            assert "changed" in call(
                "workspace-budget", option, wrong, "--set-from", str(path), reject=True
            )
        # Simulate replacing the file with a different profile of the same name.
        raw = json.loads(self.path.read_text())
        raw["max_reserved_usd"] = "9"
        self.path.write_text(json.dumps(raw))
        assert "Profile changed" in call(*read, reject=True)
        assert "profile changed" in call("workspace-budget", "--set-from", str(path), reject=True)
        assert workspace_budget.read(runs.store)["revision"] == 1
        assert workspace_budget.read(self.home)["revision"] == 1
        assert not cloud.calls

    def test_incomplete_connection_cannot_fall_back_to_home(self, bound):
        self.path.write_text("{")
        for command in (
            "workspace-storage",
            "workspace-budget",
            "compute-holds",
            "request-holds",
            "list",
            "models",
        ):
            assert "connected operator profile" in call(command, reject=True)

    def test_checkpoint_comparison_uses_connected_workspace(
        self, bound, request, aws_managed, monkeypatch
    ):
        _, cloud, a = request.getfixturevalue("stopped_model")
        b = second(aws_managed, monkeypatch, passing=False)
        cloud.calls.clear()
        compared = call("compare-models", a, b)
        assert compared["baseline"]["run_id"] == a
        assert compared["candidate"]["run_id"] == b
        assert not cloud.calls

    def test_stop_uses_connected_workspace(self, bound, aws_managed):
        runs, cloud = bound
        rid = runs.submit(aws_managed[3], "operator")["id"]
        cloud.calls.clear()
        call("stop", rid)
        assert runs.get(rid)["stop_requested"]
        with self.home.connection() as db:
            assert not db.execute("SELECT * FROM managed_runs").fetchone()
        assert not cloud.calls


def test_review_connected_profile_via_api_and_stdio(aws_managed, settings, monkeypatch, tmp_path):
    import asyncio

    from mcp import Client, StdioServerParameters
    from test_mcp_budgets import APPLY, PREVIEW, approval
    from test_workspace_mcp import managed_operator_settings, operator, tool

    runs, _, cloud, _ = aws_managed
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    runs.profile.customer_cloud = ManagedProfile.model_validate_json(
        path.read_bytes()
    ).customer_cloud
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    route = "/v1/workspace-budget"
    cloud.calls.clear()

    async def check(api, profile):
        import sys

        config = StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp.account"],
            env={
                "FARADAY_URL": str(api.base_url),
                "FARADAY_API_TOKEN": settings.token,
                "FARADAY_MCP_AUTH": "operator",
                "FARADAY_MCP_ALLOW_BUDGETS": "1",
                "FARADAY_MCP_READ_ONLY": "0",
            },
        )
        async with Client(config) as client:
            balances = await tool(client, "list_budgets", workspace_id="home")
            assert balances["workspace"]["compute_profile"] == profile
            review = await tool(client, PREVIEW, workspace_id="home", change={"limit_usd": "13"})
            assert review["current"]["compute_profile"] == profile
            assert ACCOUNT not in str(review)
            confirmed = await tool(client, APPLY, **approval(review))
            assert confirmed["workspace"]["compute_profile"] == profile

    with operator(settings) as api:
        profile = api.get(route).json()["compute_profile"]
        assert profile["profile_sha256"] == runs.profile_sha256()
        assert profile["customer_compute"] == runs.profile.customer_cloud.summary()
        assert ACCOUNT not in str(profile)
        rejected = api.post(route, json=policy("10", expected_profile_sha256="0" * 64))
        assert rejected.status_code == 409
        assert api.get(route).json()["revision"] == 0
        asyncio.run(check(api, profile))
        saved = api.get(route + "?history=true").json()
        assert saved["limit_usd"] == "13.000000"
        assert "expected_profile_sha256" not in str(saved["history"])
        assert not cloud.calls


def test_budget_mcp_rejects_another_workspace_and_invalid_placement():
    from types import SimpleNamespace

    from faraday_compute.mcp.budget_controls import compute_profile
    from faraday_compute.mcp.operator import Problem

    owner = {
        "owner": "customer",
        "provider": "aws",
        "reference_suffix": "1234",
        "workspace": "ws-0123456789abcdef",
    }
    profile = {"customer_compute": owner, "execution": "aws-sagemaker", "profile_sha256": "a" * 64}
    op = SimpleNamespace(workspace="home")
    with pytest.raises(Problem):
        compute_profile(op, {"compute_profile": profile})
    op.workspace = owner["workspace"]
    for mutation in ({"execution": "kubernetes"}, {"profile_sha256": "invalid"}):
        with pytest.raises((Problem, ValueError)):
            compute_profile(op, {"compute_profile": profile | mutation})
