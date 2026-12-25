"""One ephemeral synthetic-only replica. No arbitrary text, weights, or shell input."""

import json
import math
import os
import re
import select
import subprocess
import sys
import time
from contextlib import ExitStack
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
    if max(trial) > max(original) or sum(trial) >= 0.95 * sum(original):
        return reference

    def predict(prompts):
        return candidate(prompts) if len(prompts) == width else reference(prompts)

    return predict


def inference_kernels(net, token, calibration):
    """Reuse only position-wise MLP outputs on a serial, frozen synthetic replica."""
    import torch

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

    development = encode(calibration)
    prefix = prefix_tokens(development)
    n = len(prefix)
    if not n or pad in prefix or net.config.model_type != "qwen3" or net.training:
        return reference, reference
    modules = [layer.mlp for layer in net.get_base_model().model.layers]
    bank = padded_prefixes(prefix, pad)
    # Bound memory independently of the incoming traffic. Build the cache with
    # dummy suffixes only. Retain neither request data nor attention state.
    widths = {max(map(len, development[i : i + 16])) for i in range(0, len(development), 16)}
    if len(widths) > 3:
        return reference, reference
    states = {}

    def capture(width):
        saved = {}

        def save(layer, args, out):
            saved[layer] = out[:, :n].clone()

        with ExitStack() as stack:
            for layer in modules:
                stack.enter_context(layer.register_forward_hook(save))
            full([row + [prefix[-1]] * (width - n) for row in bank], time.monotonic())
        return saved

    @torch.inference_mode()
    def candidate(prompts):
        start = time.monotonic()
        rows = encode(prompts)
        width = max(map(len, rows))
        gaps = [width - len(row) for row in rows]
        if (
            len(rows) != 16
            or net.training
            or width not in widths
            or max(gaps) >= len(bank)
            or any(len(row) <= n or row[:n] != prefix for row in rows)
        ):
            return full(rows, start)
        if width not in states:
            states[width] = capture(width)
        saved = states[width]
        positions = torch.tensor(gaps, device=device)

        def suffix(layer, args):
            return (args[0][:, n:].contiguous(),)

        def restore(layer, args, out):
            return torch.cat((saved[layer].index_select(0, positions), out), dim=1)

        # Attention, absolute positions, adapter and vocabulary projection keep
        # their full shapes. Remove both hooks even if a layer raises.
        with ExitStack() as stack:
            for layer in modules:
                stack.enter_context(layer.register_forward_pre_hook(suffix, prepend=True))
                stack.enter_context(layer.register_forward_hook(restore))
            return full(rows, start)

    return reference, candidate


def reuse_allowed(enabled, device, torch_version, transformers_version):
    # L4 passed development calibration but changed decisions under sustained
    # traffic. Require independent qualification for each device and runtime.
    return (enabled, device, torch_version, transformers_version) == (
        "1",
        "NVIDIA A10G",
        "2.14.1+cu130",
        "5.26.0",
    )


def cuda():
    start = time.monotonic()
    proof = None
    if os.environ.get("FARADAY_QUALIFY_ISOLATION") == "1":
        import worker_proof

        proof = worker_proof.start(shade=os.environ.get("FARADAY_SHADE_WORKER") == "1")
    import gpu
    import torch
    import transformers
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
    live_plan = None
    if (adapter / "live-order.json").exists():
        if proof is None:
            raise ValueError("Live sessions require isolated GPUs")
        import live_orders

        live_plan = live_orders.manifest(adapter, gpu)
    if gpu.digest(test) != FIXTURE or (
        not live_plan and gpu.sha(adapter / "adapter_model.safetensors") != ADAPTER
    ):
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
    if live_plan:
        return live_orders.serve(live_plan, net, token, worker_proof.device(proof))
    if (adapter / "raw-fit.json").is_file():
        if proof is None or (adapter / "paired-input.json").exists():
            raise RuntimeError("Expected one isolated refit")
        import raw_worker

        return raw_worker.serve(adapter, net, token, worker_proof.device(proof))
    if (adapter / "paired-input.json").is_file():
        if proof is None:
            raise RuntimeError("Dedicated workers require isolation")
        import paired_orders

        return paired_orders.serve(
            adapter / paired_orders.FILE,
            net,
            token,
            torch.cuda.get_device_name(0),
            worker_proof.device(proof),
            dev,
            test,
        )
    # A short drill cannot recover the cost of timing two paths. Only a
    # sustained synthetic run may request calibration, never the caller.
    reuse = reuse_allowed(
        os.getenv("FARADAY_REPLICA_MLP_REUSE"),
        torch.cuda.get_device_name(0),
        str(torch.__version__),
        transformers.__version__,
    )
    calibration = [row["prompt"] for row in dev] if reuse else []
    reference, candidate = inference_kernels(net, token, calibration)
    serving = choose_kernel(reference, candidate, calibration)
    if serving is reference:
        reference([row["prompt"] for row in dev[:16]])

    def predict(indices):
        # Optimizer drills can change the adapter mid-request. Never use the
        # resident adapter's cached activations while evaluating a new one.
        return reference([test[i]["prompt"] for i in indices])

    intro = dict(
        gpu=torch.cuda.get_device_name(0),
        kernel="mlp_prefix" if serving is not reference else "full",
        adapter=ADAPTER,
        fixture=FIXTURE,
        load_s=round(time.monotonic() - start, 3),
        cuda=torch.version.cuda,
    )
    if proof is not None:
        intro["isolation"] = worker_proof.device(proof)
    print("FC " + json.dumps(intro), flush=True)
    for line in sys.stdin:
        query = json.loads(line)
        if query.get("drill") in (continuation.RECIPE, continuation.EPOCH):
            part = continuation.advance(
                query, net, token, train, training, ADAPTER, predict, score_update=proof is not None
            )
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
                "FARADAY_REPLICA_MLP_REUSE",
                "FARADAY_QUALIFY_ISOLATION",
                "FARADAY_SHADE_WORKER",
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
        self.paired = (HERE / "adapter/paired-input.json").is_file()
        self.refit = (HERE / "adapter/raw-fit.json").is_file()
        self.live = (HERE / "adapter/live-order.json").is_file()
        self.process = subprocess.Popen(
            [sys.executable, "-u", str(HERE / "replica.py"), "worker"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=-1,
        )
        self.ready = self.read(365 if self.refit else 240)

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
        if self.live:
            import live_orders

            if query == {"drill": "order_ready"}:
                return self.ready
            live_orders.checked(query, self.ready["binding"])
        elif self.refit:
            import raw_worker

            if query == {"drill": "refit_ready"}:
                return self.ready
            raw_worker.validate_query(query, self.ready)
        elif self.paired:
            import paired_orders

            if query == {"drill": "paired_ready"}:
                return self.ready
            paired_orders.indices(query)
            if query["binding"] != self.ready["binding"]:
                raise ValueError("Foreign worker binding")
        elif training:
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
