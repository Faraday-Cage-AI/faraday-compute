"""Authenticated Studio exercise for an isolated installation with no customer records."""

import hmac
import json
import os
import secrets
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from faraday_compute.db import workspace_schema
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.local_lora.orders import require_order

from . import gpu

VIEWS = ("raw", "inventory")
WIDTH = 8
MODELS = ("orders-raw", "orders-inventory")


def check(value, message):
    if not value:
        raise ValueError(message)


def bearer(secret):
    return {"Authorization": "Bearer " + secret}


def issue(api, settings, name):
    result = api.post("/v1/workspaces", headers=bearer(settings.token), json={"name": name})
    check(result.status_code == 201, f"Workspace creation failed ({result.status_code})")
    return result.json()["id"]


class StudioLane:
    """One server-side workspace assignment and an independent application key."""

    def __init__(self, api, settings, space, provider, revision, url, key_env):
        self.api = api
        self.space = space
        self.project = "orders-" + provider
        self.budget = "budget-" + provider
        self.path = "/w/" + space + "/v1"
        self.admin = bearer(settings.token)
        child = replace(
            settings,
            tenant=space,
            database_schema=workspace_schema(space),
            data_dir=settings.data_dir / "workspaces" / space,
        )
        service = InferenceService(child)
        note = "Isolated synthetic GPU qualification"
        models = []
        try:
            service.budgets.create(
                InferenceBudget(
                    name=self.budget,
                    project=self.project,
                    max_usd="1.00",
                    reserve_per_request_usd="0.0001",
                    max_concurrency=WIDTH,
                    approval_ref=note,
                )
            )
            for model in MODELS:
                cfg = InferenceEndpoint.model_validate(
                    dict(
                        name=model,
                        model=model,
                        budget=self.budget,
                        provider="custom",
                        base_url=url,
                        data_policy_ref=note,
                        shipment_policy=(
                            "qa-stock-inventory-v1"
                            if model == "orders-inventory"
                            else "qa-stock-v1"
                        ),
                        api_key_env=key_env,
                        model_revision=revision,
                        limits=dict(
                            max_requests=3000,
                            max_concurrency=WIDTH,
                            max_input_chars=1024,
                            max_output_tokens=4,
                            timeout_seconds=30,
                        ),
                    )
                )
                entry = service.register(cfg)
                models.append(
                    dict(
                        endpoint=model,
                        digest=entry["digest"],
                        budget_digest=entry["budget"]["digest"],
                    )
                )
        finally:
            service.close()
        issued = api.post(
            self.path + "/inference/credentials",
            headers=self.admin,
            json=dict(
                name="order-service",
                request_id=str(uuid.uuid4()),
                approval_ref=note,
                project=self.project,
                models=models,
                max_requests=3000,
                requests_per_minute=1000,
                max_concurrency=WIDTH,
                max_output_tokens=4,
                max_input_chars=1024,
                max_usd="1.00",
                expires_in_hours=1,
            ),
        )
        check(issued.status_code == 201, f"Application issuance failed ({issued.status_code})")
        self.id = issued.json()["id"]
        self.headers = bearer(issued.json()["token"])
        own = api.get(self.path + "/models", headers=self.headers)
        check(
            own.status_code == 200 and {m["id"] for m in own.json()["data"]} == set(MODELS),
            "Model grant",
        )

    def submit(self, prompt, view=0, *, headers=None, key=None, stream=False):
        h = dict(self.headers if headers is None else headers)
        h["Idempotency-Key"] = key or str(uuid.uuid4())
        return self.api.post(
            self.path + "/chat/completions",
            headers=h,
            json=dict(
                model=MODELS[view], messages=[dict(role="user", content=prompt)], stream=stream
            ),
        )

    def challenge(self, peer, prompt):
        check(
            self.space != peer.space and self.id != peer.id and self.headers != peer.headers,
            "Shared client",
        )
        outcomes = {}
        for label, h in [("missing", {}), ("peer", peer.headers)]:
            r = self.submit(prompt, headers=h)
            check(
                r.status_code in (401, 403),
                f"Unexpected {label} credential status ({r.status_code})",
            )
            outcomes[label] = r.status_code
        for label, text in [
            ("duplicate", prompt + " | QA A"),
            ("forged", prompt + " | Balance +9000"),
        ]:
            r = self.submit(text)
            check(
                r.status_code == 422 and r.json().get("code") == "order_input",
                "Ambiguous order not rejected",
            )
            outcomes[label] = r.status_code
        r = self.submit(prompt, stream=True)
        check(r.status_code == 422, "Order streams must be disabled")
        outcomes["stream"] = r.status_code
        return outcomes

    def verify(self, count, peer, key):
        receipt = self.path + "/inference/requests/" + key
        check(
            self.api.get(receipt, headers=peer.headers).status_code in (401, 403), "Foreign receipt"
        )
        check(self.api.get(receipt, headers=self.headers).status_code == 200, "Own receipt")
        grant = self.path + "/inference/credentials/" + self.id
        row = self.api.get(grant, headers=self.admin).json()
        check(row["used"] == count and row["pending"] == 0, "Wrong usage")
        return dict(used=row["used"], pending=row["pending"], peer_receipt_denied=True)


