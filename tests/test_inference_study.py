import json
import subprocess
from threading import Event
from time import sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.config import Settings
from faraday_compute.efficiency import runs
from faraday_compute.efficiency.archive import archive
from faraday_compute.efficiency.study import digest, labels, load_study, summarize

URL = "/v1/operator/inference-study"


@pytest.fixture
def study(tmp_path, monkeypatch):
    folder = tmp_path / "study"
    folder.mkdir()
    monkeypatch.setenv("FARADAY_INFERENCE_STUDY", str(folder))
    settings = Settings(data_dir=tmp_path / "db", token="a" * 32)
    prompts = folder / "prompts.jsonl"
    answers = folder / "answers.jsonl"
    prompts.write_text('{"id":"x","input":"private case"}\n{"id":"y","input":"another case"}\n')
    answers.write_text('{"id":"y","expected":"hold"}\n{"id":"x","expected":"ship"}\n')
    runs.save(
        folder / "study.json",
        dict(
            tenant=settings.tenant,
            evidence_kind="synthetic",
            backend="cuda",
            hourly_usd=3.6,
            prompts_sha256=digest(prompts),
            answers_sha256=digest(answers),
            checkpoints=[
                dict(
                    name="test",
                    base=str(tmp_path),
                    base_sha256="a" * 64,
                    adapter=str(tmp_path),
                    weights_sha256="b" * 64,
                    config_sha256="c" * 64,
                )
            ],
        ),
    )
    return folder, settings


def receipt():
    return dict(
        device="test",
        compute="bfloat16",
        bits=16,
        load_s=1,
        weight_bytes=1024,
        repeat=1,
        result=dict(
            width=4,
            mode="prefix",
            seconds=0.2,
            prompt_tokens=20,
            batches=[dict(seconds=0.15, rows=2, kv_reuse=3, padding=1)],
            answers=[
                dict(output="SHIP ", tokens=2, stop=True, batch=0),
                dict(output="ship", tokens=2, stop=True, batch=0),
            ],
        ),
    )


def test_cost_counts_a_batch_once_and_rejects_incomplete_output(study):
    folder, settings = study
    config, _ = load_study(folder, settings.tenant)
    expected = labels(folder, config)
    assert expected == ["ship", "hold"]
    raw = receipt()["result"]
    got = summarize(raw, expected, 3.6)
    assert got["correct"] == got["false_ship"] == 1
    assert got["p50_ms"] == got["p95_ms"] == 150
    assert got["usd_per_1000"] == pytest.approx(0.1)
    assert got["usd_per_1000_correct"] == pytest.approx(0.2)
    assert got["usd_per_million_tokens"] == pytest.approx(200 / 24)
    raw["answers"][0]["stop"] = False
    got = summarize(raw, expected, None)
    assert got["correct"] == 0 and got["truncated"] == 1 and got["usd_per_1000"] is None
    raw["answers"].pop()
    with pytest.raises(ValueError):
        summarize(raw, expected, 1)
    (folder / "prompts.jsonl").write_text("changed")
    with pytest.raises(ValueError):
        labels(folder, config)


def test_local_only_and_locked(study, monkeypatch):
    folder, settings = study
    release = Event()

    def worker(folder, tenant, job, bits, fd):
        if bits == 4:
            raise subprocess.CalledProcessError(1, ["worker"])
        release.wait(5)
        (job / "receipts.jsonl").write_text(json.dumps(receipt()) + "\n")

    monkeypatch.setattr(runs, "work", worker)
    with TestClient(create_app(settings)) as api:
        assert api.get(URL).status_code == 401
        api.headers["Authorization"] = "Bearer " + settings.token
        snapshot = api.get(URL).json()
        assert snapshot["models"] == ["test"] and snapshot["count"] == 2
        v = dict(bits=16, mode="prefix", width=4)
        payload = dict(
            id=str(uuid4()),
            study=snapshot["study"],
            model="test",
            approved=True,
            repeats=1,
            variants=[v, dict(v, bits=4)],
        )
        for change in (dict(model="wrong"), dict(study="0" * 64), dict(approved=False)):
            assert api.post(URL, json={**payload, **change}).status_code == 409
        for change in (dict(command="no"), dict(variants=[v, v]), dict(repeats=6)):
            assert api.post(URL, json={**payload, **change}).status_code == 422
        try:
            assert api.post(URL, json=payload).status_code == 202
            assert api.post(URL, json=dict(payload, id=str(uuid4()))).status_code == 409
            assert api.get(URL).json()["runs"][0]["state"] == "running"
        finally:
            release.set()
        for _ in range(100):
            data = api.get(URL)
            run = data.json()["runs"][0]
            if run["state"] != "running":
                break
            sleep(0.01)
        assert run["state"] == "partial" and run["failed_bits"] == [4]
        assert run["rows"][0]["correct"] == 1
        for secret in ("private case", "SHIP ", str(folder.parent), "answers", "worker.log"):
            assert secret not in data.text
        assert api.post(URL, json=payload).status_code == 409


