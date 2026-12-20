"""Opt-in extraction through the official MCP client and a disposable loopback operator."""

import asyncio
import os
import shutil
import sys

import pytest
from mcp import Client, StdioServerParameters
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.mcp import media


def test_labeled_media_in_stdio(settings, tmp_path):
    directory = (tmp_path / "approved").resolve()
    directory.mkdir()
    for i in range(5):
        (directory / f"canary{i}.txt").write_text(f"  Route ticket {i}.\n")
    manifest = directory / "media.csv"
    answers = "".join(f"canary{i}.txt,case-{i},repair\n" for i in range(5))
    approved = {"approve_local_extraction": True}

    def client(**extra):
        return Client(
            StdioServerParameters(
                command=sys.executable,
                args=["-m", "faraday_compute.mcp"],
                env={
                    "FARADAY_API_TOKEN": settings.token,
                    "FARADAY_URL": str(api.base_url),
                    "FARADAY_MCP_MEDIA_DIR": str(directory),
                    "FARADAY_CLOUD_ONLY": "1",
                    **extra,
                },
            )
        )

    async def exercise():
        async with stdio(api, settings) as c:
            assert "preview_media" not in {t.name for t in (await c.list_tools()).tools}
            await refused(c, "preview_media", **approved)
        async with client() as c:
            assert "preview_media" in (await tool(c, "capabilities"))["workflows"]["prepare"]
            manifest.write_text(
                "file,group,answer\n"
                + answers
                + "canary0.txt,case-0,repair\ncanary1.txt,case-1,null\ncanary2.txt,case-2,sales\n"
            )
            await refused(c, "preview_media", approve_local_extraction=False)
            await refused(c, "preview_media", evidence_kind="synthetic", **approved)
            await refused(c, "preview_media", path="canary.txt", **approved)
            p = await tool(c, "preview_media", **approved)
            assert "canary" not in str(p)
            assert p["evidence_kind"] == "customer"
            assert p["recommendation"]["method"] == "sft"
            assert p["excluded_records"] == {
                "duplicate": [6],
                "incomplete": [7],
                "conflicting": [3, 8],
            }
            assert p["local_extractions"] == {"text": 7}
            assert p["count"] == p["groups"] == 4
            assert p["rows"][0]["prompt"] == "Route ticket 0."
            check = await tool(c, "review_data", preview_id=p["preview_id"], offset=2)
            assert check["rows"] == p["rows"][2:]
            for content in (
                "file,group,answer,answer\n" + answers,
                "file,group,answer\n" + answers + "canary0.txt,other,canary@example.org\n",
                "file,group,answer\n" + answers * 13,
                "file,group,answer\n" + answers.replace("repair", "n/a"),
            ):
                manifest.write_text(content)
                await refused(c, "preview_media", **approved)
        async with client(FARADAY_MCP_MEDIA_KIND="synthetic") as c:
            pairs = answers.replace(",repair\n", ",repair,sales\n")
            manifest.write_text("file,group,answer,rejected\n" + pairs.replace("sales", "", 1))
            p = await tool(c, "preview_media", **approved)
            assert p["evidence_kind"] == "synthetic"
            assert p["recommendation"]["method"] == "dpo"
            assert p["count"] == 4 and p["excluded_records"]["incomplete"] == [1]
            assert all(r["rejected"] == "sales" for r in p["rows"])
            manifest.write_text("file,group,answer,rejected\n" + pairs.replace("sales", "repair"))
            await refused(c, "preview_media", **approved)
            (directory / "canary0.txt").write_text("canary@example.org")
            manifest.write_text("file,group,answer,rejected\n" + pairs)
            await refused(c, "preview_media", **approved)

    with operator(settings) as api:
        asyncio.run(exercise())


