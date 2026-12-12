"""Serve a verified training artifact for bounded candidate evaluation.

This is the portable Transformers worker, not a production release decision. The
managed controller owns placement, spend reservations, publication and cleanup.
"""

import argparse
import hmac
import os
import threading
import time
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator

from .chat_contract import ChatRequest
from .inference_api import InferenceBodyLimit
from .learning_models import Name
from .model_snapshot import plain_path
from .models import StrictModel
from .training_artifact import TrainingBinding, verify


class ServingLimits(StrictModel):
    model: Name
    expires_at: int = Field(strict=True, gt=0)
    max_requests: int = Field(default=100, strict=True, ge=1, le=10000)
    max_input_tokens: int = Field(default=4096, strict=True, ge=1, le=131072)
    max_output_tokens: int = Field(default=256, strict=True, ge=1, le=8192)
    generation_timeout_seconds: int = Field(default=30, strict=True, ge=1, le=120)
    enable_thinking: bool | None = None


class ServingRequest(ChatRequest):
    # The qualification worker is deterministic. Do not silently ignore an
    # unsupported sampling, streaming or native-tool request.
    temperature: Literal[0] = 0

    @model_validator(mode="after")
    def text_only(self):
        if (
            self.stream
            or self.tools
            or any(m.tool_calls or m.role == "tool" for m in self.messages)
        ):
            raise ValueError("This candidate worker accepts non-streaming text requests")
        return self


class TrainedModel:
    def __init__(
        self, directory: Path, binding: TrainingBinding, digest: str, limits: ServingLimits
    ):
        self.limits = limits
        self.lock = threading.Lock()
        self.used = 0
        self.lease_deadline = time.monotonic() + max(0, limits.expires_at - time.time())
        self._available()
        self.artifact = verify(directory, binding, digest)
        if self.artifact["kind"] != "causal-lm":
            raise ValueError("A reward model cannot serve chat completions")
        for key, value in {
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "DO_NOT_TRACK": "1",
        }.items():
            os.environ[key] = value
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.torch = torch
        weights = plain_path(directory) / "merged"
        self.tokenizer = AutoTokenizer.from_pretrained(
            weights, local_files_only=True, trust_remote_code=False
        )
        self.model = AutoModelForCausalLM.from_pretrained(
            weights,
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            use_kernels=False,
            attn_implementation="eager",
            dtype=torch.bfloat16
            if torch.cuda.is_available() and torch.cuda.is_bf16_supported()
            else torch.float32,
        )
        if torch.cuda.is_available():
            self.model = self.model.to("cuda")
        self.model.eval()
        # Detect an ordinary file change during loading. The controller must mount
        # this verified snapshot read-only; the worker never modifies its files.
        verify(directory, binding, digest)
        self._available()
        context_limit = getattr(self.model.config, "max_position_embeddings", None)
        if type(context_limit) is not int or context_limit < 1:
            raise ValueError("Model must declare its supported context length")
        self.context_limit = min(limits.max_input_tokens + limits.max_output_tokens, context_limit)

    def _available(self):
        if time.time() >= self.limits.expires_at or time.monotonic() >= self.lease_deadline:
            raise HTTPException(503, "Candidate serving lease expired")

    def metadata(self):
        self._available()
        return {
            "id": self.limits.model,
            "object": "model",
            "owned_by": "faraday",
            "artifact_sha256": self.artifact["sha256"],
            "model_sha256": self.artifact["model"]["sha256"],
            "state": "candidate",
        }

    def _inputs(self, request: ServingRequest):
        messages = [m.wire() for m in request.messages]
        if self.tokenizer.chat_template:
            return self.tokenizer.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=True,
                return_tensors="pt",
                return_dict=True,
                **(
                    {"enable_thinking": self.limits.enable_thinking}
                    if self.limits.enable_thinking is not None
                    else {}
                ),
            )
        if len(messages) != 1 or messages[0]["role"] != "user":
            raise HTTPException(422, "This model has no chat template; send one user prompt")
        return self.tokenizer(messages[0]["content"], return_tensors="pt")

    def complete(self, request: ServingRequest):
        self._available()
        if request.model != self.limits.model:
            raise HTTPException(404, "Model not found")
        maximum = request.max_tokens or self.limits.max_output_tokens
        if maximum > self.limits.max_output_tokens:
            raise HTTPException(422, "Requested output exceeds the candidate token limit")
        if not self.lock.acquire(blocking=False):
            raise HTTPException(429, "Candidate is busy", headers={"Retry-After": "1"})
        try:
            self._available()
            if self.used >= self.limits.max_requests:
                raise HTTPException(429, "Candidate request allowance exhausted")
            inputs = self._inputs(request)
            prompt_tokens = inputs["input_ids"].shape[-1]
            if (
                prompt_tokens < 1
                or prompt_tokens > self.limits.max_input_tokens
                or prompt_tokens + maximum > self.context_limit
            ):
                raise HTTPException(422, "Prompt and output do not fit; shorten the request")
            inputs = {key: value.to(self.model.device) for key, value in inputs.items()}
            self.used += 1  # A failed or disconnected generation consumes its allowance.
            deadline = min(
                self.lease_deadline, time.monotonic() + self.limits.generation_timeout_seconds
            )
            with self.torch.inference_mode():
                generated = self.model.generate(
                    **inputs,
                    max_new_tokens=maximum,
                    do_sample=False,
                    max_time=max(0.001, deadline - time.monotonic()),
                    pad_token_id=self.tokenizer.pad_token_id
                    if self.tokenizer.pad_token_id is not None
                    else self.tokenizer.eos_token_id,
                )[0, prompt_tokens:]
            if time.monotonic() >= deadline or time.time() >= self.limits.expires_at:
                raise HTTPException(504, "Candidate generation deadline reached")
            answer = self.tokenizer.decode(generated, skip_special_tokens=True)
            eos = self.model.generation_config.eos_token_id
            eos = eos if isinstance(eos, list) else [eos]
            stop = bool(len(generated)) and int(generated[-1]) in eos
            return {
                "id": "chatcmpl-" + uuid4().hex,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": self.limits.model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": answer},
                        "finish_reason": "stop" if stop else "length",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": len(generated),
                    "total_tokens": prompt_tokens + len(generated),
                },
            }
        finally:
            self.lock.release()


