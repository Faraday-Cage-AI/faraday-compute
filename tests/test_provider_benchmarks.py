import json
from decimal import Decimal

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from faraday_compute import provider_benchmarks as direct
from faraday_compute.cli import app

MODELS = list(direct.MODELS)
CASES = [{"input": "private sample", "expected": "ship"}]
KEYS = {"openai": SecretStr("my-openai-secret"), "anthropic": SecretStr("my-claude-secret")}


def setup(monkeypatch, status=200, request_id="req_abc01234"):
    calls = []

    class Fake:
        def __init__(self, host, *, timeout):
            self.host = host
            self.status = status

        def request(self, method, path, data, headers):
            self.payload = json.loads(data)
            calls.append((self.host, method, path, self.payload, headers))

        def getresponse(self):
            return self

        def getheader(self, name):
            assert name == ("x-request-id" if self.host == "api.openai.com" else "request-id")
            return request_id

        def read(self, limit):
            model = self.payload["model"]
            data = {"model": model, "usage": {"input_tokens": 10, "output_tokens": 4}}
            message = {"type": "output_text", "text": "ship"}
            if model.startswith("gpt-"):
                data.update(status="completed", output=[{"type": "message", "content": [message]}])
                data["usage"]["input_tokens_details"] = {"cached_tokens": 5}
            else:
                data.update(stop_reason="end_turn", content=[{"type": "text", "text": "**SHIP**"}])
                data["usage"]["cache_read_input_tokens"] = 3
            return json.dumps(data).encode()

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(direct, "HTTPSConnection", Fake)
    return calls


def execute(path, budget="1", keys=KEYS):
    price = Decimal(budget)
    plan = direct.preview(CASES, MODELS, price)
    return direct.run(CASES, MODELS, price, 192, plan["digest"], path, keys)


def test_four_native_routes_and_private_receipts(tmp_path, monkeypatch):
    path = tmp_path / "receipts"
    calls = setup(monkeypatch)
    assert execute(path)["state"] == "completed"
    assert len(calls) == 4
    for host, method, route, body, headers in calls:
        assert method == "POST"
        assert "ship" not in json.dumps(body)
        if body["model"].startswith("gpt-"):
            assert (host, route) == ("api.openai.com", "/v1/responses")
            assert (
                headers["Authorization"] == "Bearer my-openai-secret" and "x-api-key" not in headers
            )
            assert body["input"] == "private sample" and body["store"] is False
        else:
            assert (host, route) == ("api.anthropic.com", "/v1/messages")
            assert headers["x-api-key"] == "my-claude-secret" and "Authorization" not in headers
            assert body["messages"] == [{"role": "user", "content": "private sample"}]
    text = path.read_text()
    assert all(x not in text for x in ("private sample", "secret", "ship", "SHIP"))
    assert path.stat().st_mode & 0o077 == 0
    receipts = [json.loads(row) for row in text.splitlines()]
    results = [row for row in receipts if row["event"] == "result"]
    assert [row["correct"] for row in results] == [True, True, False, False]
    assert all(row["first_label_correct"] for row in results)
    assert all(row["request_id"] == "req_abc01234" for row in results)
    assert [row["cost_nanousd"] for row in results] == [2550, 50500, 3030, 60300]
    with pytest.raises(FileExistsError):
        execute(path)
    assert len(calls) == 4


def test_approval_and_hold_before_contact(tmp_path, monkeypatch):
    calls = setup(monkeypatch)
    path = tmp_path / "receipt"
    digest = direct.preview(CASES, MODELS, Decimal(1))["digest"]
    with pytest.raises(ValueError, match="Review"):
        direct.run(CASES, MODELS, Decimal(2), 192, digest, path, KEYS)
    with pytest.raises(ValueError, match="Missing"):
        execute(path, keys={"openai": KEYS["openai"]})
    assert not path.exists()
    assert execute(path, "0.0001")["state"] == "budget_stop"
    assert not calls


def test_redirect_stops_and_holds_cost(tmp_path, monkeypatch):
    calls = setup(monkeypatch, status=307)
    result = execute(tmp_path / "receipt")
    assert result["state"] == "stopped" and len(calls) == 1
    assert result["remaining_nanousd"] < direct.NANO
    assert (
        json.loads((tmp_path / "receipt").read_text().splitlines()[-1])["request_id"]
        == "req_abc01234"
    )


@pytest.mark.parametrize("request_id", [None, "secret header", "req_my-openai-secret"])
def test_only_safe_request_ids_and_trim_reference(monkeypatch, request_id):
    setup(monkeypatch, request_id=request_id)
    client = direct.NativeClient(MODELS[0], KEYS["openai"])
    result = client.measure("private sample", "  ship\n", 192)
    assert result["correct"] and result["first_label_correct"]
    assert "request_id" not in result


@pytest.mark.parametrize("bad", [True, -1, 3.5, 1000000000001])
def test_invalid_usage_or_unfinished_response(bad):
    raw = {
        "model": MODELS[2],
        "content": [{"text": "ship", "type": "text"}],
        "stop_reason": "max_tokens",
        "usage": {"input_tokens": 3, "output_tokens": 5},
    }
    assert not direct._score(MODELS[2], raw, "ship", 20, 300)["correct"]
    raw["usage"]["output_tokens"] = bad
    with pytest.raises(ValueError):
        direct._score(MODELS[2], raw, "ship", 20, 300)


def test_cli_preview_and_run(tmp_path, monkeypatch):
    calls = setup(monkeypatch)
    path = tmp_path / "input.jsonl"
    path.write_text(json.dumps(CASES[0]))
    cmd = ["providers", "benchmark", str(path), "--model", MODELS[0], "--max-usd", "0.01"]
    cli = CliRunner()
    result = cli.invoke(app, cmd)
    assert result.exit_code == 0 and not calls
    digest = json.loads(result.output)["digest"]
    monkeypatch.setenv("OPENAI_API_KEY", "my-openai-secret")
    result = cli.invoke(
        app, [*cmd, "--approve", digest, "--receipts", str(tmp_path / "test.jsonl")]
    )
    assert result.exit_code == 0 and len(calls) == 1
    assert "secret" not in result.output
