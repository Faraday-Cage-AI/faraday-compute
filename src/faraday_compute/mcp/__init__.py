"""Optional stdio bridge to one Faraday Compute operator workspace."""


def main():
    import asyncio
    import os

    if "FARADAY_MCP_LAMBDA_ARN" in os.environ:
        from .lambda_transport import main as relay

        return relay()

    try:
        from .server import serve
    except ModuleNotFoundError as exc:
        if exc.name not in {"mcp", "httpx", "asyncssh"}:
            raise
        raise SystemExit("Install faraday-compute[mcp] to use faraday-mcp.") from None
    asyncio.run(serve())
