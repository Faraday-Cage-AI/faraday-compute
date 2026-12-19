import base64
import hashlib
import re
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute import api as api_module
from faraday_compute import cli as cli_module
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.studio_assets import IMMUTABLE, NOT_BUILT, StudioFiles, StudioHeaders

SCRIPT = '\n\t{\n\t\t__sveltekit_x = { base: "/studio" };\n\t\tkit.start(app, element);\n\t}\n'
PAGE = (
    "<!doctype html><html><head><title>Faraday Compute</title>"
    '<link rel="icon" href="/studio/faraday-logo.svg" type="image/svg+xml" />'
    '<link rel="modulepreload" href="/studio/_app/immutable/entry/start.abc.js">'
    '<script src="/studio/_app/immutable/entry/start.abc.js"></script>'
    f'</head><body><div class="contents"><script>{SCRIPT}</script></div></body></html>'
)
POLICY_REST = [
    "default-src 'self'",
    "style-src 'self'",
    "connect-src 'self'",
    "img-src 'self' data:",
    "object-src 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
]


def sha256_source(script: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"


def build(directory: Path, page: str | bytes = PAGE) -> Path:
    immutable = directory / "_app" / "immutable" / "entry"
    immutable.mkdir(parents=True)
    (immutable / "start.abc.js").write_text("export function start() {}")
    (directory / "_app" / "version.json").write_text('{"version":"1"}')
    (directory / "faraday-logo.svg").write_text('<svg aria-label="Faraday"></svg>')
    page_path = directory / "200.html"
    page_path.write_bytes(page if isinstance(page, bytes) else page.encode())
    return directory


def studio_client(directory: Path) -> TestClient:
    """Mount Studio with the same header middleware the operator API applies."""
    studio = StudioFiles(directory)
    api = FastAPI()

    api.add_middleware(StudioHeaders, studio=studio)
    api.mount("/studio", studio)
    return TestClient(api, follow_redirects=False)


def directives(response) -> dict[str, str]:
    policy = response.headers["content-security-policy"]
    return {part.split(" ", 1)[0]: part for part in policy.split("; ")}


def test_extensionless_paths_fall_back_to_the_spa_page(tmp_path):
    with studio_client(build(tmp_path / "studio")) as client:
        for path in ["/studio/", "/studio/training", "/studio/training/", "/studio/a/b"]:
            response = client.get(path)
            assert response.status_code == 200, path
            assert response.content == PAGE.encode()
            assert response.headers["content-type"].startswith("text/html")
            assert response.headers["cache-control"] == "no-cache"
        assert client.head("/studio/training").status_code == 200


def test_csp_allows_exactly_the_inline_startup_script(tmp_path):
    with studio_client(build(tmp_path / "studio")) as client:
        found = directives(client.get("/studio/"))
        assert found["script-src"] == f"script-src 'self' {sha256_source(SCRIPT)}"
        assert sorted(found.values()) == sorted([found["script-src"], *POLICY_REST])
        assert found["style-src"] == "style-src 'self'"
        policy = client.get("/studio/").headers["content-security-policy"]
        assert policy.count("'sha256-") == 1


def test_csp_hashes_inline_script_after_newline_normalization(tmp_path):
    page = PAGE.replace(SCRIPT, "\r\n{ a(); }\r b();\r\n").encode()
    with studio_client(build(tmp_path / "studio", page)) as client:
        response = client.get("/studio/")
        assert response.content == page
        assert directives(response)["script-src"] == (
            f"script-src 'self' {sha256_source(chr(10) + '{ a(); }' + chr(10) + ' b();' + chr(10))}"
        )


def test_page_without_inline_script_keeps_the_base_policy(tmp_path):
    page = '<html><script src="/studio/_app/immutable/entry/start.abc.js"></script></html>'
    with studio_client(build(tmp_path / "studio", page)) as client:
        assert directives(client.get("/studio/"))["script-src"] == "script-src 'self'"


def test_served_page_is_the_startup_snapshot_matching_its_csp(tmp_path):
    directory = build(tmp_path / "studio")
    with studio_client(directory) as client:
        (directory / "200.html").write_text(PAGE.replace(SCRIPT, "alert(1)"))
        for path in ["/studio/", "/studio/training", "/studio/200.html"]:
            response = client.get(path)
            assert response.content == PAGE.encode()
            assert sha256_source(SCRIPT) in directives(response)["script-src"]
            assert sha256_source("alert(1)") not in response.headers["content-security-policy"]


def test_immutable_assets_are_cached_and_everything_else_revalidates(tmp_path):
    with studio_client(build(tmp_path / "studio")) as client:
        asset = client.get("/studio/_app/immutable/entry/start.abc.js")
        assert asset.status_code == 200 and "start" in asset.text
        assert asset.headers["cache-control"] == IMMUTABLE
        missing = client.get("/studio/_app/immutable/x.js")
        assert missing.status_code == 404 and missing.headers["cache-control"] == "no-cache"
        assert client.get("/studio/_app/immutable/entry").status_code == 404
        assert client.get("/studio/_app/other").status_code == 404
        assert client.get("/studio/_app").status_code == 404
        assert client.get("/studio/missing.css").status_code == 404
        assert client.get("/studio/missing.js").status_code == 404
        for path in ["/studio/_app/version.json", "/studio/faraday-logo.svg"]:
            response = client.get(path)
            assert response.status_code == 200, path
            assert response.headers["cache-control"] == "no-cache"


def test_index_redirects_and_other_methods_are_rejected(tmp_path):
    with studio_client(build(tmp_path / "studio")) as client:
        redirect = client.get("/studio/index.html")
        assert redirect.is_redirect
        assert redirect.headers["location"] == "http://testserver/studio/"
        assert redirect.headers["cache-control"] == "no-cache"
        chat = client.get("/studio/chat.html")
        assert chat.is_redirect
        assert chat.headers["location"] == "http://testserver/studio/chat"
        proxied = TestClient(client.app, root_path="/proxy", follow_redirects=False)
        location = proxied.get("/proxy/studio/index.html").headers["location"]
        assert location == "http://testserver/proxy/studio/"
        assert client.post("/studio/").status_code == 405
        assert client.post("/studio/training").status_code == 405


def test_path_traversal_never_leaves_the_studio_directory(tmp_path):
    build(tmp_path / "studio")
    (tmp_path / "private.txt").write_text("must-not-be-served")
    (tmp_path / "private").write_text("must-not-be-served")
    with studio_client(tmp_path / "studio") as client:
        for path in [
            "/studio/%2e%2e/private.txt",
            "/studio/%2e%2e/private",
            "/studio/_app/%2e%2e/%2e%2e/private",
        ]:
            response = client.get(path)
            assert response.status_code == 404, path
            assert "must-not-be-served" not in response.text


@pytest.mark.parametrize("variant", ["missing", "empty"])
def test_unbuilt_studio_answers_503_while_the_api_works(settings, tmp_path, monkeypatch, variant):
    directory = tmp_path / "studio"
    if variant == "empty":
        directory.mkdir()
        (directory / "faraday-logo.svg").write_text("<svg></svg>")
    monkeypatch.setattr(api_module, "STUDIO_DIRECTORY", directory)
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings)) as client:
        for path in ["/studio/", "/studio/faraday-logo.svg", "/studio/_app/immutable/x.js"]:
            response = client.get(path)
            assert response.status_code == 503, path
            assert response.text == NOT_BUILT
            assert response.headers["cache-control"] == "no-cache"
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/v1/session", headers=headers).status_code == 200