def test_tenant_and_stale_reads(study):
    folder, _ = study
    assert not runs.overview(None, "demo")["available"]
    with pytest.raises(ValueError):
        runs.overview(folder, "other")
    _, stamp = load_study(folder, "demo")
    job, info = runs.new_run(folder, uuid4(), stamp, "local")
    runs.save(job / "summary.json", info)
    assert runs.overview(folder, "demo")["runs"][0]["state"] == "interrupted"
    runs.save(job / "summary.json", dict(info, study="e" * 64))
    assert not runs.overview(folder, "demo")["runs"]


def test_archive_is_bound_to_exact_corpus_and_checkpoint(study):
    folder, _ = study
    config, _ = load_study(folder, "demo")
    settings = folder / "settings.json"
    trace = folder / "replay.json"
    params = dict(
        digests={
            "adapter_config.json": "c" * 64,
            "adapter_model.safetensors": "b" * 64,
            "prompts.jsonl": config.prompts_sha256,
        },
        base_sha256="a" * 64,
        max_tokens=8,
    )
    runs.save(settings, params)
    entry = receipt()
    del entry["device"], entry["compute"]
    data = dict(
        settings=digest(settings),
        base="a" * 64,
        adapter="b" * 64,
        compute="bfloat16",
        hardware="test",
        passes=[entry],
        errors=[],
    )
    runs.save(trace, data)

    def install():
        archive(folder, "demo", "test", settings, trace, 3.6, 40)

    install()
    assert runs.overview(folder, "demo")["runs"][0]["state"] == "partial"
    assert runs.overview(folder, "demo")["runs"][0]["job_usd"] == pytest.approx(0.04)
    with pytest.raises(FileExistsError):
        install()
    runs.save(trace, dict(data, passes=[entry, entry]))
    with pytest.raises(ValueError):
        install()
    params["digests"]["prompts.jsonl"] = "0" * 64
    runs.save(settings, params)
    runs.save(trace, dict(data, settings=digest(settings)))
    with pytest.raises(ValueError):
        install()


def test_reserve_output_for_actual_batch_and_split_before_overflow():
    from faraday_compute.efficiency.plan import batches

    for width, maximum in [(128, 64), (64, 128)]:
        rows = [[1] * 32] * width
        blocks = list(batches(rows, width, "decode", output=maximum))
        assert len(blocks) > 1
        assert sum(len(b.indices) for b in blocks) == width
        assert all(len(b.indices) * (32 + maximum) <= 8192 for b in blocks)
        assert len(list(batches(rows[:1], width, "prefix", output=maximum))) == 1


