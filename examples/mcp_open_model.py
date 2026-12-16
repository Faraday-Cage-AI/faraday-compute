"""Run two synthetic prompts through a temporary workspace and a local llama.cpp server.

Pass a reviewed, single-file chat GGUF and an installed llama-server. This example
only talks to loopback. The local budget holds are test limits, not API charges.
"""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from mcp import Client, StdioServerParameters

from faraday_compute.config import Settings
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceSetup
from faraday_compute.open_models import repository


@contextmanager
def local_server(command, env):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with subprocess.Popen(
        [*command, "--host", "127.0.0.1", "--port", str(port)],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    ) as process:
        try:
            yield process, f"http://127.0.0.1:{port}"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()


def ready(process, url, token):
    with httpx.Client(trust_env=False, timeout=2) as http:
        for _ in range(300):
            if process.poll() is not None:
                raise RuntimeError("Local server exited before becoming ready")
            try:
                reply = http.get(url, headers={"Authorization": "Bearer " + token})
                if reply.is_success:
                    return reply.json()
            except httpx.TransportError:
                pass
            time.sleep(0.25)
    raise TimeoutError("Local server did not become ready")


async def infer(origin, token, model, revision):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "faraday_compute.mcp"],
        env={"FARADAY_URL": origin, "FARADAY_API_TOKEN": token, "FARADAY_MCP_MAX_HOLD_USD": "0.02"},
    )
    async with Client(params) as client:

        async def call(name, **args):
            reply = await client.call_tool(name, args, read_timeout_seconds=150)
            if reply.is_error:
                raise RuntimeError(f"{name} failed. No automatic retry.")
            return reply.structured_content

        result = await call("find_open_models", query=model)
        (card,) = result["items"]
        (target,) = card["endpoints"]
        if (
            card["repository"] != model
            or target["state"] != "configured"
            or target["model_revision"] != revision
        ):
            raise RuntimeError("Unexpected model configuration")
        prompts = [
            f"Available stock is {n}. The order needs 10. "
            "If stock covers the order reply ship. Otherwise reply hold. One word only."
            for n in (12, 8)
        ]
        plan = await call(
            "quote_inference",
            model=target["name"],
            prompts=prompts,
            delivery="sequential",
            max_tokens=128,
        )
        if (
            plan["endpoint"]["model"] != model
            or plan["endpoint"]["model_revision"] != revision
            or plan["total_hold_usd"] != "0.020000"
            or plan["requests"] != 2
        ):
            raise RuntimeError("Unexpected local quote")
        batch = await call(
            "start_inference",
            run_id=plan["run_id"],
            approval_digest=plan["approval_digest"],
            approved=True,
            max_hold_usd="0.02",
        )
        answers = []
        for item, uid, expected in zip(
            batch["items"], plan["request_ids"], ["ship", "hold"], strict=True
        ):
            status = await call("inference_status", request_id=uid)
            if (
                status["status"] != "completed"
                or item["receipt"]["id"] != uid
                or not item.get("output")
            ):
                raise RuntimeError("Missing local output or receipt")
            answers.append(
                dict(
                    expected=expected,
                    output=item["output"],
                    exact=item["output"].strip().lower() == expected,
                    receipt=item["receipt"],
                )
            )
        return {"repository": model, "gguf_sha256": revision, "answers": answers}


def run(args, directory):
    token, key = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    key_file = directory / "local.key"
    key_file.write_text(key + "\n")
    env = {"PATH": os.environ["PATH"], "HOME": str(directory)}
    cmd = [
        str(args.server.resolve()),
        "--offline",
        "--no-webui",
        "--no-mmproj",
        "--parallel",
        "1",
        "--ctx-size",
        "2048",
        "--model",
        str(args.gguf.resolve()),
        "--alias",
        args.model,
        "--api-key-file",
        str(key_file),
    ]
    with local_server(cmd, env) as (server, url):
        models = ready(server, url + "/v1/models", key)
        if args.model not in {m["id"] for m in models["data"]}:
            raise RuntimeError("The model server did not advertise the requested ID")
        settings = Settings(directory, token=token)
        service = InferenceService(settings)
        try:
            service.budgets.create(
                InferenceBudget(
                    name="example",
                    project="local",
                    max_usd="0.02",
                    reserve_per_request_usd="0.01",
                    approval_ref="Two synthetic, local requests",
                )
            )
            endpoint = InferenceSetup(
                name="local-model",
                model=args.model,
                model_revision=args.sha256,
                provider="custom",
                api_key_env="LOCAL_MODEL_KEY",
                base_url=url + "/v1",
                budget="example",
                data_policy_ref="Local synthetic example",
                limits={"max_requests": 2, "timeout_seconds": 60},
            ).endpoint()
            service.register(endpoint)
        finally:
            service.close()
        operator = [sys.executable, "-m", "faraday_compute.cli", "serve"]
        with local_server(
            operator,
            dict(
                env, FARADAY_DATA_DIR=str(directory), FARADAY_API_TOKEN=token, LOCAL_MODEL_KEY=key
            ),
        ) as (app, origin):
            ready(app, origin + "/v1/session", token)
            return asyncio.run(infer(origin, token, args.model, args.sha256))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="Exact owner/model ID for the supplied file")
    parser.add_argument("gguf", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--server", type=Path, required=True)
    args = parser.parse_args()
    args.model = repository.validate_python(args.model)
    with args.gguf.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != args.sha256:
            parser.error("GGUF SHA-256 does not match the reviewed file")
    with tempfile.TemporaryDirectory() as temp:
        result = run(args, Path(temp))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
