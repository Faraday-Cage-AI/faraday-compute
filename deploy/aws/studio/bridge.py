"""Connect local Studio to a versioned private Lambda through the AWS SDK."""

import argparse
import base64
import hashlib
import hmac
import io
import json
import mimetypes
import re
import secrets
import subprocess
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import botocore.session
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'none'"
)


class Bridge:
    def __init__(self, plan, session=None):
        arn = plan["arn"]
        if not re.fullmatch(
            r"arn:aws:lambda:[a-z0-9-]+:[0-9]{12}:function:faraday-studio-[a-f0-9]{12}:1", arn
        ):
            raise ValueError("Expected a versioned Studio ARN")
        region, account = arn.split(":")[3:5]
        self.arn = arn
        self.lock = threading.Lock()
        self.key = secrets.token_urlsafe(44)
        self.pending = None
        self.expires = 0
        self.count = 0
        session = session or botocore.session.get_session()
        config = Config(
            region_name=region,
            connect_timeout=6,
            read_timeout=72,
            retries={"total_max_attempts": 1},
            ignore_configured_endpoint_urls=True,
        )
        if session.create_client("sts", config=config).get_caller_identity()["Account"] != account:
            raise ValueError("Choose the AWS profile for this Studio release")
        self.client = session.create_client("lambda", config=config)
        site = self.call({"studio": "assets"})
        raw = base64.b64decode(site["bundle"], validate=True)
        if site["release"] != plan["release"] or hashlib.sha256(raw).hexdigest() != plan["asset"]:
            raise ValueError("Unexpected AWS release")
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            self.files = {k: bundle.read(k) for k in bundle.namelist()}

    def call(self, event):
        self.count += 1
        response = self.client.invoke(FunctionName=self.arn, Payload=json.dumps(event).encode())
        with response["Payload"] as body:
            if (
                response.get("FunctionError")
                or response.get("ExecutedVersion") != "1"
                or response["StatusCode"] != 200
            ):
                raise ValueError("Unexpected invocation result")
            return json.loads(body.read())

    def api(self, path, method="GET", body=b""):
        # Consume each initial read once. A repeated read, a write or expiry
        # discards the rest so subsequent requests cannot replay an old revision.
        with self.lock:
            if self.pending is None:
                self.pending = {}
                if method == "GET" and not body:
                    self.pending = self.call({"studio": "initial"})["initial"]
                    self.expires = time.monotonic() + 5
            if (
                method == "GET"
                and not body
                and path in self.pending
                and time.monotonic() < self.expires
            ):
                result = self.pending.pop(path)
            else:
                self.pending.clear()
                url = urlsplit(path)
                result = self.call(
                    dict(
                        method=method,
                        path=url.path,
                        query=url.query,
                        body=base64.b64encode(body).decode(),
                    )
                )
        return result["status"], base64.b64decode(result["body"], validate=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def deliver(self, code, data=b"", mime="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(data)

    def route(self):
        bridge = self.server.bridge
        headers = self.headers
        if (
            headers.get_all("Host") != [self.server.authority]
            or headers.get_all("Origin", [self.server.origin]) != [self.server.origin]
            or headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")
        ):
            return self.deliver(403)
        path = urlsplit(self.path)
        if path.netloc or path.scheme:
            return self.deliver(403)
        if self.command == "GET" and path.path.startswith("/studio/"):
            name = path.path[1:]
            if name not in bridge.files:
                if name.startswith("studio/_app/") or "." in name:
                    return self.deliver(404)
                name = "studio/200.html"
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if name.endswith(".js"):
                mime = "application/javascript"
            if mime == "text/html":
                mime += "; charset=utf-8"
            return self.deliver(200, bridge.files[name], mime)
        if not hmac.compare_digest(
            headers.get("Authorization", "").encode(), ("Bearer " + bridge.key).encode()
        ):
            return self.deliver(401, b'{"detail":"Connect to this AWS workspace"}')
        if (
            self.command == "GET"
            and path.path == "/reports/benchmark"
            and "benchmark.html" in bridge.files
        ):
            return self.deliver(200, bridge.files["benchmark.html"], "text/html; charset=utf-8")
        if not (path.path.startswith("/v1/") or path.path == "/openapi.json"):
            return self.deliver(404)
        if headers.get("Transfer-Encoding") or len(headers.get_all("Content-Length") or []) > 1:
            return self.deliver(400)
        length = headers.get("Content-Length", "0")
        if not re.fullmatch("[0-9]{1,7}", length) or int(length) > 1024000:
            return self.deliver(413)
        if any(k.lower().startswith("x-faraday-") and "key" in k.lower() for k in headers):
            return self.deliver(403, b'{"detail":"Use the direct CLI for personal keys."}')
        try:
            status, data = bridge.api(self.path, self.command, self.rfile.read(int(length)))
        except (ValueError, KeyError, OSError, BotoCoreError, ClientError):
            return self.deliver(503, b'{"detail":"Check AWS access. No automatic retry."}')
        return self.deliver(status, data)

    do_GET = do_POST = do_PATCH = route


def launch(bridge, studio, check=None, draft=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.authority = "127.0.0.1:" + str(server.server_port)
        server.origin = "http://" + server.authority
        server.bridge = bridge
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            context = dict(
                origin=server.origin,
                key=bridge.key,
                draft=draft,
                report="benchmark.html" in bridge.files,
                check=check,
            )
            result = subprocess.run(
                ["node", str(Path(__file__).resolve().with_name("open.cjs"))],
                input=json.dumps(context).encode(),
                cwd=studio,
                check=False,
            )
        finally:
            server.shutdown()
        print("AWS invocations", bridge.count)
        return result.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("studio", type=Path, help="Studio directory with Playwright installed")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--draft", help="Open a saved AWS improvement with recorded billing time")
    args = parser.parse_args()
    raise SystemExit(
        launch(Bridge(json.loads(args.plan.read_bytes())), args.studio, args.verify, args.draft)
    )
