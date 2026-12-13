// @ts-check

/**
 * Builds the two-service Python example that forwards `traceparent` over HTTP.
 *
 * @returns {string} Python source.
 */
export function traceLinkedExample() {
    return `# Synthetic HTTP handoff. No ERP, model or paid provider calls.
# Download two approved synthetic policies in the same project.
import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from faraday_compute.telemetry import TraceClient, TraceContext

sender_policy = json.loads(Path("sender-capture.json").read_text())
receiver_policy = json.loads(Path("receiver-capture.json").read_text())
if any(p["evidence_kind"] != "synthetic" for p in (sender_policy, receiver_policy)):
    raise SystemExit("This fixture requires two synthetic capture policies.")
if sender_policy["project"] != receiver_policy["project"]:
    raise SystemExit("Choose two synthetic policies in the same project.")

origin = os.environ["FARADAY_TRACE_ORIGIN"]
with (
    TraceClient(origin, token_env="FARADAY_SENDER_TOKEN") as sender,
    TraceClient(origin, token_env="FARADAY_RECEIVER_TOKEN") as receiver,
):
    orders = sender.workload(**sender_policy)
    inventory = receiver.workload(**receiver_policy)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        @inventory.observe(parent=lambda self: TraceContext.from_headers(self.headers))
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"available":false}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        @orders.observe()
        def check_order():
            # Forward only traceparent, only to this explicitly chosen service.
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/inventory",
                headers=orders.propagation_headers(),
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.load(response)

        assert check_order() == {"available": False}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    sender.flush()
    receiver.flush()
    print(json.dumps({"sender": sender.stats(), "receiver": receiver.stats()}))
`;
}
