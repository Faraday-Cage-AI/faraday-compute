"""One ephemeral synthetic-only replica. No arbitrary text, weights, or shell input."""

import json
import math
import os
import re
import select
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

if __package__:
    from . import continuation
else:
    import continuation

ADAPTER = "ca8641532be72710049a1db2b5e8d32eb636b8be6de9d16cd5be67b534fb62ff"
FIXTURE = "200fa8383d93e92cd35769c16228f88dfdd1d4c8c8c4faf71f2c0d9750cc066e"
HERE = Path(__file__).resolve().parent


def batch(query):
    if (
        not isinstance(query, dict)
        or set(query) != {"id", "indices"}
        or not isinstance(query["id"], str)
        or not re.fullmatch("[0-9a-f]{32}", query["id"])
        or type(query["indices"]) is not list
        or not 1 <= len(query["indices"]) <= 32
        or not all(type(i) is int and 0 <= i < 96 for i in query["indices"])
    ):
        raise ValueError("Expected held-out indices")
    return query["indices"]


def prefix_tokens(rows):
    """Use only tokens common to the calibration prompts. Leave a real final query."""
    prefix = []
    for column in zip(*rows, strict=False):
        if len(set(column)) != 1:
            break
        prefix.append(column[0])
    if rows and len(prefix) == min(map(len, rows)):
        return prefix[:-1]
    return prefix


def padded_prefixes(prefix, pad):
    """Retain the original absolute position of every token, including left padding."""
    # Row i supplies the first n columns for an input with exactly i leading pads.
    # At most one calibration batch's worth of prefix states stays resident.
    return [[pad] * i + prefix[: len(prefix) - i] for i in range(min(16, len(prefix)))]


def choose_kernel(reference, candidate, calibration):
    """Compare like-for-like, including tokenization. Never use test answers to select a kernel."""
    # The six 16-order batches in the traffic drill are the only calibrated shape.
    width = 16
    blocks = [calibration[i : i + width] for i in range(0, len(calibration), width)]
    if candidate is reference or len(blocks) < 3 or any(len(block) != width for block in blocks):
        return reference
    # Warm both paths, then alternate which runs first.
    if reference(blocks[0])[0] != candidate(blocks[0])[0]:
        return reference
    original, trial = [], []
    for i, block in enumerate(blocks):
        if i % 2:
            result, fast = candidate(block)
            expected, normal = reference(block)
        else:
            expected, normal = reference(block)
            result, fast = candidate(block)
        if result != expected or any(not math.isfinite(t) or t <= 0 for t in (normal, fast)):
            return reference
        original.append(normal)
        trial.append(fast)
    if max(trial) > max(original) or sum(trial) >= 0.90 * sum(original):
        return reference

    def predict(prompts):
        return candidate(prompts) if len(prompts) == width else reference(prompts)

    return predict


def inference_kernels(net, token, calibration):
    """Full logits and a fixed two-token projection for one frozen synthetic adapter."""
    import torch
    from transformers import DynamicCache

    labels = ("ship", "hold")
    choices = [token.encode(x, add_special_tokens=False) for x in labels]
    if any(len(x) != 1 for x in choices) or choices[0] == choices[1]:
        raise ValueError("Labels must be distinct tokens")
    device = net.get_output_embeddings().weight.device
    index = torch.tensor([x[0] for x in choices], device=device)
    pad = token.pad_token_id

    def encode(prompts):
        return [
            token.apply_chat_template(
                [dict(role="user", content=prompt)],
                add_generation_prompt=True,
                tokenize=True,
                return_dict=False,
                enable_thinking=False,
            )
            for prompt in prompts
        ]

    def classify(scores, start):
        if not torch.isfinite(scores).all():
            raise ValueError("Invalid logits")
        answers = [labels[k] for k in scores.argmax(dim=-1).tolist()]
        return answers, (time.monotonic() - start) * 1000

    def padded(rows):
        width = max(map(len, rows))
        return torch.tensor([[pad] * (width - len(row)) + row for row in rows], device=device)

    def full(ids, start):
        x = padded(ids)
        scores = (
            net(input_ids=x, attention_mask=x.ne(pad).long(), use_cache=False, logits_to_keep=1)
            .logits[:, -1, :]
            .index_select(1, index)
        )
        return classify(scores, start)

    @torch.inference_mode()
    def reference(prompts):
        start = time.monotonic()
        return full(encode(prompts), start)

    prefix = prefix_tokens(encode(calibration))
    n = len(prefix)
    if not n or pad in prefix or net.config.model_type != "qwen3":
        return reference, reference
    decoder = net.get_base_model().model
    bank = padded_prefixes(prefix, pad)
    with torch.inference_mode():
        head = net.get_output_embeddings().weight.index_select(0, index)
        initial = torch.tensor(bank, device=device)
        cache = decoder(
            input_ids=initial,
            attention_mask=initial.ne(pad).long(),
            use_cache=True,
            return_dict=True,
        ).cache
        state = tuple((layer.keys, layer.values) for layer in cache.layers)

    @torch.inference_mode()
    def candidate(prompts):
        start = time.monotonic()
        rows = encode(prompts)
        width = max(map(len, rows))
        gaps = [width - len(row) for row in rows]
        if max(gaps) >= len(bank) or any(len(row) <= n or row[:n] != prefix for row in rows):
            return full(rows, start)
        # Fresh cache wrappers per request. Never retain a suffix or another request's data.
        active = DynamicCache(ddp_cache_data=state)
        active.batch_select_indices(torch.tensor(gaps, device=device))
        x = padded(rows)
        h = decoder(
            input_ids=x[:, n:],
            attention_mask=x.ne(pad).long(),
            cache=active,
            use_cache=True,
            return_dict=True,
        ).last_hidden_state[:, -1, :]
        return classify(torch.nn.functional.linear(h, head), start)

    return reference, candidate


