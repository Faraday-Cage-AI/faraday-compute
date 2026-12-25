"""SageMaker's HTTP contract for one verified, bounded GPU candidate.

Per Datta, Compute build chat, 11 December 2026: run actual cloud inference with
private model workers and track the result. This worker does not provision AWS
resources or promote a model. The operator owns admission, evaluation and cleanup.
"""

import argparse
import json
import os
import re
import sys
import threading
import time
from pathlib import Path


def application(runtime):
    """Authentication is the SageMaker Runtime IAM boundary, not a public web app."""
    from fastapi import FastAPI, HTTPException
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse
    from pydantic import Field

    from .body_limit import InferenceBodyLimit
    from .inference_capacity import MAX_BATCH_SIZE
    from .models import StrictModel
    from .trained_serving import ServingRequest

    class EvaluationCase(StrictModel):
        id: str = Field(pattern=r"^[a-f0-9]{32}$")
        request: ServingRequest

    class EvaluationBatch(StrictModel):
        cases: list[EvaluationCase] = Field(min_length=2, max_length=MAX_BATCH_SIZE)
        reuse_prefix: bool = Field(default=False, strict=True)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(InferenceBodyLimit)

    @app.middleware("http")
    async def private_headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(RequestValidationError)
    def invalid_request(_, exc):
        return JSONResponse(status_code=422, content={"detail": "Invalid candidate request"})

    @app.get("/ping")
    def ping():
        runtime._available()
        return {"status": "ok"}

    @app.post("/invocations")
    def invoke(body: ServingRequest | EvaluationBatch):
        try:
            if isinstance(body, EvaluationBatch):
                if len({item.id for item in body.cases}) != len(body.cases):
                    raise HTTPException(422, "Duplicate evaluation case")
                results = runtime.evaluate_batch(
                    [item.request for item in body.cases], reuse_prefix=body.reuse_prefix
                )
                return {
                    "results": [
                        {"id": item.id, "response": result}
                        for item, result in zip(body.cases, results, strict=True)
                    ]
                }
            return runtime.complete(body)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "Candidate generation failed") from None

    return app


def load_runtime(root: Path):
    started = time.monotonic()
    from .connectors import strict_json
    from .model_snapshot import read_file
    from .trained_serving import ServingLimits, TrainedModel
    from .training_artifact import TrainingBinding

    # The digest comes from the reviewed deployment, independently of the archive.
    # Never trust a replacement archive to select its own expected identity.
    digest = os.environ.get("FARADAY_ARTIFACT_SHA256", "")
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Set the reviewed artifact SHA-256 before serving")
    raw = os.environ.get("FARADAY_SERVING_LIMITS", "")
    if len(raw) > 8192:
        raise ValueError("Serving limits exceed their byte limit")
    limits = ServingLimits.model_validate(strict_json(raw))
    if limits.expires_at <= time.time() or limits.expires_at > time.time() + 86400:
        raise ValueError("Use an unexpired serving lease of at most one day")
    if limits.generation_timeout_seconds > 25:
        raise ValueError("SageMaker candidates allow at most 25 seconds for generation")
    base = os.environ.get("FARADAY_EVALUATION_BASE_SHA256")
    if base is None:
        manifest = strict_json(read_file(root / "run/training-artifact.json").decode())
        if manifest.get("sha256") != digest:
            raise ValueError("The archive does not match the reviewed artifact")
        binding = TrainingBinding.model_validate(manifest["binding"])
    elif base != digest:
        raise ValueError("The base model does not match the reviewed snapshot")

    import torch

    if not torch.cuda.is_available() or torch.cuda.device_count() != limits.gpu_count:
        if limits.gpu_count == 1:
            raise RuntimeError("This deployment requires exactly one CUDA GPU")
        raise RuntimeError("CUDA device count differs from the signed placement")
    runtime = (
        TrainedModel.from_base(root, digest, limits)
        if base is not None
        else TrainedModel(root / "run", binding, digest, limits)
    )
    if runtime.model.device.type != "cuda":
        raise RuntimeError("The model was not loaded on the GPU")
    runtime.runtime_load_ms = round((time.monotonic() - started) * 1000)
    return runtime


def main():
    parser = argparse.ArgumentParser(description="Serve a reviewed artifact on SageMaker")
    parser.add_argument("command", choices=["serve"])
    parser.parse_args()
    # Install before importing torch, FastAPI or starting any threads. Every model
    # subprocess inherits this restriction; no AWS SDK or credentials are needed.
    from .isolated_worker import reject_aws_credentials
    from .worker_cache import prepare_worker_cache
    from .worker_egress import lock_egress

    reject_aws_credentials()
    prepare_worker_cache()
    proof = lock_egress()
    print(json.dumps({"worker_socket_restriction": proof}), file=sys.stderr, flush=True)
    runtime = load_runtime(Path("/opt/ml/model"))
    import uvicorn

    print(
        json.dumps(
            {
                "gpu_inference_ready": True,
                "gpu_count": runtime.limits.gpu_count,
                "precision": runtime.limits.serving_precision,
                "runtime_load_ms": runtime.runtime_load_ms,
                "weights_load_ms": runtime.weights_load_ms,
                "gpu": runtime.torch.cuda.get_device_name(0),
                "artifact_sha256": runtime.artifact["sha256"],
                "model_sha256": runtime.artifact["model"]["sha256"],
                "device": str(runtime.model.device),
                "expires_at": runtime.limits.expires_at,
                "max_requests": runtime.limits.max_requests,
            }
        ),
        flush=True,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            application(runtime),
            host="0.0.0.0",
            port=8080,
            access_log=False,
            timeout_graceful_shutdown=28,
        )
    )

    def expire():
        time.sleep(max(0, runtime.limits.expires_at - time.time()))
        server.should_exit = True

    threading.Thread(target=expire, daemon=True).start()
    try:
        server.run()
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