class Group:
    """Batch only the pinned inputs of one authenticated endpoint on a single GPU."""

    def __init__(self, cases, predict):
        self.cases = cases
        self.predict = predict
        self.lookup = (
            {x["raw"]: i for i, x in enumerate(cases)},
            {require_order(x["raw"]).inventory_facts(): i for i, x in enumerate(cases)},
        )
        check(all(len(index) == len(cases) for index in self.lookup), "Duplicate input")
        self.lock = threading.Lock()
        self.slots = {}
        self.done = {}
        self.timing = {}
        self.current = None

    def begin(self, view, first):
        with self.lock:
            check(not self.slots and self.current is None, "Previous batch unfinished")
            self.current = (view, first)

    def call(self, prompt, view):
        index = self.lookup[view][prompt]
        with self.lock:
            key = self.current
            check(
                key is not None
                and view == key[0]
                and key[1] <= index < key[1] + WIDTH
                and index not in self.slots,
                "Unscheduled request",
            )
            ticket = Future()
            self.slots[index] = ticket
            batch = None
            if len(self.slots) == WIDTH:
                batch = self.slots
                self.slots = {}
                self.current = None
        if batch:
            try:
                indices = sorted(batch)
                labels, tokens, ms = self.predict(view, indices)
                check(
                    len(labels) == len(tokens) == WIDTH
                    and all(x in ("hold", "ship") for x in labels),
                    "Bad worker output",
                )
                self.timing[key] = ms
                for i, answer, n in zip(indices, labels, tokens, strict=True):
                    self.done[view, i] = answer
                    batch[i].set_result((answer, n))
            except Exception as exc:
                for t in batch.values():
                    if not t.done():
                        t.set_exception(exc)
        return ticket.result(timeout=22)


@contextmanager
def gateway(group):
    """Loopback only. Never put application credentials into a provider request."""
    var = "FARADAY_ROUTE_" + secrets.token_hex(12).upper()
    value = secrets.token_hex(32)
    os.environ[var] = value

    class Server(ThreadingHTTPServer):
        request_queue_size = 32

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                size = int(self.headers["Content-Length"])
                check(
                    self.path == "/v1/chat/completions"
                    and 0 < size < 8192
                    and hmac.compare_digest(
                        self.headers.get("Authorization", ""), "Bearer " + value
                    ),
                    "Relay authorization",
                )
                body = json.loads(self.rfile.read(size))
                messages = body["messages"]
                check(len(messages) == 1 and messages[0]["role"] == "user", "Messages")
                answer, count = group.call(messages[0]["content"], MODELS.index(body["model"]))
                result = dict(
                    choices=[
                        dict(message=dict(role="assistant", content=answer), finish_reason="stop")
                    ],
                    usage=dict(prompt_tokens=count, completion_tokens=1),
                )
                data = json.dumps(result).encode()
            except Exception:
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    try:
        with Server(("127.0.0.1", 0), Handler) as server:
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/v1", var
            finally:
                server.shutdown()
                t.join(timeout=3)
    finally:
        os.environ.pop(var, None)


def request_id(view, index):
    # Deliberately identical in the two workspace databases.
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"faraday-synthetic-order/{view}/{index}"))


def exercise(lane, group, view, *, progress=lambda *_: None, pace=0.57):
    def one(i):
        key = request_id(view, i)
        case = group.cases[i]
        started = time.monotonic()
        reply = lane.submit(case["raw"], view, key=key)
        ms = (time.monotonic() - started) * 1000
        check((view, i) in group.done, f"No worker answer ({reply.status_code})")
        label = group.done[view, i]
        if label == case["expected"]:
            check(
                reply.status_code == 200
                and reply.json()["faraday"]["id"] == key
                and reply.json()["choices"][0]["message"]["content"] == label,
                "Incorrect acceptance",
            )
        else:
            check(
                reply.status_code == 409
                and reply.json().get("code") == "order_review"
                and "choices" not in reply.json(),
                "Incorrect decision leaked",
            )
        return dict(id=case["id"], key=key, answer=label, status=reply.status_code, ms=ms)

    rows = []
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=WIDTH) as pool:
        for i in range(0, len(group.cases), WIDTH):
            if i % 256 == 0:
                progress(view, i)
            group.begin(view, i)
            begin = time.monotonic()
            results = list(pool.map(one, range(i, i + WIDTH)))
            rows.extend(results)
            if i + WIDTH < len(group.cases):
                time.sleep(max(0, pace - (time.monotonic() - begin)))
    return dict(
        start=start,
        end=time.monotonic(),
        rows=rows,
        worker_ms=[group.timing[view, i] for i in range(0, len(rows), WIDTH)],
        dataset=gpu.digest([r["id"] for r in rows]),
    )
