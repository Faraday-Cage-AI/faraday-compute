import asyncio
import importlib.metadata
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from test_trace_environments import build_request
from test_trace_environments import inbox as inbox
from test_traces import withdraw

from faraday_compute.environment_demo import example
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.harbor_bridge import HARBOR_VERSION, reference_check, worker_environment


@pytest.mark.parametrize("trust", [None, "", "/run/studio/rds-ca.pem"])
def test_db_trust_survives_isolation_without_inheriting_credentials(
    settings, tmp_path, monkeypatch, trust
):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    if trust is not None:
        monkeypatch.setenv("SSL_CERT_FILE", trust)
    private = (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SESSION_TOKEN",
        "PGPASSWORD",
        "SSLKEYLOGFILE",
    )
    for key in private:
        monkeypatch.setenv(key, "parent-only")
    env = worker_environment(tmp_path, settings)
    assert env.get("SSL_CERT_FILE") == (trust or None)
    assert env["FARADAY_DATABASE_URL"] == settings.database_url
    assert env["FARADAY_DATABASE_SCHEMA"] == settings.database_schema
    assert not set(private).intersection(env)


@pytest.fixture
def source(settings):
    service = EnvironmentService(settings)
    spec, content = example(settings.tenant)
    yield service, service.create(spec, content)
    service.inference.close()


def runtime():
    try:
        version = importlib.metadata.version("harbor")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("Run pinned Harbor worker integration in its separate environment")
    assert version == HARBOR_VERSION


@pytest.mark.parametrize("split,limit", [("all", 3), ("dev", 0), ("train", 11), ("test", True)])
def test_harbor_limits_before_worker(source, split, limit):
    service, package = source
    with patch("subprocess.run", side_effect=AssertionError("Must not start worker")):
        with pytest.raises(ValueError):
            reference_check(service, package["id"], split=split, max_cases=limit)


def test_missing_runtime_is_explicit(source, monkeypatch):
    service, package = source
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda _: (_ for _ in ()).throw(importlib.metadata.PackageNotFoundError()),
    )
    with pytest.raises(ValueError, match="Python 3.12.*harbor==0.28.0"):
        reference_check(service, package["id"])


def test_real_harbor_lifecycle_and_partitions(source, monkeypatch):
    runtime()
    service, package = source
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-worker")
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "false")
    monkeypatch.setenv("LITELLM_MODEL_COST_MAP_URL", "https://prices.invalid/catalog")
    original = subprocess.run
    temporary = []

    def inspect_worker(args, **kwargs):
        temporary.append(Path(args[-1]))
        assert kwargs["env"]["HARBOR_TELEMETRY"] == "off"
        assert kwargs["env"]["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
        assert "LITELLM_MODEL_COST_MAP_URL" not in kwargs["env"]
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert "FARADAY_API_TOKEN" not in kwargs["env"]
        assert kwargs["timeout"] == 75 and not kwargs.get("shell")
        if len(temporary) != 1:
            return original(args, **kwargs)
        assert args[1:3] == ["-m", "faraday_compute.harbor_worker"]
        probe = Path(__file__).with_name("harbor_network_probe.py")
        return original([args[0], str(probe), args[-1]], **kwargs)

    monkeypatch.setattr(subprocess, "run", inspect_worker)
    for split in ("train", "dev", "test"):
        result = reference_check(service, package["id"], split=split, max_cases=2)
        assert result["passed"] and result["checked"] == 2
        assert result["model_requests"] == 0 and result["evidence_kind"] == "synthetic"
        assert result["dataset_sha256"] == package["files"][f"{split}.tasks.jsonl"]
        assert result["task_ids"] == [
            task["id"] for task in service.artifacts.tasks(package["id"], split)[:2]
        ]
        assert all(trial["passed"] and not trial["error"] for trial in result["trials"])
        assert "not model performance" in result["meaning"]
        assert "expected" not in json.dumps(result)
    assert all(not path.exists() for path in temporary)


def test_tampered_source_and_withdrawal_before_worker(source, monkeypatch):
    service, package = source
    with patch("subprocess.run", side_effect=AssertionError("Must not start worker")):
        with monkeypatch.context() as context:
            context.setattr(
                service.eligibility,
                "require",
                lambda _: (_ for _ in ()).throw(ValueError("Source withdrawn")),
            )
            with pytest.raises(ValueError, match="Source withdrawn"):
                reference_check(service, package["id"])
        folder = service.artifacts._folder("environments", package["id"])
        (folder / "dev.tasks.jsonl").write_text("changed")
        with pytest.raises(ValueError):
            reference_check(service, package["id"])


def test_worker_timeout_is_bounded_and_cleans_files(source, monkeypatch):
    runtime()
    service, package = source
    roots = []

    def timeout(args, **kwargs):
        roots.append(Path(args[-1]))
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ValueError, match="timed out"):
        reference_check(service, package["id"])
    assert roots and all(not root.exists() for root in roots)