def test_operator_app_serves_the_configured_build(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(api_module, "STUDIO_DIRECTORY", build(tmp_path / "studio"))
    with TestClient(create_app(settings)) as client:
        page = client.get("/studio/training")
        assert page.status_code == 200 and page.content == PAGE.encode()
        assert page.headers["referrer-policy"] == "no-referrer"
        assert page.headers["x-content-type-options"] == "nosniff"
        assert sha256_source(SCRIPT) in directives(page)["script-src"]
        src = re.search(r'href="(/studio/_app/immutable/[^"]+)"', page.text).group(1)
        assert client.get(src).headers["cache-control"] == IMMUTABLE


@pytest.mark.parametrize("command", ["serve", "studio"])
def test_serve_warns_when_studio_is_not_built_and_still_starts(tmp_path, monkeypatch, command):
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setenv("FARADAY_API_TOKEN", "t" * 40)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli_module, "STUDIO_DIRECTORY", tmp_path / "missing")
    result = CliRunner().invoke(app, [command])
    assert result.exit_code == 0, result.output
    assert NOT_BUILT in result.stderr and "API still starts" in result.stderr
    assert calls and calls[0][0] == ("faraday_compute.api:create_app",)

    calls.clear()
    monkeypatch.setattr(cli_module, "STUDIO_DIRECTORY", build(tmp_path / "studio"))
    result = CliRunner().invoke(app, [command])
    assert result.exit_code == 0, result.output
    assert NOT_BUILT not in result.output and len(calls) == 1


def test_headers_preserve_stream_chunks_cookie_headers_and_rejections(settings, tmp_path):
    import asyncio

    from starlette.datastructures import Headers

    sent = []

    async def send(message):
        sent.append(message)

    async def app(scope, receive, send):
        assert scope["type"] == "http"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream; charset=utf-8"),
                    (b"cache-control", b"public"),
                    (b"set-cookie", b"a=1"),
                    (b"set-cookie", b"b=1"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"a", "more_body": True})
        assert len(sent) == 2
        await send({"type": "http.response.body", "body": b"b"})

    handler = StudioHeaders(app, StudioFiles(tmp_path))
    asyncio.run(handler({"type": "http", "path": "/v1/chat/completions"}, None, send))
    headers = Headers(scope=sent[0])
    assert headers.getlist("cache-control") == ["no-store, no-transform"]
    assert headers.getlist("set-cookie") == ["a=1", "b=1"]
    assert [x["body"] for x in sent[1:]] == [b"a", b"b"]

    with TestClient(create_app(settings)) as client:
        for route in ("predict", "predict-batch", "predict-student"):
            response = client.post("/v1/operator/inference-study/" + route, content=b" " * 65_537)
            assert response.status_code == 413
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["cache-control"] == "no-store"


def test_webassembly_only_allowed_for_dedicated_media_workers(tmp_path):
    (tmp_path / "200.html").write_text(PAGE)
    files = StudioFiles(tmp_path)
    for path in ("/media/v1/ocr-worker.js", "/media/v1/speech-worker.js"):
        policy = files.headers(path, 200)["Content-Security-Policy"]
        assert "'wasm-unsafe-eval'" in policy and "'unsafe-eval'" not in policy
        assert "connect-src 'self' blob:" in policy
    for path in ("/data", "/200.html", "/media/v1/pdf.worker.mjs", "/media/v1/index.js"):
        assert "wasm" not in files.headers(path, 200)["Content-Security-Policy"]
