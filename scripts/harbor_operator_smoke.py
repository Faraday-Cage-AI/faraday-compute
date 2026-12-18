"""Qualify packaged Harbor jobs under the operator's production resource limits.

Run inside the built image on an internal network that reaches only its database,
with a read-only root and a 64 MiB temporary filesystem. Only synthetic data and
loopback HTTP are used. This is runtime/integration evidence, never a trained-model
or paid-provider benchmark.
"""

import asyncio
import json
import os
import socket
import tempfile
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import uvicorn
from mcp import Client, StdioServerParameters

from faraday_compute.api import create_app
from faraday_compute.config import Settings
from faraday_compute.environment_demo import example
from faraday_compute.environment_runtime import native_action
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.harbor_bridge import HARBOR_VERSION, reference_check, runtime_available
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint


async def verify_packaged_mcp(origin, token, run_id):
    """Use the installed executable and read back a job with paid starts disabled."""
    server = StdioServerParameters(
        command="faraday-mcp",
        args=[],
        env={
            "FARADAY_URL": origin,
            "FARADAY_API_TOKEN": token,
            "FARADAY_WORKSPACE": "home",
            "FARADAY_CLOUD_ONLY": "1",
            "HARBOR_TELEMETRY": "off",
            "DO_NOT_TRACK": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    async with Client(server) as client:
        targets = await client.call_tool("list_compute_targets", {})
        assert not targets.is_error and targets.structured_content["model_requests_made"] == 0
        (target,) = targets.structured_content["targets"]
        assert target["connected"] and not target["starts_enabled"]
        saved = await client.call_tool(
            "benchmark_status", {"compute_target": target["compute_target"], "run_id": run_id}
        )
        assert not saved.is_error
        report = saved.structured_content
        assert report["id"] == run_id and report["status"] == "completed" and not report["active"]


def main():
    assert Settings.from_env().workflow_engine == "harbor", "Image must enable Harbor"
    assert runtime_available(), "Image must contain the exact pinned Harbor runtime"
    assert os.environ.get("HARBOR_TELEMETRY") == "off"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="faraday-harbor-image-") as temporary:
        settings = Settings(
            data_dir=Path(temporary),
            tenant="synthetic",
            token="synthetic-operator-credential-for-image-check-only",
            workflow_engine="harbor",
        )
        service = EnvironmentService(settings)
        spec, content = example(settings.tenant)
        manifest = service.create(spec, content)
        tasks = [json.loads(line) for line in content.splitlines()]
        calls = []
        os.environ["HARBOR_IMAGE_PROVIDER_KEY"] = "synthetic-image-key"

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                assert self.path == "/v1/chat/completions"
                assert self.headers["Authorization"] == "Bearer synthetic-image-key"
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = body["messages"]
                task = next(t for t in tasks if t["input"] in messages[0]["content"])
                step = (len(messages) - 1) // 2
                calls.append({"model": body["model"], "task_id": task["id"], "step": step})
                if step < len(task["calls"]):
                    call = task["calls"][step]
                    action = {"tool": call["name"], "arguments": call["arguments"]}
                else:
                    action = {
                        "final": task["expected"]
                        if body["model"] == "baseline"
                        else "synthetic-wrong-answer"
                    }
                native = "tools" in body
                message = (
                    native_action(action, f"call-{step}")
                    if native
                    else {"role": "assistant", "content": json.dumps(action)}
                )
                payload = json.dumps(
                    {
                        "choices": [
                            {
                                "message": message,
                                "finish_reason": "tool_calls"
                                if message.get("tool_calls")
                                else "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        provider_thread = Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        server = None
        thread = None
        try:
            service.inference.budgets.create(
                InferenceBudget(
                    name="image-check",
                    project="workflow-example",
                    max_usd="2",
                    reserve_per_request_usd="0.1",
                    approval_ref="Synthetic container qualification; no paid destinations",
                )
            )
            for model in ("baseline", "candidate"):
                service.inference.register(
                    InferenceEndpoint(
                        name=model,
                        model=model,
                        budget="image-check",
                        provider="custom",
                        base_url=f"http://127.0.0.1:{provider.server_port}/v1",
                        api_key_env="HARBOR_IMAGE_PROVIDER_KEY",
                        model_revision="synthetic-v1",
                        data_policy_ref="Synthetic loopback fixture only",
                        tool_calling="native",
                        chat_template_ref="synthetic-v1",
                        limits={"max_requests": 32},
                    )
                )
            reference = reference_check(service, manifest["id"], max_cases=2)
            assert reference["checked"] == 2 and reference["model_requests"] == 0 and not calls
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = uvicorn.Server(
                uvicorn.Config(create_app(settings), log_level="error", access_log=False)
            )
            thread = Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
            thread.start()

            def request(path, data=None, run_id=None, expected=200):
                headers = {
                    "Authorization": f"Bearer {settings.token}",
                    "Content-Type": "application/json",
                }
                if run_id:
                    headers["Idempotency-Key"] = run_id
                req = urllib.request.Request(
                    origin + path,
                    headers=headers,
                    data=None if data is None else json.dumps(data).encode(),
                )
                try:
                    with urllib.request.urlopen(req, timeout=20) as response:
                        status, result = response.status, json.load(response)
                except urllib.error.HTTPError as exc:
                    status, result = exc.code, json.load(exc)
                assert status == expected, (path, status, result)
                return result

            deadline = time.monotonic() + 20
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started, "Operator did not start"
            assert request("/v1/environments/worker")["accepting"]
            for protocol in ("native_tools", "json_actions"):
                body = {"models": ["baseline", "candidate"], "max_cases": 2, "protocol": protocol}
                prefix = f"/v1/environments/{manifest['id']}"
                plan = request(prefix + "/benchmark-plan", body)
                assert plan["execution_contract"]["engine"] == "harbor"
                assert plan["execution_contract"]["version"] == HARBOR_VERSION
                run_id = str(uuid4())
                submission = {**body, "approved": True, "approved_plan": plan["approval_digest"]}
                request(prefix + "/runs", submission, run_id, expected=202)
                deadline = time.monotonic() + 90
                while True:
                    report = request(f"/v1/environments/reports/{run_id}")
                    if report["execution"]["state"] not in {"queued", "running", "stopping"}:
                        break
                    assert time.monotonic() < deadline, "Harbor comparison timed out"
                    time.sleep(0.1)
                assert report["execution"]["state"] == "completed", report
                assert [(r["model"], r["passed"]) for r in report["summary"]] == [
                    ("baseline", 2),
                    ("candidate", 0),
                ]
                assert len(report["request_ids"]) == 8
                assert report["request_costs"]["held_usd"] == "0.800000"
                assert all(r["harbor_verified"] for r in report["cases"])
                previous = len(calls)
                duplicate = request(prefix + "/runs", submission, run_id, expected=409)
                assert duplicate["comparison_admission"]["state"] == "existing"
                assert len(calls) == previous
            asyncio.run(verify_packaged_mcp(origin, settings.token, run_id))
            assert len(calls) == len(request("/v1/inference/requests")) == 16
            assert len(request("/v1/environments/reports")) == 2
            assert request("/v1/environments/worker")["active"] == 0
            peak = Path("/sys/fs/cgroup/memory.peak")
            print(
                json.dumps(
                    {
                        "harbor_version": HARBOR_VERSION,
                        "packaged_mcp_read": True,
                        "reference_tasks": 2,
                        "verified_model_cases": 8,
                        "synthetic_http_requests": 16,
                        "protocols": ["native_tools", "json_actions"],
                        "duplicate_submission_replayed": False,
                        "real_provider_requests": 0,
                        "elapsed_seconds": round(time.monotonic() - started, 2),
                        "peak_container_memory_bytes": int(peak.read_text())
                        if peak.exists()
                        else None,
                    },
                    sort_keys=True,
                )
            )
        finally:
            if server:
                server.should_exit = True
            if thread:
                thread.join(30)
                assert not thread.is_alive(), "Operator did not stop cleanly"
            service.inference.close()
            provider.shutdown()
            provider.server_close()
            provider_thread.join(5)


if __name__ == "__main__":
    main()
