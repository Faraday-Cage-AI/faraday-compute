import json
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute import learning_cli
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.learning import LearningService
from faraday_compute.learning_demo import demo_inputs, simulated_completion
from faraday_compute.learning_models import CapabilitySpec, ComparisonSpec, Review, Target
from faraday_compute.portability import HTTPCompleter, compare, comparison_preview
from faraday_compute.providers import ProviderComparison, ProviderSelection


def selection(provider, **kwargs):
    return ProviderSelection(
        name="reference",
        provider=provider,
        model="explicit-model",
        model_revision="revision-1",
        **kwargs,
    )


def choices():
    return ProviderComparison(
        source_target="reference",
        targets=[
            selection("together"),
            selection(
                "custom", base_url="http://127.0.0.1:8000/v1", api_key_env="LOCAL_KEY"
            ).model_copy(update={"name": "candidate"}),
        ],
    )


@pytest.fixture
def prepared(settings, monkeypatch, tmp_path):
    service = LearningService(settings)
    correction, suite, spec = demo_inputs()
    record = service.record(correction)
    service.review(record["id"], Review(digest=record["digest"], reviewer="test-reviewer"))
    capability = service.build(
        CapabilitySpec(
            name="quoting",
            workflow=correction.workflow,
            correction_ids=[record["id"]],
        )
    )
    monkeypatch.setattr(learning_cli, "service", lambda: service)
    for target in spec.targets:
        monkeypatch.delenv(target.api_key_env, raising=False)
    suite_path, targets_path = tmp_path / "suite.json", tmp_path / "targets.json"
    suite_path.write_text(suite.model_dump_json())
    targets_path.write_text(spec.model_dump_json())
    command = ["learn", "compare", capability["id"], str(suite_path), str(targets_path)]
    return capability, suite, spec, command


def no_network(*args, **kwargs):
    raise AssertionError("Provider networking was attempted")


def test_configuration_cli_and_api_do_not_touch_providers(settings, monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "build_opener", no_network)
    request = choices().model_dump()
    path = tmp_path / "selection.json"
    path.write_text(json.dumps(request))
    result = CliRunner().invoke(app, ["providers", "configure", str(path)])
    assert result.exit_code == 0, result.output
    config = ComparisonSpec.model_validate_json(result.output)
    assert config.targets[0].base_url == "https://api.together.ai/v1"
    assert config.targets[0].api_key_env == "TOGETHER_API_KEY"
    assert config.targets[1].base_url == "http://127.0.0.1:8000/v1"
    with TestClient(create_app(settings)) as client:
        assert client.get("/v1/providers").status_code == 401
        assert client.post("/v1/providers/configuration", json=request).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        assert len(client.get("/v1/providers").json()["providers"]) == 9
        response = client.post("/v1/providers/configuration", json=request)
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == config.model_dump()
        request["targets"][0]["api_key"] = "never-accept-keys"
        assert client.post("/v1/providers/configuration", json=request).status_code == 422


@pytest.mark.parametrize(
    "url",
    [
        "https://api.together.ai.attacker.example/v1",
        "https://api.together.ai@attacker.example/v1",
        "http://api.together.ai/v1",
        "https://api.together.ai/v1?key=secret",
        "https://api.together.ai/v1#fragment",
    ],
)
def test_presets_reject_lookalikes_and_credentials(url):
    data = selection("together").target().model_dump()
    with pytest.raises(ValueError):
        Target.model_validate({**data, "base_url": url})


def test_provider_selection_requires_explicit_region_revision_and_unique_names():
    with pytest.raises(ValueError, match="region"):
        selection("bedrock").target()
    with pytest.raises(ValueError, match="region"):
        selection("bedrock", region="us-east-1.evil").target()
    with pytest.raises(ValueError, match="override"):
        selection("together", base_url="https://private.example/v1").target()
    with pytest.raises(ValueError, match="revision"):
        ProviderSelection(name="test", provider="together", model="model")
    with pytest.raises(ValueError, match="unique"):
        # Target uniqueness is checked when resolving the comparison.
        ProviderComparison(
            source_target="reference", targets=[selection("together")] * 2
        ).configuration()


