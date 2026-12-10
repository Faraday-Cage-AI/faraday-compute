"""Execute the exact downloaded examples against HTTP and the real scoped API.

The pinned SDK ships with the Harbor extra; that CI job requires these checks
without skips. All prompts, credentials and provider responses are local fixtures.
"""

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference import config
from test_inference import wire as _wire
from test_inference_credentials import policy

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_aliases import AliasCreate

pytest.importorskip("openai")
wire = _wire


def examples(origin, model="orders", access=False):
    source = Path("src/faraday_compute/studio/inference-code.js").read_text()
    script = (
        f"const location={{origin:{json.dumps(origin)}}};\n"
        + source
        + f"\nconsole.log(JSON.stringify(inferenceClientExamples({json.dumps(model)},"
        + str(access).lower()
        + ",64)));"
    )
    result = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, timeout=10, check=True
    )
    return json.loads(result.stdout)


@contextmanager
def http_api(api):
    state = {"calls": [], "fail_status": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            state["calls"].append((self.command, self.path, dict(self.headers), body))
            if self.path == "/v1/chat/completions" and state["fail_status"]:
                self.send_response(state["fail_status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Location", state["origin"] + "/redirect-canary")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"fixture rejection"}}')
                return
            response = api.request(
                self.command, self.path, content=body, headers=dict(self.headers)
            )
            self.send_response(response.status_code)
            self.send_header(
                "Content-Type", response.headers.get("Content-Type", "application/json")
            )
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = respond
        do_POST = respond

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state["origin"] = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def client_example(settings, wire, tmp_path):
    service = InferenceService(settings)
    service.register(config(wire, limits={"max_requests": 20, "max_output_tokens": 64}))
    endpoint = service.endpoint("test-model")
    service.aliases.create(
        AliasCreate(
            name="orders",
            endpoint="test-model",
            endpoint_digest=endpoint["digest"],
            budget_digest=endpoint["budget"]["digest"],
            reason="Synthetic SDK fixture",
        )
    )
    with TestClient(create_app(settings)) as api:
        issued = api.post(
            "/v1/inference/credentials",
            headers={"Authorization": "Bearer " + settings.token},
            json=policy(service, max_output_tokens=8),
        )
        assert issued.status_code == 201, issued.text
        with http_api(api) as http:
            code = examples(http["origin"])
            script = tmp_path / "faraday_inference.py"
            script.write_text(code["python"])
            (tmp_path / "prompt.txt").write_text("Synthetic approved prompt")
            (tmp_path / "request.json").write_text(code["body"])
            # A hostile local curlrc and unreachable environment proxies must
            # not change the copied examples' destination or retry policy.
            (tmp_path / ".curlrc").write_text("location\nretry = 2\n")
            env = {
                **os.environ,
                "FARADAY_INFERENCE_TOKEN": issued.json()["token"],
                "REQUEST_ID": str(uuid4()),
                "HTTP_PROXY": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "ALL_PROXY": "http://127.0.0.1:1",
                "NO_PROXY": "",
                "CURL_HOME": str(tmp_path),
            }

            def run(*args, environment=None, shell=None):
                return subprocess.run(
                    ["/bin/sh", "-c", shell] if shell else [sys.executable, str(script), *args],
                    cwd=tmp_path,
                    env=env if environment is None else environment,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )

            yield service, http, wire, env, run, code
    service.close()


def test_downloaded_sdk_checks_then_calls_selected_alias_and_reads_original_receipt(client_example):
    service, http, wire, env, run, _ = client_example
    checked = run()
    assert checked.returncode == 0, checked.stderr
    assert "Access checked for orders (no model request sent)" in checked.stdout
    assert [call[:2] for call in http["calls"]] == [
        ("GET", "/v1/inference/credentials/self"),
        ("GET", "/v1/models"),
    ]
    assert not wire["requests"] and not service.requests()
    sent = run("--send", "--prompt-file", "prompt.txt")
    assert sent.returncode == 0, sent.stderr
    assert "private-answer-canary" in sent.stdout and env["REQUEST_ID"] in sent.stdout
    admitted = service.request(env["REQUEST_ID"])
    assert admitted["status"] == "completed"
    assert len(wire["requests"]) == 1 and wire["requests"][0][1]["max_tokens"] == 8
    posted = [c for c in http["calls"] if c[0] == "POST"]
    assert json.loads(posted[0][3])["model"] == "orders"
    status = run("--status")
    assert status.returncode == 0, status.stderr
    assert '"status": "completed"' in status.stdout
    duplicate = run("--send", "--prompt-file", "prompt.txt")
    assert duplicate.returncode != 0 and "HTTP 409" in duplicate.stderr
    assert len(wire["requests"]) == 1


@pytest.mark.parametrize("status", [302, 403, 409, 429, 500])
def test_sdk_does_not_retry_or_follow_a_model_call_redirect(client_example, status):
    _, http, wire, _, run, _ = client_example
    http["fail_status"] = status
    result = run("--send", "--prompt-file", "prompt.txt")
    assert result.returncode != 0
    assert f"HTTP {status}" in result.stderr
    assert [c[1] for c in http["calls"]].count("/v1/chat/completions") == 1
    assert not any(c[1] == "/redirect-canary" for c in http["calls"])
    assert not wire["requests"]


def test_operator_token_cannot_be_used_by_the_downloaded_application(client_example, settings):
    _, http, wire, env, run, _ = client_example
    result = run(environment={**env, "FARADAY_INFERENCE_TOKEN": settings.token})
    assert result.returncode != 0 and "HTTP 403" in result.stderr
    assert len(http["calls"]) == 1 and not wire["requests"]


@pytest.mark.parametrize("request_id", ["missing", "../../session"])
def test_send_requires_a_retained_uuid_before_network_access(client_example, request_id):
    _, http, _, env, run, _ = client_example
    modified = {**env, "REQUEST_ID": request_id}
    if request_id == "missing":
        modified.pop("REQUEST_ID")
    result = run("--send", "--prompt-file", "prompt.txt", environment=modified)
    assert result.returncode != 0 and not http["calls"]


def test_copied_curl_executes_without_local_config_proxies_or_redirects(client_example):
    _, http, wire, env, run, code = client_example
    check = run(shell=code["check"])
    assert check.returncode == 0, check.stderr
    assert json.loads(check.stdout)["kind"] == "faraday_inference_access"
    assert not wire["requests"]
    # The JSON example uses the endpoint output ceiling. The API rejects an
    # application with a lower grant; downloaded application examples use 8.
    rejected = run(shell=code["call"])
    assert rejected.returncode != 0 and not wire["requests"]
    body = json.loads(code["body"])
    body["max_tokens"] = 8
    Path(env["CURL_HOME"], "request.json").write_text(json.dumps(body))
    send = run(shell=code["call"])
    assert send.returncode == 0, send.stderr
    assert json.loads(send.stdout)["faraday"]["status"] == "completed"
    assert len(wire["requests"]) == 1
    status = run(shell=code["status"])
    assert json.loads(status.stdout)["id"] == env["REQUEST_ID"]
    http["fail_status"] = 302
    run(shell=code["call"], environment={**env, "REQUEST_ID": str(uuid4())})
    assert not any(c[1] == "/redirect-canary" for c in http["calls"])
    assert len(wire["requests"]) == 1
