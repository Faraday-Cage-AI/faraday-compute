"""Serve the built Studio single-page app with a CSP that matches its startup script."""

import base64
import hashlib
import os
from html.parser import HTMLParser
from pathlib import Path

from starlette.datastructures import URL, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

STUDIO_DIRECTORY = Path(__file__).parent / "studio"
NOT_BUILT = "Studio is not built. Run `make studio`."
IMMUTABLE = "public, max-age=31536000, immutable"
# Pre-SvelteKit page files, redirected to their routes so old links and bookmarks keep working.
LEGACY_PAGES = {"index.html": "", "chat.html": "chat"}
POLICY = (
    "default-src 'self'; script-src {scripts}; style-src 'self'; "
    "connect-src 'self'; img-src 'self' data:; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)


def studio_built(directory: Path) -> bool:
    return (directory / "200.html").is_file()


class _InlineScripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[str] = []
        self._current: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and not any(name == "src" for name, _ in attrs):
            self._current = []

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._current.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._current is not None:
            self.scripts.append("".join(self._current))
            self._current = None


def _script_hashes(page: bytes) -> list[str]:
    # Browsers hash inline scripts after the parser has normalized newlines to LF.
    text = page.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    parser = _InlineScripts()
    parser.feed(text)
    parser.close()
    return [
        "'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"
        for script in parser.scripts
    ]


MEDIA_WORKERS = {"/media/v1/ocr-worker.js", "/media/v1/speech-worker.js"}
MEDIA_POLICY = (
    "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; "
    "connect-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'"
)


class StudioFiles(StaticFiles):
    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, check_dir=False)
        # A missing build answers 503 per request instead of failing app startup.
        self.config_checked = True
        # The fallback page is served from this startup snapshot, never re-read from disk, so
        # a rebuild cannot serve an inline script that the hashed CSP does not allow.
        self.page = (directory / "200.html").read_bytes() if studio_built(directory) else None
        hashes = _script_hashes(self.page) if self.page is not None else []
        self.csp = POLICY.format(scripts=" ".join(["'self'", *hashes]))

    def headers(self, path: str, status_code: int) -> dict[str, str]:
        """Return Cache-Control and CSP for a request path relative to the mount."""
        path = os.path.normpath("/" + path.lstrip("/")).replace(os.sep, "/")
        immutable = (
            self.page is not None
            and path.startswith("/_app/immutable/")
            and status_code in (200, 206, 304)
        )
        return {
            "Cache-Control": IMMUTABLE if immutable else "no-cache",
            "Content-Security-Policy": MEDIA_POLICY if path in MEDIA_WORKERS else self.csp,
        }

    async def get_response(self, path: str, scope: Scope) -> Response:
        if self.page is None:
            return PlainTextResponse(NOT_BUILT, status_code=503)
        if scope["method"] not in ("GET", "HEAD"):
            raise HTTPException(status_code=405, headers={"Allow": "GET, HEAD"})
        first = path.split(os.sep)[0]
        if first == ".." or os.path.isabs(path):
            raise HTTPException(status_code=404)
        if path in LEGACY_PAGES:
            url = URL(scope=scope)
            target = url.path.removesuffix(path) + LEGACY_PAGES[path]
            return RedirectResponse(url.replace(path=target))
        if path not in (".", "200.html"):
            try:
                return await super().get_response(path, scope)
            except HTTPException as error:
                if error.status_code != 404 or first == "_app" or os.path.splitext(path)[1]:
                    raise
        return Response(self.page, media_type="text/html")


class StudioHeaders:
    """Set headers at response start without a task and stream bridge per request."""

    def __init__(self, app: ASGIApp, studio: StudioFiles):
        self.app = app
        self.studio = studio

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]

        async def start(message: Message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if path.startswith("/v1/"):
                    events = headers.get("Content-Type", "").startswith("text/event-stream")
                    headers["Cache-Control"] = "no-store, no-transform" if events else "no-store"
                elif path.startswith("/studio"):
                    headers.update(
                        self.studio.headers(path.removeprefix("/studio"), message["status"])
                    )
                    headers["Referrer-Policy"] = "no-referrer"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        return await self.app(scope, receive, start)