def test_reads_stay_in_approved_directory(tmp_path, monkeypatch):
    folder = (tmp_path / "files").resolve()
    folder.mkdir()
    outside = tmp_path / "canary.txt"
    outside.write_text("private")
    (folder / "link.txt").symlink_to(outside)
    (folder / "media.csv").symlink_to(outside)
    (folder / "shared.txt").hardlink_to(outside)
    (folder / "large.txt").write_bytes(b"x" * 101)
    os.mkfifo(folder / "pipe.txt")
    monkeypatch.setenv("FARADAY_MCP_MEDIA_DIR", str(folder))
    with media._directory() as fd:
        for name in (
            "../canary.txt",
            str(outside),
            "sub/a.txt",
            "a\\b.txt",
            "link.txt",
            "shared.txt",
            "media.csv",
            "pipe.txt",
            "large.txt",
        ):
            with pytest.raises((OSError, ValueError)):
                media._read(fd, name, 100)
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    monkeypatch.setenv("FARADAY_MCP_MEDIA_DIR", str(alias))
    with pytest.raises(OSError), media._directory():
        pass


def test_decoder_rejects_excess_output_without_truncating():
    async def exercise():
        cmd = (sys.executable, "-I", "-c", "print('x' * 1_000_000)")
        with pytest.raises(ValueError):
            await media._run(cmd, b"fixture", 16)

    asyncio.run(exercise())


def test_speech_without_optional_packages_reports_host_setup():
    # Disable site packages even when the developer already installed the speech extra.
    command = (sys.executable, "-I", "-S", "-c", media.TRANSCRIBE)
    with pytest.raises(media.Problem, match="mcp and speech extras"):
        asyncio.run(media._run(command, b"", setup_errors=media.SPEECH_ERRORS))


def test_offline_model_failure_is_only_translated_for_speech(monkeypatch):
    run = media._run
    failure = "import sys; print('private', file=sys.stderr); sys.exit(72)"

    async def fake_pcm(command, raw, *args, **kwargs):
        if command[0] == "ffmpeg":
            return b"audio"
        return await run(command, raw, *args, **kwargs)

    monkeypatch.setattr(media, "_run", fake_pcm)
    monkeypatch.setattr(media, "TRANSCRIBE", failure)
    with pytest.raises(media.Problem, match="offline tiny.en") as error:
        asyncio.run(media._extract(".mp4", b"clip"))
    assert "private" not in str(error.value)
    with pytest.raises(ValueError):
        asyncio.run(run((sys.executable, "-I", "-c", failure), b""))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="optional local image decoder")
def test_large_tiff_is_one_frame_and_paths_never_reach_ocr(monkeypatch):
    run = media._run
    image = b"P5\n200 200\n255\n" + bytes(range(250)) * 160

    async def decode(command, raw, limit=16_000):
        if command[0] == "tesseract":
            assert raw == image
            return b"Example"
        return await run(command, raw, limit)

    async def exercise():
        pack = (
            "ffmpeg -v error -i pipe:0 -c:v tiff -compression_algo raw -f image2pipe pipe:1"
        ).split()
        tiff = await run(pack, image, 65536)
        assert len(tiff) > 32768
        monkeypatch.setattr(media, "_run", decode)
        assert await media._extract(".tiff", tiff) == ("ocr", "Example")
        with pytest.raises(ValueError):
            await media._extract(".png", b"/tmp/canary.txt\n")

    asyncio.run(exercise())


def test_pdf_reads_scanned_bodies_alongside_native_text(monkeypatch):
    async def decode(command, raw, *args):
        if command[0] == "tesseract":
            assert raw == b"P5\npixels"
            return b"Request\nPlease send a quote."
        assert raw == b"document"
        if command[0] == "pdftotext":
            return b"Page one\fRequest\f"
        if command[0] == "pdfimages":
            return b"page num type\n   2  0 image 500\n"
        assert command[:5] == ("pdftoppm", "-f", "2", "-l", "2")
        return b"P5\npixels"

    monkeypatch.setattr(media, "_run", decode)
    assert asyncio.run(media._pdf(b"document")) == "Page one\nRequest\nPlease send a quote."
