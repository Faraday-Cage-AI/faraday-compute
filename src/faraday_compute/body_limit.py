"""Shared request size limits for the operator and model workers."""

from starlette.responses import JSONResponse


class InferenceBodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope.get("method") not in {"POST", "PATCH"}
            or not (
                scope.get("path") in {"/v1/chat/completions", "/invocations"}
                or scope.get("path", "").startswith("/v1/inference/")
                or scope.get("path", "").startswith("/v1/local-lora")
                or scope.get("path", "").startswith("/v1/operator/inference-study/predict")
                or scope.get("path", "").startswith("/v1/environments/")
                or scope.get("path", "").startswith("/v1/traces")
                or scope.get("path", "").startswith("/v1/trace-credentials")
                or scope.get("path") == "/v1/trace-outcomes"
                or scope.get("path", "").startswith("/v1/training-drafts")
                or scope.get("path", "").startswith("/v1/improvements")
                or scope.get("path", "").startswith("/v1/workspaces")
                or scope.get("path", "").startswith("/v1/data/synthetic-examples")
            )
        ):
            return await self.app(scope, receive, send)
        body = bytearray()
        limit = (
            65_536
            if scope.get("path", "").startswith(
                (
                    "/v1/local-lora",
                    "/v1/trace",
                    "/v1/training-drafts",
                    "/v1/improvements",
                    "/v1/workspaces",
                    "/v1/data/synthetic-examples",
                    "/v1/operator/inference-study/predict",
                    "/v1/inference/credentials",
                    "/v1/inference/setups",
                    "/v1/inference/aliases",
                )
            )
            else 2_097_152
        )
        if scope.get("path") == "/v1/trace-outcomes":
            limit = 16_384
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > limit:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": f"Shorten the request; maximum body size is {limit} bytes."},
                    headers={"Cache-Control": "no-store"},
                )
                return await response(scope, receive, send)
            if not message.get("more_body", False):
                break
        delivered = False

        async def limited_receive():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        return await self.app(scope, limited_receive, send)
