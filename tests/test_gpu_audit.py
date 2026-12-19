import hashlib
import json
from unittest.mock import Mock

import pytest

from deploy.aws import gpu_audit as audit


def setup_checks(monkeypatch):
    for name, value in [
        ("aws_inventory", (17, 0)),
        ("modal_inventory", 0),
        ("shadeform_inventory", 0),
        ("model_inventory", None),
        ("pilot_balance", 123),
    ]:
        monkeypatch.setattr(audit, name, Mock(return_value=value))


def test_no_arbitrary_actions(monkeypatch):
    setup_checks(monkeypatch)
    for payload in [None, {"action": "launch"}, {"action": "inventory", "region": "override"}]:
        assert audit.handler(payload, None)["stage"] == "request"
    audit.aws_inventory.assert_not_called()
    assert audit.handler({"action": "inventory"}, None) == {
        "status": "idle",
        "regions": 17,
        "aws": 0,
        "modal": 0,
        "shadeform": 0,
        "remaining_cents": 123,
    }


@pytest.mark.parametrize("provider", ["aws", "modal", "shadeform"])
def test_busy_provider(monkeypatch, provider):
    setup_checks(monkeypatch)
    getattr(audit, f"{provider}_inventory").return_value = (17, 1) if provider == "aws" else 1
    assert audit.handler({"action": "inventory"}, None)["status"] == "busy"


@pytest.mark.parametrize("stage", ["aws", "modal", "shadeform", "model", "budget"])
def test_partial_inventory_never_clears_and_never_exposes_errors(monkeypatch, stage):
    setup_checks(monkeypatch)
    probe = "pilot_balance" if stage == "budget" else f"{stage}_inventory"
    getattr(audit, probe).side_effect = ValueError("private detail")
    assert audit.handler({"action": "inventory"}, None) == {"status": "unverified", "stage": stage}


def test_holds_count_and_bad_ledgers_fail(monkeypatch):
    monkeypatch.setenv("PILOT_LIMIT_CENTS", "10")
    ledger = {"limit": 10, "prior": 4, "holds": {"a": 5, "b": 3}}
    assert audit.remaining_cents(ledger) == -2
    for invalid in [{"limit": 11}, {"prior": True}, {"holds": {"a": -1}}, {"holds": []}]:
        with pytest.raises(ValueError):
            audit.remaining_cents(ledger | invalid)


def test_model_must_be_complete_and_unchanged(monkeypatch):
    item = {"Key": "model/a", "Size": 10, "ETag": "verified"}
    manifest = hashlib.sha256(json.dumps([["model/a", 10, "verified"]]).encode()).hexdigest()
    for key in ("MODEL_PREFIX", "BUDGET_BUCKET", "OWNER"):
        monkeypatch.setenv(key, "stub")
    monkeypatch.setenv("MODEL_MANIFEST", manifest)
    mock = Mock()
    monkeypatch.setattr(audit, "_session", mock)
    listing = mock.return_value.client.return_value.list_objects_v2
    listing.return_value = {"IsTruncated": False, "Contents": [item]}
    audit.model_inventory()
    for truncated, items in [(False, []), (False, [item | {"ETag": "changed"}]), (True, [item])]:
        listing.return_value = {"IsTruncated": truncated, "Contents": items}
        with pytest.raises(ValueError):
            audit.model_inventory()


def test_modal_rejects_other_workspaces_before_listing(monkeypatch):
    monkeypatch.setenv("WORKSPACE", "pilot")
    monkeypatch.setattr(audit.sys, "path", ["/opt/python", "/tmp/ignored"])
    monkeypatch.setenv("AWS_SESSION_TOKEN", "private")
    monkeypatch.setattr(audit, "_secret", lambda _: {"token_id": "i", "token_secret": "s"})
    call = Mock(return_value=Mock(stdout="Workspace: other (id)"))
    monkeypatch.setattr(audit.subprocess, "run", call)
    with pytest.raises(ValueError):
        audit.modal_inventory()
    assert call.call_count == 1
    assert "AWS_SESSION_TOKEN" not in call.call_args.kwargs["env"]
    assert call.call_args.kwargs["env"]["PYTHONPATH"] == "/opt/python"
