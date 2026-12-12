import hashlib
import os
import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.studio_assets import StudioFiles


def test_every_bundled_asset_uses_its_content_version(settings):
    with TestClient(create_app(settings)) as client:
        page = client.get("/studio/")
        references = re.findall(r'(?:src|href)="\./([^"?]+)\?v=([a-f0-9]{16})"', page.text)
        assert {name for name, _ in references} == {
            "studio.css",
            "console.css",
            "console-lists.js",
            "studio.js",
            "studio-session.js",
            "inference.js",
            "inference-budget.js",
            "inference-access.js",
            "inference-code.js",
            "inference-stream.js",
            "inference-setup.js",
            "inference-aliases.js",
            "inference-catalog.js",
            "environments.js",
            "workflow-costs.js",
            "workflow-evaluations.js",
            "workflow-comparisons.js",
            "environment-workflow.js",
            "traces.js",
            "trace-live.js",
            "trace-links.js",
            "trace-otel.js",
            "trace-otel-node.js",
            "trace-outcomes.js",
            "trace-credentials.js",
            "training-drafts.js",
            "training-records.js",
            "managed-runs.js",
            "managed-metrics.js",
            "managed-run-form.js",
            "model-inventory.js",
            "api-examples.js",
            "faraday-logo.svg",
        }
        for name, digest in references:
            response = client.get(f"/studio/{name}?v={digest}")
            assert response.status_code == 200
            assert hashlib.sha256(response.content).hexdigest().startswith(digest)
        assert page.text == client.get("/studio/index.html").text
        assert client.post("/studio/").status_code == 405


def test_chat_does_not_load_operator_scripts(settings):
    with TestClient(create_app(settings)) as client:
        page = client.get("/studio/chat.html")
        assert (
            page.status_code == 200
            and "script-src 'self'" in page.headers["content-security-policy"]
        )
        references = re.findall(r'(?:src|href)="\./([^"?]+)\?v=([a-f0-9]{16})"', page.text)
        assert {name for name, _ in references} == {"chat.js", "chat.css", "faraday-logo.svg"}
        for name, digest in references:
            data = client.get("/studio/" + name).content
            assert hashlib.sha256(data).hexdigest().startswith(digest)


def test_upgrade_changes_asset_url_even_when_file_size_and_timestamp_match(tmp_path):
    (tmp_path / "index.html").write_text('<script src="./studio.js?v=4"></script>')
    script = tmp_path / "studio.js"
    script.write_text('console.log("old")')
    stat = script.stat()

    def client():
        api = FastAPI()
        api.mount("/studio", StudioFiles(tmp_path))
        return TestClient(api)

    with client() as before:
        old = before.get("/studio/")
        old_script = before.get("/studio/studio.js")
    script.write_text('console.log("new")')
    os.utime(script, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with client() as after:
        new = after.get("/studio/", headers={"If-None-Match": old_script.headers["etag"]})
        assert new.status_code == 200
        assert new.text != old.text
        assert (tmp_path / "index.html").read_text().endswith('?v=4"></script>')
        assert "etag" not in new.headers


def test_versioning_preserves_static_path_protection_and_external_links(tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    (public / "index.html").write_text('<a href="https://example.com">Docs</a>')
    (tmp_path / "private.txt").write_text("must-not-be-served")
    api = FastAPI()
    api.mount("/studio", StudioFiles(Path(public)))
    with TestClient(api) as client:
        assert 'href="https://example.com"' in client.get("/studio/").text
        assert client.get("/studio/%2e%2e/private.txt").status_code == 404
