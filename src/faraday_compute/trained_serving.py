"""Serve a verified training artifact for bounded candidate evaluation.

This is the portable Transformers worker, not a production release decision. The
managed controller owns placement, spend reservations, publication and cleanup.
"""

import argparse
import hmac
import inspect
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field, StrictBool, model_validator

from .batch_prefix import PrefixPlan, plan_mixed_prefixes, plan_prefixes
from .body_limit import InferenceBodyLimit
from .chat_contract import ChatRequest
from .continuous_inference import ContinuousBatcher
from .inference_batch import InferenceBatcher
from .inference_capacity import MAX_BATCH_SIZE, MAX_PADDED_TOKENS, batch_width, prompt_groups
from .learning_models import Name
from .model_snapshot import inspect_model, plain_path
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
    evaluation_batch_size: int = Field(default=1, strict=True, ge=1, le=MAX_BATCH_SIZE)
    inference_batch_size: int = Field(default=1, strict=True, ge=1, le=MAX_BATCH_SIZE)
    continuous_batching: bool = Field(default=False, strict=True)
    continuous_page_admission: bool = Field(default=False, strict=True)
    reuse_batch_prefix: bool = Field(default=False, strict=True)
    reuse_mixed_prefixes: StrictBool | Literal["aligned", "short"] = False
    serving_attention: Literal["eager", "sdpa"] = "eager"
    gpu_count: int = Field(default=1, strict=True, ge=1, le=4)
    serving_precision: Literal["native", "int8", "int4"] = "native"

    @model_validator(mode="after")
    def prefix_policy(self):
        if self.gpu_count not in (1, 2, 4):
            raise ValueError("Choose one, two or four GPUs per host")
        if self.gpu_count > 1 and (self.continuous_batching or self.reuse_batch_prefix):
            raise ValueError("Sharded serving requires ordinary batches")
        if self.continuous_page_admission and not self.continuous_batching:
            raise ValueError("Page admission requires continuous batching")
        if self.continuous_batching and (
            self.inference_batch_size < 2
            or self.serving_attention != "sdpa"
            or self.serving_precision != "native"
        ):
            raise ValueError("Continuous batching requires multiple slots, SDPA and native weights")
        if self.reuse_mixed_prefixes and not self.reuse_batch_prefix:
            raise ValueError("Mixed prefixes require reuse_batch_prefix")
        return self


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
    _closed = False
    order_balance: Literal["v1"] | None = None

    def __init__(
        self, directory: Path, binding: TrainingBinding, digest: str, limits: ServingLimits
    ):
        self.order_balance = binding.order_balance
        self._load(
            plain_path(directory) / "merged", limits, lambda: verify(directory, binding, digest)
        )

    @classmethod
    def from_base(cls, directory: Path, digest: str, limits: ServingLimits):
        """Load only the operator-pinned, uncompressed training input for an evaluation."""

        def check():
            snapshot = inspect_model(directory, digest, parallel_shards=limits.gpu_count > 1)
            return {"kind": "causal-lm", "sha256": digest, "model": snapshot}

        runtime = cls.__new__(cls)
        runtime.order_balance = None
        runtime._load(plain_path(directory), limits, check)
        return runtime

    def _load(self, weights, limits, check):
        self.limits = limits
        if self.order_balance and limits.enable_thinking:
            raise ValueError("Order balance requires thinking disabled")
        self.lock = threading.Lock()
        self.tokenizer_lock = threading.Lock()
        width = batch_width(
            min(limits.inference_batch_size, limits.max_requests),
            limits.max_input_tokens,
            limits.max_output_tokens,
            page_admission=limits.continuous_page_admission,
        )
        self.batcher = None
        self.used = 0
        self.lease_deadline = time.monotonic() + max(0, limits.expires_at - time.time())
        self._available()
        for key, value in {
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "DO_NOT_TRACK": "1",
        }.items():
            os.environ[key] = value
        # Import the installed runtime while the disk reader verifies the archive.
        # No tokenizer, config or weights may be loaded until verification succeeds.
        with ThreadPoolExecutor(max_workers=1) as pool:
            checked = pool.submit(check)
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer

            if torch.cuda.is_available():
                torch.cuda.init()
            self.artifact = checked.result()
        if self.order_balance:
            self.order_grades = self.artifact["training"].get("order_grades")
            if not self.order_grades:
                raise ValueError("Rebuild this order model with verified QA grade coverage")
        if self.artifact["kind"] != "causal-lm":
            raise ValueError("A reward model cannot serve chat completions")
        self._available()

        self.torch = torch
        load_started = time.monotonic()
        self.tokenizer = AutoTokenizer.from_pretrained(
            weights, local_files_only=True, trust_remote_code=False
        )
        pack_experts = False
        placement = {}
        if (
            limits.gpu_count == 1
            and limits.serving_precision == "native"
            and torch.cuda.is_available()
            and self.artifact.get("model", {}).get("bytes", 0) >= 32 * 1024**3
        ):
            # A full CPU copy of a 32B checkpoint may exceed host memory.
            placement["device_map"] = {"": 0}
        if limits.gpu_count > 1:
            from transformers import AutoConfig

            from .serving_devices import decoder_map, pack_next_experts, verify_shards

            if not torch.cuda.is_available() or torch.cuda.device_count() != limits.gpu_count:
                raise RuntimeError("Requested CUDA devices unavailable")
            config = AutoConfig.from_pretrained(
                weights, local_files_only=True, trust_remote_code=False
            )
            placement["device_map"] = decoder_map(config, limits.gpu_count)
            pack_experts = pack_next_experts(config, limits.gpu_count, limits.serving_precision)
            if pack_experts and not torch.cuda.is_bf16_supported():
                raise RuntimeError("Packed experts require BF16 on each GPU")
        self.model = AutoModelForCausalLM.from_pretrained(
            weights,
            # Load on the host when the uncompressed experts exceed total device memory.
            **({} if pack_experts else placement),
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            use_kernels=False,
            attn_implementation=limits.serving_attention,
            dtype=torch.bfloat16
            if torch.cuda.is_available() and torch.cuda.is_bf16_supported()
            else torch.float32,
        )
        self.model.eval()
        if pack_experts:
            from .efficiency.next_experts import distribute

            self.model = distribute(self.model.requires_grad_(False), placement["device_map"])
        if limits.gpu_count > 1:
            verify_shards(self.model, limits.gpu_count)
        if limits.serving_precision != "native" and not pack_experts:
            from .efficiency.precision import prepare_decoder, quantize_decoder

            bits = {"int4": 4, "int8": 8}[limits.serving_precision]
            if limits.gpu_count == 1:
                if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
                    raise RuntimeError("Expected a single CUDA device for packed inference")
                self.model = prepare_decoder(self.model, bits)
            else:
                quantize_decoder(self.model, bits)
        elif torch.cuda.is_available() and not placement:
            self.model = self.model.to("cuda")
        self.weights_load_ms = round((time.monotonic() - load_started) * 1000)
        # Detect an ordinary file change during loading. The controller must mount
        # this verified snapshot read-only; the worker never modifies its files.
        check()
        self._available()
        context_limit = getattr(self.model.config, "max_position_embeddings", None)
        if type(context_limit) is not int or context_limit < 1:
            raise ValueError("Model must declare its supported context length")
        self.context_limit = min(limits.max_input_tokens + limits.max_output_tokens, context_limit)
        if limits.continuous_batching and width > 1:
            if not self._can_repad([]):
                raise ValueError("Unsupported continuous attention or generation configuration")
            self.batcher = ContinuousBatcher(width, owner=self)
        elif width > 1:
            self.batcher = InferenceBatcher(width, owner=self)

    def close(self):
        # Revoke delivery before waiting for a busy decoder to shut down.
        self._closed = True
        if isinstance(self.batcher, (ContinuousBatcher, InferenceBatcher)):
            self.batcher.close(self)

    def _available(self):
        if (
            self._closed
            or time.time() >= self.limits.expires_at
            or time.monotonic() >= self.lease_deadline
        ):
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
        thinking = self.limits.enable_thinking
        if self.order_balance:
            from .local_lora.orders import format_order
            from .store import Conflict

            if len(messages) != 1 or messages[0]["role"] != "user":
                raise HTTPException(422, "Send one order in a single user message")
            try:
                messages[0]["content"] = format_order(
                    messages[0]["content"], trained_grades=self.order_grades
                )
            except Conflict as exc:
                raise HTTPException(422, str(exc)) from None
            thinking = False
        if self.tokenizer.chat_template:
            return self.tokenizer.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=True,
                return_tensors="pt",
                return_dict=True,
                **({"enable_thinking": thinking} if thinking is not None else {}),
            )
        if len(messages) != 1 or messages[0]["role"] != "user":
            raise HTTPException(422, "This model has no chat template; send one user prompt")
        return self.tokenizer(messages[0]["content"], return_tensors="pt")

    def complete(self, request: ServingRequest):
        if self.batcher:
            self._available()
            if request.model != self.limits.model:
                raise HTTPException(404, "Model not found")
            maximum = request.max_tokens or self.limits.max_output_tokens
            if maximum > self.limits.max_output_tokens:
                raise HTTPException(422, "Output exceeds the candidate token limit")
            return self.batcher.complete(self, request, maximum)
        return self._generate([request])[0]

    def evaluate_batch(self, requests: list[ServingRequest], *, reuse_prefix=False):
        if not 2 <= len(requests) <= self.limits.evaluation_batch_size:
            raise HTTPException(422, "Batch exceeds the evaluation limit")
        return self._generate(
            requests, reuse_prefix=reuse_prefix and self.limits.reuse_batch_prefix
        )

    def _can_repad(self, rows):
        """Only regroup plain causal text on workers with known padding semantics."""
        config = self.model.config
        if getattr(config, "model_type", None) not in {"qwen3", "llama"}:
            return False
        layers = getattr(config, "layer_types", None)
        rope = (getattr(config, "rope_parameters", None) or {}).get("rope_type")
        qwen = config.model_type == "qwen3" and bool(layers) and rope == "default"
        llama = config.model_type == "llama" and rope in {"default", "llama3"}
        if (
            not (qwen or llama)
            or (layers is not None and set(layers) != {"full_attention"})
            or getattr(config, "sliding_window", None) is not None
        ):
            return False
        # Changing the amount or placement of padding is unsafe with custom
        # cache settings or processors that inspect raw token history.
        allowed = {
            "bos_token_id",
            "eos_token_id",
            "pad_token_id",
            "transformers_version",
            "do_sample",
            "temperature",
            "top_k",
            "top_p",
            "use_cache",
            "output_attentions",
            "output_hidden_states",
            "_from_model_config",
        }
        generation = self.model.generation_config
        if generation.use_cache is False or generation.to_diff_dict().keys() - allowed:
            return False
        return all(
            set(row) == {"input_ids", "attention_mask"} and (row["attention_mask"] == 1).all()
            for row in rows
        )

    def _shared_prefix(self, rows, lengths):
        # One explicit invocation only. Leave a real final token for each row
        # so generate() always computes its own first next-token distribution.
        mixed = self.limits.reuse_mixed_prefixes
        aligned = mixed == "aligned"
        limit = (max(lengths) if aligned else min(lengths)) - 1
        if len(rows) < 4:
            return None
        # Amortize an extra forward pass and KV copy across at least 448 saved tokens.
        # Short, repetitive prompts need a separate, measured opt-in.
        minimum = (
            max(16, math.ceil(128 / (len(rows) - 1)))
            if mixed == "short"
            else max(64, math.ceil(448 / (len(rows) - 1)))
        )
        if limit < minimum:
            return None
        if (
            not self._can_repad(rows)
            or (not mixed and self.model.config.model_type == "llama")
            or "cache" not in inspect.signature(self.model.forward).parameters
        ):
            return None
        if aligned:
            return plan_mixed_prefixes([row["input_ids"][0, :-1].tolist() for row in rows])
        ids = self.torch.cat([row["input_ids"][:, :limit] for row in rows])
        if mixed:
            return plan_prefixes(ids.tolist(), short=mixed == "short")
        differences = (ids != ids[:1]).any(dim=0).nonzero()
        prefix = int(differences[0, 0]) if differences.numel() else limit
        return PrefixPlan(prefix, (0,), (0,) * len(rows)) if prefix >= minimum else None

    def _combine(self, inputs, lengths, pad_id, plan=None):
        if len(inputs) == 1:
            return inputs[0]
        width = max(lengths)
        keys = set(inputs[0])
        if (
            pad_id is None
            or not {"input_ids", "attention_mask"} <= keys
            or keys - {"input_ids", "attention_mask", "token_type_ids"}
            or any(set(row) != keys for row in inputs)
        ):
            raise HTTPException(422, "This tokenizer cannot batch text requests")

        # Put all gaps between the real prefix and the real suffix. The causal
        # prefill can only see trailing padding after its last real token.
        # Generation masks those slots and uses each row's actual positions.
        cuts = plan.cuts if plan and plan.cuts else [plan.width if plan else 0] * len(inputs)

        def padded(tokens, n, value, prefix):
            tail = self.torch.nn.functional.pad(tokens[:, prefix:], (width - n, 0), value=value)
            return self.torch.cat((tokens[:, :prefix], tail), dim=1) if prefix else tail

        return {
            key: self.torch.cat(
                [
                    padded(row[key], n, pad_id if key == "input_ids" else 0, cut)
                    for row, n, cut in zip(inputs, lengths, cuts, strict=True)
                ]
            )
            for key in keys
        }

    def check_size(self, length, maximum):
        if not 1 <= length <= self.limits.max_input_tokens or length + maximum > self.context_limit:
            raise HTTPException(422, "Prompt and output do not fit; shorten the request")

    def _generate(self, requests, *, prepared=None, deadline=None, reuse_prefix=False):
        self._available()
        if any(r.model != self.limits.model for r in requests):
            raise HTTPException(404, "Model not found")
        maxima = {r.max_tokens or self.limits.max_output_tokens for r in requests}
        if len(maxima) != 1 or max(maxima) > self.limits.max_output_tokens:
            raise HTTPException(422, "Use one output length within the candidate token limit")
        maximum = maxima.pop()
        if not self.lock.acquire(blocking=False):
            raise HTTPException(429, "Candidate is busy", headers={"Retry-After": "1"})
        try:
            self._available()
            if self.used + len(requests) > self.limits.max_requests:
                raise HTTPException(429, "Candidate request allowance exhausted")
            if isinstance(getattr(self, "batcher", None), ContinuousBatcher):
                self.batcher.suspend(self)
            packed = prepared is None and len(requests) > 1
            if prepared is None:
                with self.tokenizer_lock:
                    prepared = [self._inputs(request) for request in requests]
            rows = prepared
            lengths = [row["input_ids"].shape[-1] for row in rows]
            for length in lengths:
                self.check_size(length, maximum)
            width = max(lengths)
            if len(rows) > 1 and len(rows) * (width + maximum) > MAX_PADDED_TOKENS:
                raise HTTPException(422, "Prompt and output do not fit; shorten the request")
            pad = self.tokenizer.pad_token_id
            if pad is None:
                pad = self.tokenizer.eos_token_id
            # Independently queued calls can belong to different callers.
            plan = self._shared_prefix(rows, lengths) if reuse_prefix else None
            groups = (tuple(range(len(rows))),)
            # Fixed-depth prefixes are independent of the padding after them.
            # Aligned prefixes have gaps inside the cache tied to the original width.
            if packed and (plan is None or not plan.cuts) and pad is not None:
                proposed = prompt_groups(lengths, maximum)
                if len(proposed) > 1 and self._can_repad(rows):
                    groups = proposed
            # Validate and prepare the whole invocation before consuming its allowance.
            chunks = []
            for indices in groups:
                sizes = [lengths[i] for i in indices]
                inputs = self._combine([rows[i] for i in indices], sizes, pad, plan)
                chunks.append(
                    (
                        indices,
                        max(sizes),
                        {key: value.to(self.model.device) for key, value in inputs.items()},
                    )
                )
            self._available()
            if deadline is not None and time.monotonic() >= deadline:
                raise HTTPException(504, "Request expired before generation")
            # A failed or disconnected generation consumes one allowance per prompt.
            self.used += len(rows)
            deadline = min(
                deadline if deadline is not None else self.lease_deadline,
                self.lease_deadline,
                time.monotonic() + self.limits.generation_timeout_seconds,
            )
            # A split is still one invocation. Never refresh the deadline or publish
            # the first group's responses if the second group fails.
            generated = [None] * len(rows)
            with self.torch.inference_mode():
                shared = None
                if plan:
                    self._check_deadline(deadline)
                    shared = self._prefill(rows, chunks, plan)
                for number, (indices, width, inputs) in enumerate(chunks):
                    self._check_deadline(deadline)
                    if plan:
                        # Generation appends to its cache. Give each chunk its own
                        # layer objects and expand only its own prefix rows.
                        cache = shared
                        if number + 1 < len(chunks):
                            from transformers import DynamicCache

                            cache = DynamicCache(ddp_cache_data=shared)
                        if len(plan.sources) == 1:
                            cache.batch_repeat_interleave(len(indices))
                        else:
                            owners = [plan.owners[i] for i in indices]
                            device = inputs["input_ids"].device
                            cache.batch_select_indices(self.torch.tensor(owners, device=device))
                        inputs = dict(inputs, cache=cache)
                        self._check_deadline(deadline)
                    outputs = self._decode(inputs, width, pad, maximum, deadline)
                    for i, tokens in zip(indices, outputs, strict=True):
                        generated[i] = tokens
            responses = [
                self._response(tokens, prompt)
                for tokens, prompt in zip(generated, lengths, strict=True)
            ]
            self._check_deadline(deadline)
            return responses
        finally:
            self.lock.release()

    def _check_deadline(self, deadline):
        if self._closed:
            raise HTTPException(503, "Candidate worker closed")
        if (
            time.monotonic() >= min(deadline, self.lease_deadline)
            or time.time() >= self.limits.expires_at
        ):
            raise HTTPException(504, "Candidate generation deadline reached")

    def _prefill(self, rows, chunks, plan):
        if len(chunks) == 1:
            # Aligned plans can contain trailing padding in the prefetched rows.
            ids = chunks[0][2]["input_ids"][:, : plan.width]
            if len(plan.sources) == 1:
                sources = ids[:1]
            else:
                sources = ids.index_select(0, self.torch.tensor(plan.sources, device=ids.device))
        else:
            # Source indices refer to the original request, before the length split.
            sources = self.torch.cat(
                [rows[i]["input_ids"][:, : plan.width] for i in plan.sources]
            ).to(self.model.device)
        return self.model.model(input_ids=sources, use_cache=True, return_dict=True).cache

    def _decode(self, inputs, width, pad, maximum, deadline):
        return self.model.generate(
            **inputs,
            max_new_tokens=maximum,
            do_sample=False,
            max_time=max(0.001, deadline - time.monotonic()),
            pad_token_id=pad,
        )[:, width:].tolist()

    def _response(self, generated, prompt_tokens):
        eos = self.model.generation_config.eos_token_id
        eos = eos if isinstance(eos, list) else [eos]
        # Include the first stop token in usage. Exclude all subsequent padding,
        # including when the tokenizer uses the EOS id for padding.
        end = next((i + 1 for i, token in enumerate(generated) if token in eos), None)
        tokens = generated[:end]
        with self.tokenizer_lock:
            answer = self.tokenizer.decode(tokens, skip_special_tokens=True)
        return {
            "id": "chatcmpl-" + uuid4().hex,
            **(
                {
                    "worker_metrics": {
                        "weights_load_ms": self.weights_load_ms,
                        "runtime_load_ms": self.runtime_load_ms,
                        "peak_allocated_bytes": self.torch.cuda.max_memory_allocated()
                        if self.limits.gpu_count == 1
                        else sum(
                            self.torch.cuda.max_memory_allocated(i)
                            for i in range(self.limits.gpu_count)
                        ),
                        "gpu_count": self.limits.gpu_count,
                        "precision": self.limits.serving_precision,
                    }
                }
                if hasattr(self, "runtime_load_ms") and self.model.device.type == "cuda"
                else {}
            ),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": self.limits.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": answer},
                    "finish_reason": "stop" if end is not None else "length",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": len(tokens),
                "total_tokens": prompt_tokens + len(tokens),
            },
        }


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
    try:
        server.run()
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