def validate_token(token: str):
    if not 32 <= len(token) <= 4096 or any(not 33 <= ord(c) <= 126 for c in token):
        raise ValueError("Use a candidate API token with 32 to 4096 printable ASCII characters")


def serving_app(runtime: TrainedModel, token: str) -> FastAPI:
    validate_token(token)

    def authenticate(authorization: Annotated[str | None, Header()] = None):
        if not hmac.compare_digest((authorization or "").encode(), ("Bearer " + token).encode()):
            raise HTTPException(401, "Candidate authentication required")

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
        # FastAPI's default includes submitted content in validation responses.
        return JSONResponse(status_code=422, content={"detail": "Invalid candidate request"})

    @app.get("/healthz")
    def health():
        runtime._available()
        return {"status": "ok"}

    @app.get("/v1/models", dependencies=[Depends(authenticate)])
    def models():
        return {"object": "list", "data": [runtime.metadata()]}

    @app.post("/v1/chat/completions", dependencies=[Depends(authenticate)])
    def complete(body: ServingRequest):
        try:
            return runtime.complete(body)
        except HTTPException:
            raise
        except Exception:
            # Prompt, tokenizer and accelerator errors must not expose submitted text.
            raise HTTPException(503, "Candidate generation failed") from None

    return app


def main():
    parser = argparse.ArgumentParser(description="Serve a verified candidate model artifact")
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--binding", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--limits", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    import uvicorn

    binding = TrainingBinding.model_validate_json(args.binding.read_text())
    limits = ServingLimits.model_validate_json(args.limits.read_text())
    with plain_path(args.token_file).open("rb") as handle:
        token = handle.read(4097).decode().strip()
    validate_token(token)  # Reject a bad credential before allocating accelerator memory.
    runtime = TrainedModel(args.artifact, binding, args.sha256, limits)
    server = uvicorn.Server(
        uvicorn.Config(
            serving_app(runtime, token), host=args.host, port=args.port, access_log=False
        )
    )

    def expire():
        time.sleep(max(0, limits.expires_at - time.time()))
        server.should_exit = True

    threading.Thread(target=expire, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