def cuda():
    start = time.monotonic()
    import gpu
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if torch.cuda.device_count() != 1 or not torch.cuda.is_bf16_supported():
        raise RuntimeError("One BF16 GPU required")
    torch.set_num_threads(4)
    base = Path(os.environ["MODEL_DIR"])
    gpu.base_identity(base)
    train, dev, test, _ = gpu.split("balance")
    training = gpu.digest(train)
    adapter = HERE / "adapter"
    if gpu.digest(test) != FIXTURE or gpu.sha(adapter / "adapter_model.safetensors") != ADAPTER:
        raise ValueError("Fixture or adapter mismatch")
    token = AutoTokenizer.from_pretrained(base, local_files_only=True, trust_remote_code=False)
    net = AutoModelForCausalLM.from_pretrained(
        base,
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        use_kernels=False,
        attn_implementation="sdpa",
        dtype=torch.bfloat16,
    ).to("cuda")
    net = PeftModel.from_pretrained(net, str(adapter), is_trainable=False, local_files_only=True)
    net = net.eval()
    calibration = [row["prompt"] for row in dev]
    reference, candidate = inference_kernels(net, token, calibration)
    serving = choose_kernel(reference, candidate, calibration)

    def predict(indices):
        # Optimizer drills can change the adapter mid-request. Never use the
        # resident adapter's cached activations while evaluating a new one.
        return reference([test[i]["prompt"] for i in indices])

    intro = dict(
        gpu=torch.cuda.get_device_name(0),
        kernel="shared_prefix" if serving is not reference else "full",
        adapter=ADAPTER,
        fixture=FIXTURE,
        load_s=round(time.monotonic() - start, 3),
        cuda=torch.version.cuda,
    )
    print("FC " + json.dumps(intro), flush=True)
    for line in sys.stdin:
        query = json.loads(line)
        if query.get("drill") in (continuation.RECIPE, continuation.EPOCH):
            part = continuation.advance(query, net, token, train, training, ADAPTER, predict)
            print("FC " + json.dumps(dict(**part, **intro)), flush=True)
            continue
        result, ms = serving([test[i]["prompt"] for i in batch(query)])
        print(
            "FC " + json.dumps(dict(**query, **intro, answers=result, ms=round(ms, 3))), flush=True
        )


class Replica:
    """Terminate the actual CUDA process only in the disposable exercise container."""

    def __init__(self, base):
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "PATH",
                "CUDA_HOME",
                "CUDA_VISIBLE_DEVICES",
                "NVIDIA_VISIBLE_DEVICES",
                "LD_LIBRARY_PATH",
                "LANG",
                "PYTHONPATH",
            }
        }
        env.update(
            MODEL_DIR=str(base),
            HOME="/tmp",
            HF_HUB_OFFLINE="1",
            USE_HUB_KERNELS="0",
            HF_HUB_DISABLE_TELEMETRY="1",
            DO_NOT_TRACK="1",
            TOKENIZERS_PARALLELISM="false",
        )
        self.process = subprocess.Popen(
            [sys.executable, "-u", str(HERE / "replica.py"), "worker"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=-1,
        )
        self.ready = self.read(240)

    def read(self, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not select.select([self.process.stdout], [], [], max(0, end - time.monotonic()))[0]:
                break
            line = self.process.stdout.readline(continuation.LIMIT)
            if not line:
                raise RuntimeError("CUDA process exited")
            if line.startswith(b"FC "):
                return json.loads(line[3:])
        raise TimeoutError("CUDA process deadline")

    def request(self, query):
        if query == {"drill": "terminate"}:
            if self.process.poll() is None:
                self.process.kill()
            return dict(exit_code=self.process.wait(timeout=15))
        if self.process.poll() is not None:
            return dict(unavailable=True, exit_code=self.process.returncode)
        training = isinstance(query, dict) and query.get("drill") in (
            continuation.RECIPE,
            continuation.EPOCH,
        )
        if training:
            continuation.validate(query)
        else:
            batch(query)
        self.process.stdin.write(json.dumps(query).encode() + b"\n")
        self.process.stdin.flush()
        return self.read(45 if training else 12)


def host():
    instance = Replica("/opt/ml/model")

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            # The host stays up to report the worker's exit even after fault injection.
            self.reply(200 if self.path == "/ping" else 404, {})

        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            if self.path != "/invocations" or not 0 < size < continuation.LIMIT:
                return self.reply(400, {})
            try:
                result = instance.request(json.loads(self.rfile.read(size)))
            except ValueError:
                return self.reply(400, {})
            self.reply(503 if result.get("unavailable") else 200, result)

    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()


if __name__ == "__main__":
    if sys.argv[1:] == ["worker"]:
        cuda()
    elif sys.argv[1:] == ["serve"]:
        host()
    else:
        raise SystemExit("Use the disposable load test runner")
