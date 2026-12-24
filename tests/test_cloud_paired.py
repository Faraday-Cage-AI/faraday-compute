"""Exercise the admission and scoring paths without contacting providers."""

import copy
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    paths.syspath_prepend(str(Path(__file__).resolve().parent))
    from scoped_outages import SharedTable
    from test_cloud_isolated_switch import witness

    from deploy.aws.cloud import package
    from deploy.qualification import (
        gpu,
        order_boundary,
        order_study,
        outage,
        shade_node,
        worker_proof,
    )
    from deploy.qualification import (
        paired_orders as orders,
    )
    from deploy.qualification import (
        paired_run as run,
    )


def test_proof_enforced_before_accepting_output(monkeypatch):
    proof = dict(witness("shadeform")["isolation"], network_namespace="loopback-only")
    assert shade_node.require_isolation(proof) == proof
    for field in proof:
        broken = proof.copy()
        del broken[field]
        with pytest.raises(RuntimeError):
            shade_node.require_isolation(broken)
    for changes in (
        {"uid": True},
        {"effective_capabilities": False},
        {"network_namespace": "default"},
        {"provider_env": True},
        {"denied": 1},
    ):
        with pytest.raises(RuntimeError):
            shade_node.require_isolation(dict(proof, **changes))
    monkeypatch.setattr(worker_proof.os, "unshare", lambda mode: None, raising=False)
    monkeypatch.setattr(worker_proof.os, "CLONE_NEWNET", 0, raising=False)
    monkeypatch.setattr(worker_proof.os, "readlink", lambda _: "same")
    with pytest.raises(RuntimeError):
        worker_proof.private_network()


def test_release_bundles_fence(tmp_path):
    ui = tmp_path / "ui"
    (ui / "_app/immutable").mkdir(parents=True)
    (ui / "200.html").write_text("test")
    package.package(ui, tmp_path / "package.zip")
    with zipfile.ZipFile(tmp_path / "package.zip") as f:
        for name in ("worker_egress", "worker_proof", "shade_node"):
            body = f.read("deploy/qualification/" + name + ".py")
            path = Path(
                "src/faraday_compute" if name == "worker_egress" else "deploy/qualification"
            ) / (name + ".py")
            assert body == path.read_bytes()


def test_no_prior_groups_or_cross_tenant_groups():
    _, panels = order_boundary.prepare()
    used = order_boundary.previous_groups()
    for group in panels.values():
        used.update(order_study.pair(x["raw"]) for x in group)
    order_boundary.practice(used)
    order_boundary.fresh(used, 2612231846)
    a, b = [orders.panels(p) for p in orders.SEEDS]
    assert a["matched"] == b["matched"]
    for group in (a["matched"], a["private"], b["private"]):
        keys = {order_study.pair(x["raw"]) for x in group}
        assert len(keys) == orders.COUNT and not used & keys
        assert all("Balance" not in x["raw"] for x in group)
        assert sum(x["answer"] == "hold" for x in group) == orders.COUNT // 2
        used.update(keys)


def test_projection_and_request_allowlist():
    parts = [bytes(81920), bytes(32768)]
    key = orders.recovered_orders.ck.digest(b"".join(parts))
    data = orders.projection_inputs(
        "modal", {"aws": {"before": "0" * 64}, "modal": {"after": key}}, {"modal": parts}
    )
    assert orders.decode(data) == parts
    with pytest.raises(ValueError):
        orders.decode(dict(data, updated="7" * 64))
    msg = dict(id="f" * 32, binding="b" * 64, panel="private", view="raw", indices=list(range(16)))
    assert orders.indices(msg) == list(range(16))
    for change in (
        dict(indices=[0] * 16),
        dict(indices=list(range(1024, 1040))),
        dict(text="user"),
        dict(view="other"),
        dict(panel="peer"),
    ):
        with pytest.raises(ValueError):
            orders.indices(dict(msg, **change))


def original():
    return {
        view: dict(labels=["hold"] * orders.COUNT, batch_ms=[2.0] * (orders.COUNT // orders.WIDTH))
        for view in orders.VIEWS
    }


def test_missing_or_incomplete_original_scores_rejected():
    data = orders.panels("modal")["matched"]
    for invalid in (
        None,
        {},
        {"balance": original()["balance"]},
        dict(original(), balance={}),
        dict(original(), raw=dict(original()["raw"], labels=["ship"])),
        dict(original(), balance=dict(original()["balance"], batch_ms=[float("nan")] * 64)),
    ):
        with pytest.raises(ValueError):
            run.original_scores(data, invalid)


def test_sustained_skewed_clients_never_skip_indices(monkeypatch):
    # Hold the first client on each GPU until a fast peer has started the next lap.
    expired = threading.Event()
    monkeypatch.setattr(
        run, "time", SimpleNamespace(monotonic=lambda: 2.0 if expired.is_set() else 0.0)
    )

    def request(call, panel, view, i):
        if i == 0:
            assert expired.wait(5)
        if i == 65:
            expired.set()
        return {"index": i}

    work = {p: SimpleNamespace(request=request) for p in orders.SEEDS}
    results = run.phase(work, None, "private", "raw", 1)
    assert max(map(len, results.values())) >= 66
    for batches in results.values():
        assert len(batches) >= 64
        assert [r["index"] for r in batches] == list(range(len(batches)))


def test_concurrent_tenants_share_keys_but_never_replies(monkeypatch):
    monkeypatch.setattr(run, "SECONDS", 0)
    table = SharedTable()
    registry = table.registry()
    work = {}
    for p in orders.SEEDS:
        response = witness(p)
        if p == "shadeform":
            response["isolation"]["network_namespace"] = "loopback-only"
        checkpoint = gpu.digest(p)
        fixture = gpu.digest(orders.panels(p))
        response.update(
            fixture=fixture,
            binding=gpu.digest([p, fixture, checkpoint]),
            checkpoint=checkpoint,
            historical=dict(labels=outage.identity()[1], batch_ms=[3.0] * 6),
            original=original(),
        )
        work[p] = run.Workspace(
            p, "gpu-" + p, response, checkpoint, int(time.time()) + 120, registry
        )

    def call(p, q, timeout):
        time.sleep(0.001)
        w = work[p]
        rows = [w.panels[q["panel"]][i] for i in orders.indices(q)]
        return dict(
            **w.identity,
            id=q["id"],
            view=q["view"],
            answers=[r["answer"] for r in rows],
            inputs=gpu.digest([r["id"] for r in rows]),
            ms=1.0,
        )

    saved = {}
    result = run.run(work, call, registry, lambda *args: None, saved.__setitem__)
    assert all(a["peer_blocked"] for a in result["checks"].values())
    for p in work:
        for view in orders.VIEWS:
            baseline = result["baseline"][p][view]
            assert baseline["correct"] == 512 and baseline["batch_p95_ms"] == 2.0
    for v in result["phases"].values():
        assert v["shared_ids"] == 64 and v["overlap"] > 0
        assert all(x["first_pass"]["correct"] == 1024 for x in v["results"].values())
    blocks = saved["private-raw.json"]
    other = work["modal"]
    rows = copy.deepcopy(blocks["modal"])
    rows[0] = blocks["shadeform"][0]
    with pytest.raises(ValueError):
        run.summarize(rows, other.panels["private"], other.binding, "private", "raw")
    for p, w in work.items():
        assert w.pool.release_provider(p, lambda grant: True)
    assert len(table.state) == 2 and all(
        x["state"]["S"] == "released" for x in table.state.values()
    )
