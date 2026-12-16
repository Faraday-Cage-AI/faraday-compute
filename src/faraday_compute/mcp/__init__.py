"""Optional stdio bridge to one Faraday Compute operator workspace."""


def main():
    import asyncio

    try:
        from .server import serve
    except ModuleNotFoundError as exc:
        if exc.name not in {"mcp", "httpx"}:
            raise
        raise SystemExit("Install faraday-compute[mcp] to use faraday-mcp.") from None
    asyncio.run(serve())