def test_real_job_makes_no_network_or_unsafe_process_calls(source, tmp_path, monkeypatch):
    runtime()
    import socket

    from faraday_compute.harbor_worker import check

    service, package = source
    ids = [task["id"] for task in service.artifacts.tasks(package["id"], "dev")[:2]]
    root = tmp_path / "worker"
    root.mkdir()
    (root / "request.json").write_text(
        json.dumps(
            {
                "data_dir": str(service.settings.data_dir),
                "tenant": service.tenant,
                "environment_id": package["id"],
                "split": "dev",
                "dataset_sha256": package["files"]["dev.tasks.jsonl"],
                "task_ids": ids,
            }
        )
    )
    attempts = []
    original_popen = subprocess.Popen

    def forbidden(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Reference checks cannot make network requests")

    def metadata_process(args, **kwargs):
        # Harbor and scantree inspect local package/task version metadata.
        # Permit read-only Git commands, but no detached telemetry/model process.
        assert args[0] == "git" and (
            args[1] in {"rev-parse", "describe", "show", "rev-list"}
            or args[1:] == ["branch", "--contains"]
        )
        assert not kwargs.get("shell")
        return original_popen(args, **kwargs)

    monkeypatch.setenv("HARBOR_TELEMETRY", "off")
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", metadata_process)
    result = asyncio.run(check(root))
    assert result["passed"] and result["model_requests"] == 0 and not attempts


def test_harbor_environment_rejects_unrecorded_actions_and_shell(source, tmp_path):
    runtime()
    from harbor.models.task.config import EnvironmentConfig
    from harbor.models.trial.paths import TrialPaths

    from faraday_compute.harbor_recorded import RecordedEnvironment, source_task

    service, package = source
    task = service.artifacts.tasks(package["id"], "dev")[0]
    binding = {
        "data_dir": str(service.settings.data_dir),
        "tenant": service.tenant,
        "environment_id": package["id"],
        "split": "dev",
        "dataset_sha256": package["files"]["dev.tasks.jsonl"],
        "task_id": task["id"],
    }
    wrong_split = {
        **binding,
        "split": "train",
        "dataset_sha256": package["files"]["train.tasks.jsonl"],
    }
    with pytest.raises(ValueError, match="selected source partition"):
        source_task(wrong_split)
    folder = tmp_path / "environment"
    folder.mkdir()
    (folder / "source.json").write_text(json.dumps(binding))
    env = RecordedEnvironment(
        environment_dir=folder,
        environment_name="synthetic",
        session_id="synthetic",
        trial_paths=TrialPaths(tmp_path / "trial"),
        task_env_config=EnvironmentConfig(network_mode="no-network"),
        enable_environment_dir_upload=False,
    )
    asyncio.run(env.start())
    observation = env.act({"tool": "not-recorded", "arguments": {}})
    assert observation == {"observation": "Action rejected.", "terminated": True}
    assert env._session.status == "out_of_coverage" and env._session.reward == 0
    assert task["expected"] not in json.dumps(observation)
    with pytest.raises(ValueError, match="shell"):
        asyncio.run(env.exec("echo should-not-run"))
    with pytest.raises(ValueError, match="file transfers"):
        asyncio.run(env.upload_dir(folder, "/tmp"))
    asyncio.run(env.stop())
    with pytest.raises(ValueError, match="not running"):
        env.act({"final": "anything"})


def test_withdrawal_during_real_job_invalidates_result(inbox, settings, monkeypatch):
    runtime()
    traces, builder, records, spec = inbox
    package = builder.build(build_request(spec, builder.preview(spec)))
    service = EnvironmentService(settings)
    original = subprocess.run

    def withdraw_after_check(args, **kwargs):
        result = original(args, **kwargs)
        record = traces.get(records[0]["id"])
        traces.revoke(record["id"], withdraw(record))
        return result

    monkeypatch.setattr(subprocess, "run", withdraw_after_check)
    try:
        with pytest.raises(ValueError, match="withdrawn"):
            reference_check(service, package["id"], max_cases=1)
    finally:
        service.inference.close()