@pytest.mark.parametrize(
    ("provider", "url", "limit_key"),
    [
        ("openai", "https://api.openai.com/v1", "max_completion_tokens"),
        ("anthropic", "https://api.anthropic.com/v1", "max_tokens"),
        (
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "max_completion_tokens",
        ),
        ("river", "https://api.river.ai/v1", "max_tokens"),
        ("together", "https://api.together.ai/v1", "max_tokens"),
        ("fireworks", "https://api.fireworks.ai/inference/v1", "max_tokens"),
        ("baseten", "https://inference.baseten.co/v1", "max_tokens"),
        (
            "bedrock",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
            "max_completion_tokens",
        ),
    ],
)
def test_provider_wire_contracts_and_bounded_metadata(monkeypatch, provider, url, limit_key):
    chosen = selection(provider, **({"region": "us-east-1"} if provider == "bedrock" else {}))
    target = chosen.target()
    spec = ComparisonSpec(
        source_target=target.name,
        targets=[
            target,
            target.model_copy(
                update={"name": "candidate", "model": "other-model", "temperature": None}
            ),
        ],
    )
    monkeypatch.setenv(target.api_key_env, "fixture-key")
    payload = {
        "id": "fallback-id",
        "model": "reported/model-revision",
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 25},
            "completion_tokens_details": {"reasoning_tokens": 5},
        },
    }
    requests = []

    class Response:
        headers = {"x-request-id": "request-123", "x-river-request-id": "river-123"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, limit):
            return json.dumps(payload).encode()

    class Opener:
        def open(self, request, timeout):
            assert request.full_url == url + "/chat/completions"
            assert request.get_header("Authorization") == "Bearer fixture-key"
            assert timeout == spec.timeout_seconds
            requests.append(json.loads(request.data))
            return Response()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: Opener())
    complete = HTTPCompleter(spec)
    result = complete(target, [{"role": "user", "content": "example"}])
    assert result.request_id == ("river-123" if provider == "river" else "request-123")
    assert result.response_model == "reported/model-revision"
    assert result.cached_prompt_tokens == 25 and result.reasoning_tokens == 5
    assert result.usage_reported and result.finish_reason == "stop"
    assert requests[0][limit_key] == spec.max_tokens
    if provider in {"openai", "anthropic", "gemini", "river"}:
        assert "temperature" not in requests[0]
    else:
        assert requests[0]["temperature"] == 0
    assert ("context_length_exceeded_behavior" in requests[0]) == (provider == "fireworks")
    if provider == "fireworks":
        assert requests[0]["context_length_exceeded_behavior"] == "error"
    complete(spec.targets[1], [])
    assert "temperature" not in requests[1]
    payload["usage"] = None
    payload["model"] = "arbitrary provider text with spaces"
    Response.headers = {"x-request-id": "oversized" * 100}
    result = complete(target, [])
    assert not result.usage_reported and result.cached_prompt_tokens is None
    assert result.request_id == "fallback-id" and result.response_model is None
    payload["usage"] = {"prompt_tokens": 3, "prompt_tokens_details": {"cached_tokens": 4}}
    with pytest.raises(ValueError, match="usage"):
        complete(target, [])


def test_preview_is_no_network_and_does_not_print_data_or_keys(prepared, monkeypatch):
    capability, suite, spec, command = prepared
    monkeypatch.setattr(urllib.request, "build_opener", no_network)
    result = CliRunner().invoke(app, [*command, "--dry-run"])
    assert result.exit_code == 0, result.output
    preview = json.loads(result.output)
    assert preview["provider_requests_made"] == 0
    assert preview["requests_planned"] == 2 * len(suite.cases) * len(spec.targets)
    assert preview["block_reasons"] == ["missing_credentials"]
    assert len(preview["missing_credential_variables"]) == 2
    assert suite.reference_context not in result.output
    assert suite.cases[0].input not in result.output
    for target in spec.targets:
        monkeypatch.setenv(target.api_key_env, "fixture-secret-do-not-print")
    ready = comparison_preview(capability, suite, spec)
    assert ready["ready"] and ready["plan_digest"] == preview["plan_digest"]
    assert "fixture-secret-do-not-print" not in json.dumps(ready)
    with pytest.raises(ValueError, match="ceiling"):
        compare(capability, suite, spec, max_requests=1)
    blocked = comparison_preview(capability, suite, spec, max_requests=1)
    assert blocked["block_reasons"] == ["request_limit_exceeded"]


@pytest.mark.parametrize("change", ["model", "revision", "endpoint", "suite", "tokens", "ceiling"])
def test_cli_rejects_changes_after_preview(prepared, monkeypatch, change):
    _, suite, spec, command = prepared
    monkeypatch.setattr(urllib.request, "build_opener", no_network)
    runner = CliRunner()
    digest = json.loads(runner.invoke(app, [*command, "--dry-run"]).output)["plan_digest"]
    data = spec.model_dump()
    if change in ("model", "revision", "endpoint"):
        key = {"model": "model", "revision": "model_revision", "endpoint": "base_url"}[change]
        data["targets"][0][key] = "http://127.0.0.1:9999/v1" if key == "base_url" else "changed"
    elif change == "tokens":
        data["max_tokens"] += 1
    elif change == "suite":
        suite_data = suite.model_dump()
        suite_data["cases"][0]["input"] += " changed"

        Path(command[3]).write_text(json.dumps(suite_data))

    Path(command[4]).write_text(json.dumps(data))
    result = runner.invoke(
        app,
        [
            *command,
            "--approved-plan",
            digest,
            *(["--max-requests", "1999"] if change == "ceiling" else []),
        ],
    )
    assert result.exit_code == 1
    assert "exact --approved-plan" in result.output


def test_cli_requires_preview_then_all_credentials_then_records_approval(prepared, monkeypatch):
    _, _, spec, command = prepared
    monkeypatch.setattr(urllib.request, "build_opener", no_network)
    runner = CliRunner()
    assert runner.invoke(app, command).exit_code == 1
    digest = json.loads(runner.invoke(app, [*command, "--dry-run"]).output)["plan_digest"]
    approved = [*command, "--approved-plan", digest]
    result = runner.invoke(app, approved)
    assert result.exit_code == 1 and "missing_credentials" in result.output
    for target in spec.targets:
        monkeypatch.setenv(target.api_key_env, "fixture-key")
    monkeypatch.setattr(
        learning_cli,
        "compare",
        lambda bundle, suite, config, **kwargs: compare(
            bundle, suite, config, simulated_completion, **kwargs
        ),
    )
    result = runner.invoke(app, approved)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["approved_plan_digest"] == digest
