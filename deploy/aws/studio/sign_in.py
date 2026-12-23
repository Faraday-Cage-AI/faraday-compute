"""One company sign-in check on an isolated, non-provisioning Studio copy."""

import hashlib
import re
import sys
from pathlib import Path


def fingerprint(package: Path) -> str:
    """Bind the check to the actual operator sources, Studio bytes and probe."""
    if not (package / "api.py").is_file() or not (package / "studio" / "200.html").is_file():
        raise ValueError("Expected a packaged Studio operator")
    digest = hashlib.sha256(Path(__file__).read_bytes())

    def visit(folder):
        for path in sorted(folder.iterdir()):
            if path.is_symlink():
                raise ValueError("Expected regular package files")
            if path.is_dir():
                if path.name != "__pycache__":
                    visit(path)
            elif path.suffix == ".py" or path.is_relative_to(package / "studio"):
                digest.update(path.relative_to(package).as_posix().encode() + b"\0")
                with path.open("rb") as data:
                    digest.update(hashlib.file_digest(data, "sha256").digest())

    visit(package)
    return digest.hexdigest()


def sign_in_app(settings, release):
    from fastapi import Request
    from fastapi.responses import JSONResponse, Response

    from faraday_compute.api import create_app

    if not settings.database_url or not settings.access_team or not settings.access_emails:
        raise ValueError("Expected PostgreSQL and company sign-in")
    # Reuse the real session route, membership lookup and guarded canary lifespan.
    # Even the other three loopback canary routes must stay behind this filter.
    app = create_app(settings, _read_only_canary=True)
    allowed = {email.lower() for email in settings.access_emails}

    @app.middleware("http")
    async def only_session(request: Request, call_next):
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        if (
            request.method != "GET"
            or request.scope["raw_path"] != b"/v1/session"
            or "https://" + request.headers.get("host", "") != settings.studio_origin
            or not re.fullmatch(rb"probe=[0-9a-f]{32}", request.scope["query_string"])
        ):
            return Response(status_code=404, headers=headers)
        if "authorization" in request.headers or "x-faraday-member" in request.headers:
            return Response(status_code=403, headers=headers)
        result = await call_next(request)
        if result.status_code != 200:
            return Response(status_code=result.status_code, headers=headers)
        principal = request.state.principal
        if (
            result.headers.get("X-Faraday-Canary") != "read-only"
            or principal.get("method") != "cloudflare_access"
            or getattr(request.state, "workspace_role", None) not in {"admin", "operator"}
            or principal.get("email") not in allowed
        ):
            return Response(status_code=403, headers=headers)
        # Discard the session body. Never echo the operator, tenant or assertion.
        return JSONResponse(
            {
                "check": "studio-company-sign-in/v1",
                "release": release,
                "probe": request.query_params["probe"],
            },
            headers=headers,
        )

    return app


def main():
    import faraday_compute

    release = fingerprint(Path(faraday_compute.__file__).parent)
    if sys.argv[1:] == ["--fingerprint"]:
        print(release)
    elif sys.argv[1:] == ["--serve"]:
        import uvicorn

        from faraday_compute.config import Settings

        uvicorn.run(
            sign_in_app(Settings.from_env(), release),
            host="127.0.0.1",
            port=8080,
            access_log=False,
            log_level="critical",
            ws="none",
            proxy_headers=False,
        )
    else:
        sys.exit("Use --fingerprint or --serve")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Studio sign-in check failed. Verify the isolated operator configuration.")
