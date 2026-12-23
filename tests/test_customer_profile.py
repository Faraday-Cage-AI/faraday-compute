"""Operator-only setup from Studio commands through the existing connection boundary."""

import json
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_managed_sagemaker import ACCOUNT, REGISTRY, Cloud, Session
from typer.testing import CliRunner

from faraday_compute.customer_connect import reviewed_profile
from faraday_compute.managed_cli import managed
from faraday_compute.managed_models import ManagedProfile
from faraday_compute.model_snapshot import inspect_model

TRAIN = REGISTRY + "a" * 64
SERVE = REGISTRY + "b" * 64
AZURE = "12345678-1111-2222-3333-123456789000"
GCP = "project-123"
AWS = [
    TRAIN,
    SERVE,
    "workload",
    f"arn:aws:iam::{ACCOUNT}:role/execution",
    "cleanup",
    "managed-private-test",
    "",
    "ml.g6.xlarge, ml.g5.xlarge",
]
CLUSTER = ["training-context", "workers", "model-volume", "studio", "faraday", "", "", TRAIN, "y"]


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("botocore.session.Session", lambda: pytest.fail("Unexpected AWS call"))
    monkeypatch.setattr(
        "faraday_compute.customer_connect.Kubernetes",
        lambda *_: pytest.fail("Unexpected cluster call"),
    )
    monkeypatch.setenv("FARADAY_DATABASE_URL_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("FARADAY_API_TOKEN_FILE", str(tmp_path / "absent"))
    model = tmp_path / "model"
    model.mkdir()
    for part in ("tokenizer.json", "config.json", "tokenizer_config.json", "model.safetensors"):
        (model / part).write_text("synthetic setup fixture")
    return tmp_path / "profile.json"


def options(provider="aws", account=None):
    return [
        "--provider",
        provider,
        "--workspace",
        "home",
        "--tenant",
        "demo",
        "--project",
        "orders",
    ] + (["--account", account] if account else [])


def answers(placement, *, source="model", cap="10", save="y"):
    return "\n".join(
        [
            "first",
            "",
            *placement,
            "/artifacts",
            "tiny",
            source,
            "approved",
            "1.515",
            "0.10",
            "rate-card",
            cap,
            "reviewed",
            save,
            "",
        ]
    )


def create(placement=AWS, *, args=None, **choices):
    return CliRunner().invoke(
        managed, ["init-profile", *(args or options())], input=answers(placement, **choices)
    )


def check(args):
    return CliRunner().invoke(managed, ["connect", "./profile.json", *args, "--check-local"])


@pytest.fixture
def cloud():
    return Cloud()


def test_guided_sagemaker_through_binding(cloud, local, monkeypatch):
    result = create()
    assert result.exit_code == 0, (result.output, result.exception)
    data = json.loads(result.stdout)
    assert not data["provider_checked"]
    assert ACCOUNT not in result.stdout and "model.safetensors" not in result.stdout
    assert Decimal(data["default_compute_hold_usd"]) == Decimal("2.372500")
    assert Decimal(data["minimum_compute_hold_usd"]) == Decimal("1.665500")
    assert (local.stat().st_mode & 0o077) == 0
    assert not local.with_name("customer.json").exists()
    # Passing a draft straight to the operator must never activate it.
    with pytest.raises(ValidationError):
        ManagedProfile.model_validate_json(local.read_bytes())
    draft = reviewed_profile(local)
    assert draft.models[0].sha256 == inspect_model(local.parent / "model")["sha256"]
    assert draft.inference_budget == "orders-requests"
    assert draft.compute.aws.synthetic_only and draft.compute.aws.account_id == ACCOUNT
    assert draft.compute.aws.instance_types == ["ml.g6.xlarge", "ml.g5.xlarge"]
    assert draft.customer_cloud is None
    assert check(options()).exit_code == 0
    assert check(options(account="123456789013")).exit_code != 0
    prices = CliRunner().invoke(managed, ["rates", "./profile.json", "--template", "rates.json"])
    assert prices.exit_code == 0
    monkeypatch.delenv("FARADAY_DATABASE_URL_FILE")
    monkeypatch.delenv("FARADAY_API_TOKEN_FILE")
    monkeypatch.setenv("FARADAY_TENANT", "demo")
    monkeypatch.delenv("FARADAY_SAGEMAKER_RATES", raising=False)
    monkeypatch.setattr("botocore.session.Session", lambda: Session(cloud))
    connected = CliRunner().invoke(
        managed, ["connect", "./profile.json", *options(), "--out", "./customer.json"]
    )
    assert connected.exit_code == 0, connected.output
    profile = reviewed_profile(local.with_name("customer.json"))
    assert profile.customer_cloud.account == ACCOUNT and profile.customer_cloud.workspace == "home"
    assert "setup_destination" not in profile.model_dump()
    assert {call for call, _ in cloud.calls} == {
        "get_caller_identity",
        "get_bucket_location",
        "get_public_access_block",
        "get_bucket_encryption",
    }


@pytest.mark.parametrize(
    ("provider", "account"), [("azure", AZURE), ("gcp", GCP), ("kubernetes", None)]
)
def test_cluster_setup_preserves_payer_without_contacting_provider(local, provider, account):
    args = options(provider, account)
    result = create(CLUSTER, args=args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["default_compute_hold_usd"] == "0.857500"
    profile = reviewed_profile(local)
    assert profile.compute.network_policy_verified
    assert not profile.compute.kubernetes_customer_uploads
    assert check(args).exit_code == 0
    other = options("kubernetes") if account else options("gcp", GCP)
    assert check(other).exit_code != 0
    if account:
        assert check(options(provider, account[:-1] + "1")).exit_code != 0
    doc = json.loads(local.read_bytes())
    doc["max_reserved_usd"] = "1000"
    local.write_text(json.dumps(doc))
    assert check(args).exit_code != 0


def test_decline_isolation_stop_and_output_conflicts_leave_no_partial_files(local):
    assert create(CLUSTER[:-1] + ["n"], args=options("kubernetes")).exit_code != 0
    assert create(save="n").exit_code != 0
    assert create(source="nonexistent").exit_code != 0
    assert not local.exists()
    local.write_text("existing")
    assert create().exit_code != 0
    assert local.read_text() == "existing"
    local.unlink()
    local.symlink_to(local.parent / "unexpected")
    assert create().exit_code != 0
    assert not local.exists()


def test_unresolvable_path_and_sensitive_values(local):
    invalid = "~faraday-unknown-user/file"
    result = create(args=[*options(), "--out", invalid])
    assert result.exit_code != 0 and "Choose a new profile path" in result.output
    marker = "sk-" + "x" * 16
    assert create(CLUSTER, args=options("gcp", marker)).exit_code != 0
    assert not local.exists()
    result = create(source=f"{invalid}\nmodel\n{marker}")
    assert result.exit_code == 0
    assert "Use a complete snapshot" in result.stderr and "credentials" in result.stderr
    assert marker not in result.output and marker not in local.read_text()
    assert reviewed_profile(local).models[0].license_ref == "approved"


def test_field_retries_and_unaffordable_limit(local):
    foreign = SERVE.replace(ACCOUNT, "123456789013")
    result = create(
        [
            TRAIN,
            foreign,
            SERVE,
            "workload",
            "WORKLOAD",
            "execution",
            "cleanup",
            "private-assets",
            "",
            "ml.g5.xlarge,ml.g5.xlarge",
            "ml.g5.xlarge",
        ],
        cap="0.50",
    )
    assert result.exit_code == 0, result.output
    assert "same account" in result.stderr and "distinct role" in result.stderr
    assert "No guided text run fits" in result.stderr
    assert reviewed_profile(local).max_reserved_usd == Decimal("0.50")
    assert check(options()).exit_code == 0


def test_mismatch_or_unknown_scope_fails_before_any_file_or_prompt(local):
    for args in [
        [*options("aws"), "--reviewed-sft", "--reviewed-dpo"],
        [*options("kubernetes"), "--reviewed-dpo"],
        [*options("azure", AZURE), "--reviewed-dpo"],
        [*options("gcp", GCP), "--reviewed-dpo"],
        options("gcp"),
        options("kubernetes", AZURE),
        options("azure", GCP),
        [*options(), "--workspace", "ws-" + "a" * 16],
    ]:
        result = create(args=args)
        assert result.exit_code != 0 and "Offline setup" not in result.output
        assert not local.exists()


@pytest.mark.parametrize(
    ("provider", "account"),
    [("aws", None), ("azure", AZURE), ("gcp", GCP), ("kubernetes", None)],
)
def test_company_examples_need_explicit_project_scope(local, provider, account):
    base = options(provider, account)
    args = [*base, "--reviewed-sft"]
    init = ["init-profile", *args]
    declined = CliRunner().invoke(managed, init, input="n\n")
    assert declined.exit_code != 0 and not local.exists()
    result = CliRunner().invoke(
        managed, init, input="y\n" + answers(AWS if provider == "aws" else CLUSTER)
    )
    assert result.exit_code == 0, (result.output, result.exception)
    assert json.loads(result.stdout)["reviewed_sft_only"] is True
    assert check(base).exit_code != 0
    assert json.loads(check(args).stdout)["reviewed_sft_only"] is True
    profile = reviewed_profile(local)
    assert profile.reviewed_sft_only and profile.models[0].methods == ["sft"]
    if provider == "aws":
        assert profile.compute.aws.customer_sft_only and not profile.compute.aws.synthetic_only
    else:
        assert profile.compute.kubernetes_customer_uploads
    doc = profile.model_dump(mode="json")
    doc["models"][0]["methods"].append("dpo")
    with pytest.raises(ValidationError):
        ManagedProfile.model_validate(doc)
    raw = json.loads(local.read_bytes())
    raw.pop("reviewed_sft_only")
    local.write_text(json.dumps(raw))
    assert check(base).exit_code != 0 and check(args).exit_code != 0


def test_synthetic_draft_cannot_gain_company_access_at_connect(local):
    assert create().exit_code == 0
    assert check([*options(), "--reviewed-sft"]).exit_code != 0


def test_reviewed_aws_pairs_need_explicit_approval_and_only_allow_sft_and_dpo(local):
    from faraday_compute.managed_runs import ManagedRuns

    base = options(account=ACCOUNT)
    approved = [*base, "--reviewed-dpo"]
    runner = CliRunner()
    command = ["init-profile", *approved]
    declined = runner.invoke(managed, command, input="n\n")
    assert declined.exit_code != 0 and not local.exists()
    assert "rejected replies" in declined.stderr
    made = runner.invoke(managed, command, input="y\n" + answers(AWS))
    assert made.exit_code == 0, made.output
    assert json.loads(made.stdout)["reviewed_dpo"] is True
    draft = reviewed_profile(local)
    assert draft.reviewed_dpo and not draft.reviewed_sft_only
    assert draft.compute.aws.customer_preferences and not draft.compute.aws.synthetic_only
    assert draft.models[0].methods == ["sft", "dpo"]
    with pytest.raises(ValueError, match="Connect the reviewed"):
        ManagedRuns(None, draft)
    for flags in ([], ["--reviewed-sft"], ["--reviewed-sft", "--reviewed-dpo"]):
        assert check([*base, *flags]).exit_code != 0
    assert json.loads(check(approved).stdout)["reviewed_dpo"] is True
    for methods in (["sft"], ["sft", "dpo", "reward"], ["sft", "dpo", "grpo"]):
        doc = draft.model_dump(mode="json")
        doc["models"][0]["methods"] = methods
        with pytest.raises(ValidationError, match="approved SageMaker"):
            ManagedProfile.model_validate(doc)
    doc = draft.model_dump(mode="json")
    doc["compute"]["aws"].pop("customer_preferences")
    with pytest.raises(ValidationError, match="approved SageMaker"):
        ManagedProfile.model_validate(doc)
    raw = local.read_bytes()
    doc = json.loads(raw)
    doc.pop("reviewed_dpo")
    local.write_text(json.dumps(doc))
    assert check(base).exit_code != 0


def test_authorize_aws_pairs_only_on_the_selected_profile(cloud, local, monkeypatch):
    base = options(account=ACCOUNT)
    runner = CliRunner()
    made = runner.invoke(
        managed, ["init-profile", *base, "--reviewed-dpo"], input="y\n" + answers(AWS)
    )
    assert made.exit_code == 0 and not cloud.calls
    monkeypatch.delenv("FARADAY_DATABASE_URL_FILE")
    monkeypatch.delenv("FARADAY_API_TOKEN_FILE")
    monkeypatch.setenv("FARADAY_TENANT", "demo")
    monkeypatch.delenv("FARADAY_SAGEMAKER_RATES", raising=False)
    monkeypatch.setattr("botocore.session.Session", lambda: Session(cloud))
    args = ["connect", "./profile.json", *base, "--out", "./customer.json"]
    assert runner.invoke(managed, args).exit_code != 0 and not cloud.calls
    result = runner.invoke(managed, [*args, "--reviewed-dpo"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["reviewed_dpo"] is True
    profile = reviewed_profile(local.with_name("customer.json"))
    assert profile.customer_cloud.account == ACCOUNT and profile.reviewed_dpo
    assert profile.models[0].methods == ["sft", "dpo"]
    assert profile.project == "orders" and profile.max_reserved_usd == Decimal("10")
