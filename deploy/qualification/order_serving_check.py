"""Isolated reload and API check for a single synthetic order candidate."""

import gc
import hashlib
import json
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path

FIXTURE = "e26399c67e27d55dd13942578ae60b95d73eadec08dd501169facd2b1fd75d7a"


def questions(data):
    if hashlib.sha256(data).hexdigest() != FIXTURE:
        raise ValueError("Expected the fixed order review")
    return json.loads(data)


def request(row):
    return dict(
        model="order-check",
        messages=[dict(role="user", content=row["raw"])],
        max_tokens=4,
        temperature=0,
    )


def answer(response):
    (item,) = response["choices"]
    value = item["message"]["content"]
    return (
        value
        if value in ("ship", "hold")
        and item["finish_reason"] == "stop"
        and response["usage"]["completion_tokens"] == 2
        else "invalid"
    )


async def api_check(runtime, test):
    import httpx

    from faraday_compute.trained_serving import serving_app

    token = secrets.token_urlsafe(40)
    app = serving_app(runtime, token)
    path = "/v1/chat/completions"
    headers = {"Authorization": "Bearer " + token}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        unauthorized = await client.post(path, json=request(test[0]))
        malformed = await client.post(path, json=request({"raw": "Stock 1"}), headers=headers)
        if unauthorized.status_code != 401 or malformed.status_code != 422:
            raise ValueError("Missing access or input check")
        outputs = []
        for row in test[-16:]:
            response = await client.post(path, json=request(row), headers=headers)
            if response.status_code != 200 or response.headers["cache-control"] != "no-store":
                raise ValueError("Unexpected candidate response")
            outputs.append(answer(response.json()))
        return outputs


def run(data):
    import worker_proof

    proof = worker_proof.start()
    study = questions(data)
    import asyncio

    import gpu
    import order_portable
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    from faraday_compute.lora_layout import FILES, check_layout
    from faraday_compute.lora_transfer import Checkpoint
    from faraday_compute.model_snapshot import inspect_model
    from faraday_compute.trained_serving import ServingLimits, ServingRequest, TrainedModel
    from faraday_compute.training_artifact import TrainingBinding, finalize

    torch.set_num_threads(4)
    if torch.cuda.device_count() != 1 or not torch.cuda.is_bf16_supported():
        raise RuntimeError("Expected one BF16 GPU")
    root = Path(__file__).resolve().parent
    base, adapter = root / "model", root / "adapter"
    expected = dict(zip(FILES, (order_portable.CONFIG, order_portable.WEIGHTS), strict=True))
    if (
        study["study_sha"] != order_portable.RECEIPT
        or gpu.base_identity(base) != study["start_sha"]
        or any(gpu.sha(adapter / key) != digest for key, digest in expected.items())
    ):
        raise ValueError("Unverified adapter or base")
    checkpoint = Checkpoint(
        base_sha256=inspect_model(base)["sha256"],
        files={k: dict(sha256=v, bytes=(adapter / k).stat().st_size) for k, v in expected.items()},
    )
    if check_layout(base, adapter, checkpoint, rank=8) != (8, 16):
        raise ValueError("Wrong target layers")
    result = dict(
        gpu=torch.cuda.get_device_name(0),
        isolation=worker_proof.device(proof),
        fixture=FIXTURE,
        checkpoint=checkpoint.model_dump(),
        checkpoint_sha256=checkpoint.digest,
        labels=[],
        batch_ms=[],
    )
    test = study["test"]
    with tempfile.TemporaryDirectory(dir="/tmp") as stage:
        directory = Path(stage)
        weights = directory / "merged"
        shutil.copytree(adapter, directory / "adapter")
        net = AutoModelForCausalLM.from_pretrained(
            base,
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            use_kernels=False,
            attn_implementation="sdpa",
            dtype=torch.bfloat16,
        ).to("cuda")
        tuned = PeftModel.from_pretrained(net, str(adapter), local_files_only=True)
        merged = tuned.merge_and_unload(safe_merge=True)
        merged.save_pretrained(weights, safe_serialization=True)
        AutoTokenizer.from_pretrained(
            base, local_files_only=True, trust_remote_code=False
        ).save_pretrained(weights)
        del tuned, merged, net
        gc.collect()
        torch.cuda.empty_cache()
        binding = TrainingBinding(
            tenant="qualification",
            run_id=FIXTURE[:32],
            contract_sha256=FIXTURE,
            base_model_sha256=checkpoint.base_sha256,
            dataset_sha256=study["training_sha"],
            method="sft",
            max_steps=study["steps"],
            order_balance="v1",
        )
        manifest = finalize(
            directory,
            binding,
            dict(
                status="completed_pending_evaluation",
                exported=True,
                method="sft",
                dataset_sha256=binding.dataset_sha256,
                base_model_sha256=binding.base_model_sha256,
                rows=study["rows"],
                steps=study["steps"],
                training_loss=study["loss"],
                order_balance="v1",
                order_grades=study["grades"],
                evidence_kind="synthetic",
            ),
        )
        limits = ServingLimits(
            model="order-check",
            expires_at=int(time.time()) + 120,
            max_requests=len(test) + 16,
            max_input_tokens=256,
            max_output_tokens=4,
            evaluation_batch_size=16,
            serving_attention="sdpa",
            enable_thinking=False,
        )
        runtime = TrainedModel(directory, binding, manifest["sha256"], limits)
        try:
            result["metadata"] = runtime.metadata()
            result["load_ms"] = runtime.weights_load_ms
            result["api"] = asyncio.run(api_check(runtime, test))
            for offset in range(0, len(test), 16):
                start = time.perf_counter()
                batch = [
                    ServingRequest.model_validate(request(t)) for t in test[offset : offset + 16]
                ]
                result["labels"].extend(answer(v) for v in runtime.evaluate_batch(batch))
                result["batch_ms"].append(1000 * (time.perf_counter() - start))
            if runtime.used != limits.max_requests:
                raise ValueError("Unexpected request accounting")
        finally:
            runtime.close()
    return result


if __name__ == "__main__":
    print(json.dumps(run(sys.stdin.buffer.read(250000)), allow_nan=False))
