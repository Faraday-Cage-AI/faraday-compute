"""Local deterministic protocol demonstration. No learned model, AWS or external requests.

Run: uv run python scripts/workflow_tool_demo.py /tmp/faraday-native-demo
The directory must be new. The fixture deliberately knows the synthetic reference answers;
its score validates wiring only and is not evidence of model quality or improvement.
"""

import argparse
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from faraday_compute.config import Settings
from faraday_compute.environment_demo import example
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_runtime import native_action
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint


def demo(directory):
    directory.mkdir(parents=True, exist_ok=False)
    settings = Settings(data_dir=directory, tenant="demo", apply_enabled=False)
    service = EnvironmentService(settings)
    spec, content = example(settings.tenant)
    manifest = service.create(spec, content)
    tasks = service.artifacts.tasks(manifest["id"], "dev")

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            task = next(t for t in tasks if t["input"] in body["messages"][0]["content"])
            index = (len(body["messages"]) - 1) // 2
            actions = [{"tool": c["name"], "arguments": c["arguments"]} for c in task["calls"]]
            actions.append({"final": task["expected"]})
            message = native_action(actions[index], f"fixture_{index}")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "model": "synthetic-fixture",
                        "choices": [
                            {
                                "message": message,
                                "finish_reason": "tool_calls",
                            }
                        ],
                        # No invented token counts; usage and token cost stay unknown.
                    }
                ).encode()
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    variable = "FARADAY_SYNTHETIC_TOOL_DEMO_KEY"
    previous = os.environ.get(variable)
    os.environ[variable] = "synthetic-loopback-only"
    try:
        service.inference.budgets.create(
            InferenceBudget(
                name="demo",
                project="demo",
                max_usd="1",
                reserve_per_request_usd="0.01",
                approval_ref="Local synthetic protocol demo; no provider charge",
            )
        )
        service.inference.register(
            InferenceEndpoint(
                name="synthetic-fixture",
                budget="demo",
                provider="custom",
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
                model="synthetic-fixture",
                api_key_env=variable,
                model_revision="deterministic-fixture-v1",
                data_policy_ref="Synthetic data to loopback only",
                tool_calling="native",
                chat_template_ref="Deterministic fixture; no learned model or chat template",
            )
        )
        report = service.run(
            manifest["id"],
            EnvironmentBenchmark(
                models=["synthetic-fixture"],
                max_cases=3,
            ),
        )
        output = directory / "workflow-report.json"
        output.write_text(json.dumps(report, indent=2) + "\n")
        assert report["summary"][0]["passed"] == 3
        print(
            json.dumps(
                {
                    "report": str(output.resolve()),
                    "summary": report["summary"],
                    "requests": report["responses_received"],
                    "external_requests": 0,
                    "evidence": "Deterministic fixture. This is not a model quality result.",
                },
                indent=2,
            )
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        if previous is None:
            os.environ.pop(variable, None)
        else:
            os.environ[variable] = previous


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    demo(parser.parse_args().directory)