def test_full_replay_import_needs_each_expected_pass_and_completion(study):
    folder, _ = study
    config, _ = load_study(folder, "demo")
    settings = folder / "settings.json"
    runs.save(
        settings,
        dict(
            digests={
                "adapter_config.json": "c" * 64,
                "adapter_model.safetensors": "b" * 64,
                "prompts.jsonl": config.prompts_sha256,
            },
            base_sha256="a" * 64,
            max_tokens=8,
        ),
    )
    rows = []

    def add(b, w, m, i):
        row = receipt()
        del row["device"], row["compute"]
        row.update(bits=b, repeat=i)
        row["result"].update(mode=m, width=w)
        if w == 1:
            row["result"]["batches"] = [dict(rows=1, seconds=0.08, kv_reuse=0, padding=0)] * 2
            row["result"]["answers"][1]["batch"] = 1
        rows.append(row)

    add(16, 1, "decode", 1)
    for i in (1, 2):
        add(16, 16, "off", i)
        for bits in (16, 8, 4):
            for width in (16, 32):
                for mode in ("prefix", "decode"):
                    add(bits, width, mode, i)
            add(bits, 32, "sorted", i)

    def verify(want, **extra):
        trace = folder / "full.json"
        runs.save(
            trace,
            dict(
                settings=digest(settings),
                base="a" * 64,
                adapter="b" * 64,
                compute="bfloat16",
                hardware="test",
                passes=rows,
                errors=[],
                **extra,
            ),
        )
        identifier = archive(folder, "demo", "test", settings, trace, 3.6, 40)
        found = next(
            item for item in runs.overview(folder, "demo")["runs"] if item["id"] == str(identifier)
        )
        assert found["state"] == want

    verify("completed")
    verify("partial", complete=True)
    for i in (1, 2):
        for width in (64, 128):
            for mode in ("decode", "prefix", "sorted"):
                add(16, width, mode, i)
    verify("completed", complete=True)
    params = json.loads(settings.read_bytes())
    runs.save(settings, dict(**params, mixed_decode=True))
    verify("partial", complete=True)
    for bits in (16, 8, 4):
        for mode in ("compact", "adaptive"):
            for i in (1, 2):
                add(bits, 32, mode, i)
    verify("completed", complete=True)
    verify("partial")
    runs.save(settings, dict(**params, mixed_decode=True, grouped_prefill=True))
    verify("partial", complete=True)
    for bits in (16, 8, 4):
        for i in (1, 2):
            add(bits, 32, "grouped", i)
    verify("completed", complete=True)
    del rows[-18:]
    runs.save(settings, params)
    verify("partial", complete=False)
    rows.pop()
    verify("partial", complete=True)


def test_finished_work_excludes_prefill_and_keeps_pricing():
    raw = receipt()["result"]
    raw["answers"][0]["tokens"] = 1
    raw["answers"][1]["tokens"] = 4
    labels = ["ship", "hold"]
    dense = summarize(raw, labels, 1)
    assert (dense["decode_steps"], dense["finished_steps"]) == (6, 3)
    for mode in ("compact", "adaptive", "grouped"):
        active = summarize(dict(raw, mode=mode), labels, 1)
        assert (active["decode_steps"], active["finished_steps"]) == (3, 0)
        assert active["usd_per_million_tokens"] == dense["usd_per_million_tokens"]


def test_terminal_summary_lock_handoff_is_bounded(tmp_path, monkeypatch):
    path = tmp_path / ".gpu.lock"
    with path.open("a") as finishing, path.open("a") as next_job, path.open("a") as extra:
        runs._claim(finishing)
        pauses = []

        def handoff(delay):
            pauses.append(delay)
            finishing.close()

        monkeypatch.setattr(runs.time, "sleep", handoff)
        runs._claim(next_job)
        assert len(pauses) == 1
        with pytest.raises(runs.Busy):
            runs._claim(extra)
        assert len(pauses) == 4 and sum(pauses) < 0.05


@pytest.mark.parametrize("recover", [False, True])
@pytest.mark.parametrize("repeats,expected", [(1, "completed"), (2, "partial")])
def test_publish_after_gpu_release(study, monkeypatch, recover, repeats, expected):
    folder, settings = study
    config, stamp = load_study(folder, settings.tenant)
    req = runs.Request(
        id=uuid4(),
        study=stamp,
        model="test",
        approved=True,
        repeats=repeats,
        variants=[dict(bits=16, mode="prefix", width=4)],
    )
    job, info = runs.new_run(folder, req.id, stamp, "local")
    runs.save(job / "summary.json", info)

    def worker(folder, tenant, job, bits, fd):
        (job / "receipts.jsonl").write_text(json.dumps(receipt()) + "\n")

    def state():
        return runs.overview(folder, settings.tenant, req.id)["runs"][0]["state"]

    monkeypatch.setattr(runs, "work", worker)
    with runs.locked(folder) as handle:

        class Handoff:
            fileno = handle.fileno

            def close(self):
                # Pause either side of release without depending on a scheduler or sleep.
                assert state() == "running"
                handle.close()
                if recover:
                    assert state() == expected

        runs.execute(folder, job, req, config, labels(folder, config), info, Handoff())
    assert state() == expected
    with runs.locked(folder):
        assert state() == expected
