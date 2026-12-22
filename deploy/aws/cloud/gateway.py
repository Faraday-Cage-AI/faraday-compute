"""HTTP API v2 entry point for a single, pinned, synthetic Studio workspace."""

import base64
import hashlib
import io
import json
import mimetypes
import os
import re
import secrets
import time
import zipfile
from contextlib import closing
from functools import cache
from pathlib import Path
from urllib.parse import parse_qs

from . import access, execution, routing, targets, views

STATIC = Path(__file__).parent / "static"
WRITE = {"/v1/data/demo", "/v1/data/synthetic-examples", "/v1/data/datasets", "/v1/training-drafts"}
EDIT = re.compile(r"/v1/training-drafts/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
PREVIEW = "/v1/improvements/preview"
JSON = "application/json"
HTML = "text/html; charset=utf-8"


def response(status, body=b"", mime=JSON, *, location=None, cookies=(), immutable=False):
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    if isinstance(body, str):
        body = body.encode()
    nonce = secrets.token_urlsafe(20)
    if mime == HTML:
        body = body.replace(b"<script>", f'<script nonce="{nonce}">'.encode())
    headers = {
        "content-type": mime,
        "cache-control": "public, max-age=31536000, immutable"
        if immutable
        else "private, no-store",
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "no-referrer",
        "strict-transport-security": "max-age=31536000",
        "cross-origin-resource-policy": "same-origin",
        "content-security-policy": f"default-src 'none'; script-src 'self' 'nonce-{nonce}'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
        "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    }
    if status == 401:
        headers["x-faraday-authentication"] = "company"
    if location:
        headers["location"] = location
    return dict(
        statusCode=status,
        headers=headers,
        cookies=list(cookies),
        body=base64.b64encode(body).decode(),
        isBase64Encoded=True,
    )


def error(code):
    details = {
        401: "Sign in to open Studio.",
        403: "This operation is disabled on this workspace.",
        409: "Read the latest workspace before continuing.",
        503: "Service unavailable. Check saved status before retrying.",
    }
    return response(code, {"detail": details.get(code, "Request refused.")})


def invoke(target, event):
    arn = os.environ[target]
    result = access.aws("lambda").invoke(FunctionName=arn, Payload=json.dumps(event).encode())
    with closing(result["Payload"]) as body:
        if (
            result.get("FunctionError")
            or result["StatusCode"] != 200
            or result.get("ExecutedVersion") != arn.rsplit(":", 1)[-1]
        ):
            raise RuntimeError("Invocation failed")
        return json.load(body)


@cache
def benchmark():
    result = invoke("STUDIO", {"studio": "assets"})
    raw = base64.b64decode(result["bundle"], validate=True)
    if hashlib.sha256(raw).hexdigest() != os.environ["ASSET"]:
        raise ValueError("Asset mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return archive.read("benchmark.html")


# Same-origin, versioned readers only. Stay below the Lambda response limit
# after base64 encoding. Do not broaden the page policy to allow WebAssembly.
MEDIA = {
    "index.js": "text/javascript",
    "ocr-worker.js": "text/javascript",
    "speech-worker.js": "text/javascript",
    "wasm/whisper-node.js": "text/javascript",
    "pdf.worker.mjs": "text/javascript",
    "tesseract-core-lstm.wasm.js": "text/javascript",
    "eng.traineddata.gz": "application/gzip",
    "model.json": JSON,
    "runtime.bin": "application/octet-stream",
    **{f"speech-{n}.bin": "application/octet-stream" for n in range(11)},
}


def static(path):
    name = path.removeprefix("/studio/")
    if name.startswith("media/v1/"):
        reader = name.removeprefix("media/v1/")
        file = STATIC / name
        if (
            reader not in MEDIA
            or not file.is_file()
            or STATIC not in file.resolve().parents
            or file.stat().st_size > 4 * 1024 * 1024
        ):
            return error(404)
        result = response(200, file.read_bytes(), MEDIA[reader])
        if reader in ("ocr-worker.js", "speech-worker.js"):
            result["headers"]["content-security-policy"] = (
                "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; "
                "connect-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'"
            )
        return result
    if not (name.startswith("_app/") or name in ("faraday-logo.svg", "faraday-coil.svg")):
        return None
    file = STATIC / name
    if not file.is_file() or STATIC not in file.resolve().parents:
        return error(404)
    mime = mimetypes.guess_type(name)[0]
    if (
        file.suffix not in (".js", ".json", ".svg", ".woff2", ".css", ".woff", ".png", ".webp")
        or not mime
    ):
        return error(404)
    return response(200, file.read_bytes(), mime, immutable=name.startswith("_app/immutable/"))


def login(path, headers, body, cookies):
    if (
        headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded"
        or len(body) > 1024
    ):
        return error(400)
    form = parse_qs(body.decode(), max_num_fields=2)
    if path == "/login/start" and set(form) == {"email"}:
        if len(form["email"]) != 1 or len(form["email"][0]) > 254:
            return error(400)
        challenge = access.begin(form["email"][0])
        return response(200, views.login(True), HTML, cookies=[challenge])
    if path == "/login/finish" and set(form) == {"code"} and len(form["code"]) == 1:
        token = access.finish(cookies.get(access.CHALLENGE, ""), form["code"][0].strip())
        clear = access.cookie(access.CHALLENGE)
        if token:
            return response(303, location="/", cookies=[*token, clear])
        return response(400, views.login(failed=True), HTML, cookies=[clear])
    return error(400)


def api(path, method="GET", query="", body=b""):
    request = dict(path=path, method=method, query=query, body=base64.b64encode(body).decode())
    if method != "GET" and not (method == "POST" and path == PREVIEW):
        if not (
            (method == "POST" and path in WRITE) or (method == "PATCH" and EDIT.fullmatch(path))
        ):
            return error(403)
        backup = invoke("BACKUP", {"action": "snapshot"})
        if backup.get("verified") is not True or not backup.get("source_etag"):
            return error(503)
        request["if_match"] = backup["source_etag"]
    result = invoke("STUDIO", request)
    return response(result["status"], base64.b64decode(result["body"], validate=True))


def snapshot():
    data = invoke("STUDIO", {"studio": "initial"})["initial"]
    items = {
        path: dict(status=v["status"], body=json.loads(base64.b64decode(v["body"], validate=True)))
        for path, v in data.items()
    }
    if items["/v1/data/workspace"]["body"].get("synthetic_only") is not True:
        return error(503)
    return response(200, items)


def roster(probe=None, windows=1, idle=0, *, inference_limits=None):
    saved = api("/v1/improvements")
    if saved["statusCode"] != 200:
        raise RuntimeError("Catalog unavailable")
    records = json.loads(base64.b64decode(saved["body"]))["items"]
    if any(r["evidence_kind"] != "synthetic" for r in records):
        raise ValueError("Unexpected data")
    rows = []
    for record in records[:10]:
        run_id = record["latest_run_id"]
        state = "Draft"
        seconds = None
        if run_id:
            state = "Status unavailable"
            if re.fullmatch("[0-9a-f]{64}", run_id):
                saved_run = api("/v1/improvements/" + run_id)
                if saved_run["statusCode"] == 200:
                    report = json.loads(base64.b64decode(saved_run["body"]))
                    state = {
                        "kept": "Kept baseline",
                        "recommended": "Candidate recommended",
                        "failed": "Failed",
                        "running": "Running",
                        "timed_out": "Timed out",
                    }.get(report["state"], state)
                    seconds = report.get("billable_seconds")
        rows.append(dict(name=record["name"], run_id=run_id, state=state, billable_seconds=seconds))
    resources = {
        "aws": dict(status="connected", detail="Studio connected. SageMaker history available.")
    }
    resources.update(invoke("TARGETS", {"probe": probe}))
    return dict(
        providers=resources,
        training=rows,
        routes=routing.routes(resources, windows, idle, inference_limits=inference_limits),
        warm_comparison=None if inference_limits else routing.warm_comparison(),
        launch_enabled=False,
        synthetic_only=True,
    )


def dispatch(event):
    req = event["requestContext"]
    headers = event["headers"]
    domain = os.environ["DOMAIN"]
    path = event["rawPath"]
    method = req["http"]["method"]
    if (
        req["domainName"] != domain
        or headers.get("host") != domain
        or not re.fullmatch(r"/[a-zA-Z0-9._/-]{0,440}", path)
        or "//" in path
        or any(s.startswith(".") for s in path.split("/"))
    ):
        return error(403)
    if method == "GET":
        if path == "/cloud.css":
            return response(200, views.CSS, "text/css")
        if path.startswith("/studio/") and (asset := static(path)):
            return asset
    if method not in ("GET", "POST", "PATCH"):
        return error(405)
    body = event.get("body") or ""
    if len(body) > 1400000:
        return error(413)
    body = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode()
    if len(body) > 1024000 or (method == "GET" and body):
        return error(413)
    if path == "/mcp":
        from .mcp import serve

        return serve(req, headers, body)
    if "authorization" in headers or any(
        h.startswith("x-faraday-") and h != "x-faraday-csrf" for h in headers
    ):
        return error(403)
    if method != "GET" and (
        headers.get("origin") != "https://" + domain
        or headers.get("sec-fetch-site", "same-origin") != "same-origin"
    ):
        return error(403)
    cookies = access.cookies(event.get("cookies", []))
    if path.startswith("/login/") and method == "POST":
        return login(path, headers, body, cookies)
    token = cookies.get(access.SESSION, "")
    actor = access.identify(token)
    if path == "/sign-out" and method == "GET":
        if headers.get("sec-fetch-site") not in ("same-origin", "none"):
            return error(403)
        if cookies.get(access.REFRESH):
            access.revoke(cookies[access.REFRESH])
        elif actor:
            access.aws("cognito-idp").global_sign_out(AccessToken=token)
        result = response(
            303,
            location="/",
            cookies=[
                access.cookie(access.SESSION),
                access.cookie(access.CHALLENGE),
                access.cookie(access.REFRESH),
            ],
        )
        result["headers"]["clear-site-data"] = '"cache", "storage"'
        return result
    # Only refresh on safe navigations and explicit checks. A write is never replayed.
    renewed = []
    if (
        method == "GET"
        and (
            path in ("/", "/v1/session", "/reports/benchmark", "/studio")
            or path.startswith("/studio/")
        )
        and (not actor or actor["expires_at"] <= time.time() + 300)
    ):
        updated, renewed = access.renew(cookies.get(access.REFRESH), actor)
        if updated:
            actor = updated
    if not actor:
        if method == "GET" and (
            path == "/" or path.startswith("/studio") or path == "/reports/benchmark"
        ):
            return response(200, views.login(), HTML)
        return error(401)
    result = authorized(path, method, actor, headers, event, body)
    result["cookies"].extend(renewed)
    return result


def jobs(action, arguments):
    return invoke("EXECUTION", dict(action=action, arguments=arguments))


def job_request(path, headers, body):
    action = path.removeprefix("/cloud/jobs/")
    media = headers.get("content-type", "").split(";")[0]
    if len(body) > 1024:
        return error(413)
    try:
        if media == JSON and headers.get("x-faraday-csrf") == "1":
            args = json.loads(body)
        elif media == "application/x-www-form-urlencoded":
            fields = parse_qs(
                body.decode(), keep_blank_values=True, max_num_fields=2, strict_parsing=True
            )
            if any(len(v) != 1 for v in fields.values()):
                return error(400)
            args = {k: v[0] for k, v in fields.items()}
        else:
            return error(403)
    except (ValueError, RecursionError):
        return error(400)
    if not execution.valid(action, args):
        return error(400)
    result = jobs(action, args)
    code = 409 if "error" in result else 200
    if media == JSON:
        return response(code, result)
    return response(code, views.job(result), HTML)


def authorized(path, method, actor, headers, event, body):
    if path.startswith("/cloud/jobs/") and method == "POST":
        return job_request(path, headers, body)
    probe = (
        path.removeprefix("/check/") if path.startswith("/check/") and method == "POST" else None
    )
    if (path == "/" and method == "GET") or probe in targets.PARAMS:
        state = roster(probe)
        return response(
            200,
            views.cloud(
                actor,
                state["providers"],
                state["training"],
                state["routes"],
                jobs("list_jobs", {}),
                state.get("warm_comparison"),
            ),
            HTML,
        )
    if method == "GET":
        if path == "/v1/session":
            return response(200, actor)
        if path == "/cloud/targets":
            return response(200, roster())
        if path == "/cloud/snapshot":
            return snapshot()
        if path == "/reports/benchmark":
            return response(200, benchmark(), HTML)
        if path == "/studio" or path.startswith("/studio/"):
            return response(200, (STATIC / "200.html").read_bytes(), HTML)
    if path.startswith("/v1/") or path == "/openapi.json":
        if method != "GET" and (
            headers.get("x-faraday-csrf") != "1"
            or headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            return error(403)
        return api(path, method, event.get("rawQueryString", ""), body)
    return error(404)


def handler(event, context):
    try:
        result = dispatch(event)
    except Exception:
        result = error(503)
    # No exception text, user identifiers, paths, tokens, payloads or query strings.
    if result["statusCode"] >= 400:
        print(json.dumps({"status": result["statusCode"], "request": context.aws_request_id}))
    return result
