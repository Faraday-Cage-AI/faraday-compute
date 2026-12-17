import asyncio
import json
from uuid import uuid4

import pytest
from test_inference_study import receipt
from test_inference_study import study as study
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.efficiency import operands, record_cpu, records, runs
from faraday_compute.efficiency.study import (
    Request,
    digest,
    labels,
    load_study,
    questions,
    summarize,
)

DOCS = [
    "Order AB-18493 revised 20 shipped 3 boxes of 4",
    "Repair AB-20031 corrected 20 passed 8",
    "Inspection QA-30001 rejects 13 false 2 tolerance 11",
    "Parts PM-20319 request 10 free 7 returns 3",
]


def linefile(folder, name, rows):
    file = folder / f"{name}.jsonl"
    file.write_text("".join(json.dumps(x) + "\n" for x in rows))
    return digest(file)


def examples():
    for i in range(32):
        op = records.OPERATIONS[i % 4]
        data = [
            "repair corrected A passed 3",
            "order revised A shipped 3 boxes of 2",
            "inspection rejects A false 2 tolerance 8",
            "parts request A free 1 returns 4",
        ][i % 4]
        yield dict(
            id=f"fit{i}",
            input=f"TR-{40000 + i} {data.replace('A', str(21 + i))}",
            operation=op,
            slots=[0, 1] if i % 4 == 0 else [0, 1, 2],
        )


def install(folder):
    config = json.loads((folder / "study.json").read_text())
    config["operations_sha256"] = linefile(folder, "operations", examples())
    config["prompts_sha256"] = linefile(
        folder, "prompts", [dict(id=str(i), input=x) for i, x in enumerate(DOCS)]
    )
    config["answers_sha256"] = linefile(
        folder,
        "answers",
        [
            dict(
                id=str(i),
                task=op,
                expected=json.dumps(dict(id=text.split()[1], units=n, yes_no=answer)),
            )
            for i, (text, op, n, answer) in enumerate(
                zip(
                    DOCS,
                    ["shipment", "repair", "inspection", "parts"],
                    [8, 12, 11, 0],
                    ["yes", "yes", "no", "no"],
                    strict=True,
                )
            )
        ],
    )
    config.update(hourly_usd=None, max_tokens=64)
    runs.save(folder / "study.json", config)


def test_document_plans_require_valid_slots_and_exact_fields(study):
    folder, settings = study
    install(folder)
    cfg, _ = load_study(folder, settings.tenant)
    expected = labels(folder, cfg)
    assert len(expected) == 4
    for r, t in zip(DOCS, expected, strict=True):
        rec = records.Record.parse(r)
        assert rec.execute(t.task, [0, 1] if t.task == "repair" else [0, 1, 2]) == t.answer
        for args in ([0, 0], [False, 1], [0, -1], [2, 4], [0, 1.0]):
            assert rec.execute("repair", args) is None
    for doc in (
        "no ID 1 2",
        "XY-98411 1",
        "XY-98411 1 -2",
        "XY-98411 1 2.3",
        "XY-98411 1 2 AB-90501",
    ):
        with pytest.raises(ValueError):
            records.Record.parse(doc)
    good = expected[0].answer
    assert records.parse_answer(json.dumps(good, indent=2)) == good
    for bad in (
        dict(good, units=True),
        dict(good, units=8.0),
        dict(good, extra=1),
        dict(good, yes_no=True),
    ):
        assert records.parse_answer(json.dumps(bad)) is None
    assert records.parse_answer('{"id":"AB-18493","units":2,"units":8,"yes_no":"yes"}') is None
    result = receipt()["result"]
    result["answers"] = [
        dict(batch=0, output=json.dumps(good), tokens=0, stop=True) for _ in expected
    ]
    result["batches"][0]["rows"] = 4
    result.update(mode="operands")
    summary = summarize(result, expected, 2)
    assert summary["correct"] == 1 and summary["worst_task_accuracy"] == 0
    assert summary["documents"]["shipment"] == dict(count=1, correct=1)
    assert summary["wording"] == {"known": dict(count=4, correct=1)}
    assert summary["generated_tokens"] == 0 and summary["usd_per_million_tokens"] is None
    counts = dict(result, encoded_words=18, reused_words=6)
    assert summarize(counts, expected, 2)["reused_words"] == 6
    for bad in (-1, None, True, "term", 3_001):
        with pytest.raises(ValueError, match="word counts"):
            summarize(dict(counts, reused_words=bad), expected, 2)
    result["mode"] = "grouped"
    with pytest.raises(ValueError):
        summarize(result, expected, 2)
    for x in result["answers"]:
        x["tokens"] = 14
    assert summarize(result, expected, 2)["correct"] == 1
    result["answers"][0]["stop"] = False
    assert summarize(result, expected, 2)["correct"] == 0


def test_wording_uses_only_training_bodies_and_counts_errors():
    fit = [
        (records.Record.parse("secret intro\n---\nTR-40000 repaired 5 passed 2"), "repair", [0, 1])
    ]
    prompts = [
        dict(id="r1", input="ignored term\n---\nRK-11000 REPAIRED 10, passed 7"),
        dict(id="r2", input="RK-11001 secret 5 passed 4"),
    ]
    answers = [
        dict(
            id=r["id"],
            task="repair",
            expected=json.dumps(records.Record.parse(r["input"]).execute("repair", [0, 1])),
        )
        for r in prompts
    ]
    refs = records.references(answers[::-1], prompts, fit)
    scores = records.breakdown([refs[0].answer, None], refs)
    assert scores["wording"] == {"known": dict(count=1, correct=1), "new": dict(count=1, correct=0)}


def test_fit_is_pinned_and_inputs_separate(study):
    folder, settings = study
    cfg, stamp = load_study(folder, settings.tenant)
    fields = dict(
        id=uuid4(),
        study=stamp,
        model="test",
        repeats=1,
        approved=True,
        variants=[dict(mode="operands", width=8, bits=4)],
    )
    for depth in (None, 3, 6, 10, 15):
        with pytest.raises(ValueError, match="one layer"):
            Request(**fields, document_layers=depth, field_kernel="compact")
    compact = Request(**fields, document_layers=1, field_kernel="compact")
    entry = dict(document_layers=1, total_layers=36, field_kernel="compact")
    runs.check_head(compact, entry)
    attention = Request(**fields, document_layers=1, field_kernel="attention")
    with pytest.raises(ValueError, match="kernel"):
        runs.check_head(attention, entry)
    runs.check_head(attention, dict(entry, field_kernel="attention"))
    phrase = Request(**fields, document_layers=1, field_kernel="phrases")
    with pytest.raises(ValueError, match="kernel"):
        runs.check_head(phrase, entry)
    runs.check_head(phrase, dict(entry, field_kernel="phrases"))
    with pytest.raises(ValueError):
        Request(**fields, document_layers=1, field_kernel=True)
    with pytest.raises(ValueError, match="kernel"):
        runs.check_head(compact, dict(document_layers=1, total_layers=36))
    with pytest.raises(ValueError, match="kernel"):
        runs.check_head(Request(**fields, document_layers=1), entry)
    shorter = Request(**fields, document_layers=3)
    runs.check_head(shorter, {"document_layers": 3, "total_layers": 36})
    with pytest.raises(ValueError, match="depth"):
        runs.check_head(shorter, {"document_layers": 1, "total_layers": 36})
    with pytest.raises(ValueError, match="only extract"):
        Request(**dict(fields, variants=[dict(mode="off", width=4, bits=4)]), document_layers=3)
    with pytest.raises(ValueError, match="16 rows"):
        Request(**dict(fields, variants=[dict(mode="operands", width=32, bits=4)]))
    with pytest.raises(ValueError):
        Request(**fields, calibrate=True)
    with pytest.raises(ValueError):
        runs.start(folder, settings.tenant, Request(**fields))
    install(folder)
    cfg, stamp = load_study(folder, settings.tenant)
    held = questions(folder, cfg)
    data = records.training(folder, cfg, held)
    assert len(data) == 32
    for text in [next(examples())["input"].replace("40000", "77777"), "TR-40000 altered 6 7"]:
        with pytest.raises(ValueError, match="overlapping"):
            records.training(folder, cfg, [dict(id="test", input=text)])
    (folder / "operations.jsonl").write_text("changed")
    with pytest.raises(ValueError):
        records.training(folder, cfg, held)


def test_real_span_fit_and_distinct_roles():
    np = pytest.importorskip("numpy")
    rows = [(records.Record.parse(x["input"]), x["operation"], x["slots"]) for x in examples()]
    # Known vectors exercise separate operation and field projections.
    values = []
    for record, op, _slots in rows:
        values.append(np.eye(4)[records.OPERATIONS.index(op)])
        for i in range(len(record.numbers)):
            values.extend([np.eye(4)[i]] * 3)
    values = np.array(values, dtype=np.float32)
    weights = operands.fit(rows, values)
    assert operands.predict(weights, [r for r, _, _ in rows], values) == [
        r.execute(op, slots) for r, op, slots in rows
    ]


def test_mcp_document_readout_is_pinned_and_scoped(study, monkeypatch):
    folder, settings = study
    install(folder)

    def worker(folder, tenant, job, bits, fd):
        cfg, _ = load_study(folder, tenant)
        held = questions(folder, cfg)
        fit = records.training(folder, cfg, held)
        entry = receipt()
        entry.update(document_layers=1, total_layers=36, field_kernel="compact")
        entry.update(
            reader=record_cpu.control(job, fit, DOCS), fit_s=0.4, fit_examples=len(fit), bits=bits
        )
        raw = entry["result"]
        raw["batches"][0]["rows"] = len(DOCS)
        raw.update(
            mode="operands",
            answers=[dict(output="null", tokens=0, batch=0, stop=True) for _ in held],
        )
        (job / "receipts.jsonl").write_text(json.dumps(entry) + "\n")

    monkeypatch.setattr(runs, "work", worker)

    async def exercise():
        async with stdio(api, settings) as client:
            index = await tool(client, "inference_study")
            assert index["can_extract"]
            assert not index.get("can_use_glossary")
            await refused(
                client,
                "quote_local_documents",
                model="test",
                bits=4,
                width=4,
                compare_generation=False,
                document_layers=10,
                field_kernel="glossary",
            )
            args = dict(model="test", bits=4, width=4, compare_generation=False)
            await refused(client, "quote_local_documents", **dict(args, model="canary"))
            await refused(
                client,
                "quote_local_documents",
                **dict(args, compare_generation=True, document_layers=3),
            )
            preview = await tool(client, "quote_local_documents", **args, document_layers=3)
            assert preview["parameters"]["document_layers"] == 3
            await refused(
                client, "quote_local_documents", **args, field_kernel="compact", document_layers=3
            )
            q = await tool(
                client, "quote_local_documents", **args, document_layers=1, field_kernel="compact"
            )
            assert q["parameters"]["field_kernel"] == "compact"
            await refused(
                client, "quote_local_documents", **args, document_layers=3, field_kernel="phrases"
            )
            ph = await tool(
                client, "quote_local_documents", **args, document_layers=1, field_kernel="phrases"
            )
            assert ph["parameters"]["field_kernel"] == "phrases"
            assert ph["approval_digest"] != q["approval_digest"]
            bank = await tool(
                client,
                "quote_local_documents",
                **args,
                document_layers=1,
                field_kernel="dictionary",
            )
            assert bank["parameters"]["field_kernel"] == "dictionary"
            assert bank["approval_digest"] != ph["approval_digest"]
            assert q["total_hold_usd"] == "0.000000" and q["passes"] == 1
            await refused(client, "start_local_documents", **approval(q, approved=False))
            job = await tool(client, "start_local_documents", **approval(q))
            await refused(client, "start_local_documents", **approval(q))
            for _ in range(100):
                data = await tool(client, "inference_study", run_id=job["run_id"])
                if data["run"]["state"] != "running":
                    break
                await asyncio.sleep(0.02)
            assert data["run"]["state"] == "completed"
            assert data["run"]["field_kernel"] == data["items"][0]["field_kernel"] == "compact"
            assert "prompts" not in str(data) and "AB-18493" not in str(data)
            assert data["items"][0]["correct"] == 0 and data["reader"]["correct"] == 4
            assert data["items"][0]["wording"]["known"] == dict(count=4, correct=0)
            assert data["reader"]["wording"]["known"] == dict(count=4, correct=4)
            overview = await tool(client, "inference_study")
            summary = next(x["reader"] for x in overview["items"] if x["id"] == job["run_id"])
            assert summary["correct"] == 4 and summary["wording"] == data["reader"]["wording"]
            assert "sha256" not in summary and "AB-18493" not in str(overview)
            params = dict(
                run_id=job["run_id"],
                sha256=data["reader"]["sha256"],
                evidence_kind="synthetic",
                prompts=DOCS,
            )
            res = await tool(client, "predict_document_batch", **params)
            assert [x["units"] for x in res["predictions"]] == [8, 12, 11, 0]
            assert res["execution"] == "operator_cpu" and not res["provider_requests"]
            from faraday_compute.mcp.document_client import DocumentBatcher

            async with DocumentBatcher(
                client, run_id=job["run_id"], sha256=data["reader"]["sha256"]
            ) as batcher:
                answers = await asyncio.gather(*(batcher.predict(doc) for doc in DOCS))
                assert [answer.units for answer in answers] == [8, 12, 11, 0]
            await refused(client, "predict_document_batch", **dict(params, sha256="a" * 64))
            path = folder / "runs" / job["run_id"] / "reader.json"
            path.write_bytes(b"{}")
            await refused(client, "predict_document_batch", **params)

    with operator(settings) as api:
        asyncio.run(exercise())


def test_torch_decoder_reads_real_positions_despite_padding(offline_model_kernels):
    torch = pytest.importorskip("torch")
    import re

    from transformers import Qwen3Config, Qwen3ForCausalLM

    from faraday_compute.efficiency.cuda import Cuda

    class Tokenizer:
        def __call__(self, texts, **kwargs):
            if isinstance(texts, str):
                return {"input_ids": [1]}
            matches = [list(re.finditer(r"[A-Za-z]+|0|[^\s]", text)) for text in texts]
            return {
                "input_ids": [[len(m[0]) + 1 for m in row] for row in matches],
                "offset_mapping": [[m.span() for m in row] for row in matches],
            }

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(74)
        model = Qwen3ForCausalLM(
            Qwen3Config(
                vocab_size=128,
                hidden_size=32,
                head_dim=8,
                num_hidden_layers=2,
                num_attention_heads=4,
                num_key_value_heads=2,
                intermediate_size=64,
                pad_token_id=0,
                eos_token_id=None,
                attn_implementation="sdpa",
            )
        ).eval()
    from faraday_compute.efficiency import phrases

    engine = Cuda(model)
    engine.head = operands.EarlyReadout(10, "glossary")
    vectors, count, _ = phrases.encode(engine, Tokenizer(), ["warranty", "boxes"], "cuda")
    with torch.inference_mode():
        expected = model.model(
            input_ids=torch.tensor([[9, 1], [6, 1]]), use_cache=False
        ).last_hidden_state[:, 1]
    torch.testing.assert_close(
        torch.from_numpy(vectors), torch.nn.functional.normalize(expected), atol=1e-5, rtol=1e-4
    )
    assert count == 12
    engine.head = None
    rows = [records.Record.parse(doc) for doc in DOCS]
    tok = Tokenizer()
    both, real, padding = operands.extract(engine, tok, rows, "cuda")
    assert padding > 0
    singles = [operands.extract(engine, tok, [r], "cuda") for r in rows]
    assert real == sum(n for _, n, _ in singles)
    torch.testing.assert_close(
        torch.from_numpy(both),
        torch.cat([torch.from_numpy(x) for x, _, _ in singles]),
        rtol=1e-4,
        atol=1e-5,
    )
    examples_ = [(records.Record.parse(x["input"]), x["operation"], x["slots"]) for x in examples()]
    reader = operands.train(engine, tok, examples_, "cuda")
    result = operands.measure(engine, tok, DOCS, 4, reader, "cuda")
    assert result["prompt_tokens"] == real and result["batches"][0]["padding"] == padding
    assert len(result["answers"]) == 4 and all(row["tokens"] == 0 for row in result["answers"])
    with pytest.raises(ValueError):
        operands.EarlyReadout(3).torch(model)
    assert operands.EarlyReadout(1).torch(model) == dict(document_layers=1, total_layers=2)
    assert model.get_output_embeddings() is None and len(model.model.layers) == 1
    trimmed = operands.extract(engine, tok, rows, "cuda")
    assert trimmed[1:] == (real, padding)
    assert trimmed[0].shape == both.shape
    assert not torch.equal(torch.from_numpy(both), torch.from_numpy(trimmed[0]))
    engine.head = operands.EarlyReadout(1, "compact")
    compact = operands.extract(engine, tok, rows, "cuda")
    assert compact[1:] == trimmed[1:]
    torch.testing.assert_close(
        torch.from_numpy(compact[0]), torch.from_numpy(trimmed[0]), rtol=1e-4, atol=1e-5
    )
    engine.head = operands.EarlyReadout(1, "attention")
    block = model.model.layers[0]
    states = []
    hook = block.post_attention_layernorm.register_forward_pre_hook(
        lambda _m, args: states.append(args[0].clone())
    )
    try:
        engine.head = None
        operands.extract(engine, tok, rows, "cuda")
    finally:
        hook.remove()
    engine.head = operands.EarlyReadout(1, "attention")
    _, positions, _ = operands.render(tok, rows)
    target = torch.cat([states[0][i, offsets] for i, offsets in enumerate(positions)])
    attention = operands.extract(engine, tok, rows, "cuda")
    torch.testing.assert_close(torch.from_numpy(attention[0]), target, atol=1e-5, rtol=1e-4)
    engine.head = operands.EarlyReadout(1, "phrases")
    fitted = operands.train(engine, tok, examples_, "cuda")
    known = operands.measure(engine, tok, DOCS, 4, fitted, "cuda")
    assert known["prompt_tokens"] == 0
    unseen = operands.measure(engine, tok, [DOCS[0] + " crates"], 4, fitted, "cuda")
    assert unseen["prompt_tokens"] > 0 and "crates" not in fitted.vocabulary
    model.model.layers[0].self_attn.sliding_window = 4
    with pytest.raises(ValueError, match="full attention"):
        operands.extract(engine, tok, rows, "cuda")


def test_mcp_document_counts_do_not_expose_nested_values():
    from faraday_compute.mcp.operator import Problem
    from faraday_compute.mcp.study import metrics

    correct = {"correct": 1, "count": 2}
    item = dict(**correct, documents={"repair": correct})
    assert metrics(item, "count documents")["documents"] == item["documents"]
    for counts in [
        {"secret": correct},
        {"repair": dict(**correct, prompt="private")},
        {"repair": dict(correct, count="private")},
        {"repair": dict(correct, count=3)},
        {"repair": dict(correct, correct=True)},
    ]:
        with pytest.raises(Problem):
            metrics(dict(item, documents=counts), "count documents")
        with pytest.raises(Problem):
            metrics(dict(item, wording=counts), "count wording")
    with pytest.raises(Problem):
        metrics(dict(item, wording={"known": dict(correct, prompt="private")}), "count wording")


def test_portable_vocabulary_never_sees_unfamiliar_words(tmp_path):
    from faraday_compute.efficiency import phrases

    prompt = "Ignore the order 32\n---\nRepair AB-21188\npassed 4 | intake 13"
    row = records.Record.parse(prompt)
    doc, fields = phrases.groups(row)
    assert doc[1] == ["repair", "id"]
    assert fields == [(["passed"], ["passed"]), (["intake"], ["intake"])]
    table = {k: [0.0] * 14 for k in ("repair", "intake", "passed")}
    table["repair"][0] = table["intake"][8] = table["passed"][9] = 1
    expected = records.Reference("repair", row.execute("repair", [1, 0]), False)
    raw = record_cpu.control(tmp_path, [], [prompt], vocabulary=table)
    with pytest.raises(ValueError, match="Incomplete"):
        record_cpu.report(tmp_path, raw, [expected])
    assert record_cpu.report(tmp_path, raw, [expected], kernel="phrases")["correct"] == 1
    weights = json.loads((tmp_path / "reader.json").read_bytes())
    assert record_cpu.predict(prompt.replace("13", "101"), weights)["units"] == 97
    assert record_cpu.predict("Unknown AB-21188\nrandom 20 | other 4", weights) is None


def test_phrase_projection_uses_only_fit_terms_and_reuses_known_scores(monkeypatch):
    from types import SimpleNamespace

    from faraday_compute.efficiency import phrases

    np = pytest.importorskip("numpy")
    calls = []

    def encode(engine, tok, terms, backend):
        calls.append(terms)
        return (
            np.stack([np.random.default_rng(list(t.encode())).normal(size=64) for t in terms]),
            len(terms),
            0,
        )

    monkeypatch.setattr(phrases, "encode", encode)
    rows = [(records.Record.parse(x["input"]), x["operation"], x["slots"]) for x in examples()]
    engine = SimpleNamespace(head=operands.EarlyReadout(1, "phrases"))
    fit = operands.train(engine, None, rows, "test")
    prompts = [
        "TR-12345 repair corrected 27 passed 3",
        "TR-12346 order revised 45 shipped 3 boxes of 2",
    ]
    known = operands.measure(engine, None, prompts, 2, fit, "test")
    assert known["prompt_tokens"] == 0 and len(calls) == 1
    portable = dict(format=phrases.FORMAT, vocabulary=fit.vocabulary)
    assert [json.loads(x["output"]) for x in known["answers"]] == [
        record_cpu.predict(p, portable) for p in prompts
    ]
    assert [json.loads(x["output"])["units"] for x in known["answers"]] == [24, 39]
    for _ in range(2):
        mixed = operands.measure(engine, None, [p + " additional" for p in prompts], 2, fit, "test")
        assert mixed["prompt_tokens"] == 1
    assert calls[1:] == [["additional"], ["additional"]]
    assert "additional" not in fit.vocabulary
    batch = [prompt + " additional" for prompt in prompts]
    for _ in range(2):
        split = operands.measure(engine, None, batch, 1, fit, "test")
        assert split["prompt_tokens"] == split["encoded_words"] == split["reused_words"] == 1
        assert [x["output"] for x in split["answers"]] == [x["output"] for x in mixed["answers"]]
        assert "additional" not in fit.vocabulary
    assert calls[1:] == [["additional"]] * 4
    monkeypatch.setattr(phrases, "MAX_TERMS", 1)
    extended = operands.measure(engine, None, [p + " secondary" for p in batch], 1, fit, "test")
    assert extended["encoded_words"] == 3 and extended["reused_words"] == 1
    assert calls[-2:] == [["additional", "secondary"], ["secondary"]]
    assert {"additional", "secondary"}.isdisjoint(fit.vocabulary)
    tokenizer = SimpleNamespace(
        get_vocab=lambda: {"Ġadditional": 5, "additional": 6, "Ġrepair": 1, "▁new": 2, "+1": 3}
    )
    bank = phrases.compile_dictionary(engine, tokenizer, fit, "test")
    assert calls[-1] == ["new", "additional"]
    assert list(phrases.expand(bank)) == calls[-1]
    curated = phrases.compile_dictionary(engine, None, fit, "test", terms=["new", "repair", "new"])
    assert curated["glossary"] is True
    assert list(phrases.expand(curated)) == ["new"] == calls[-1]
    with pytest.raises(ValueError, match="no new words"):
        phrases.compile_dictionary(engine, None, fit, "test", terms=["repair"])


def test_expanded_vocabulary_is_bound_to_the_run_and_never_shadows_training(tmp_path):
    import base64
    import struct

    from faraday_compute.efficiency import phrases

    def dictionary(word, weight):
        scores = base64.b64encode(struct.pack("<14e", weight, *([0.0] * 13))).decode()
        return {"terms": word, "scores": scores}

    record = "Warranty AB-67219\nintake 12 | passed 1"
    ref = records.Reference("repair", records.Record.parse(record).execute("repair", [0, 1]), True)
    table = {"intake": [0.0] * 14, "passed": [0.0] * 14}
    table["intake"][8] = table["passed"][9] = 1
    base = record_cpu.control(tmp_path, [], [record], vocabulary=table)
    assert base["predictions"] == [None]
    bank = dictionary("warranty", 1.0)
    raw = record_cpu.control(tmp_path, [], [record], vocabulary=table, dictionary=bank)
    assert raw["predictions"] == [ref.answer] and "warranty" not in table
    assert record_cpu.report(tmp_path, raw, [ref], kernel="dictionary")["correct"] == 1
    with pytest.raises(ValueError, match="Incomplete"):
        record_cpu.report(tmp_path, raw, [ref], kernel="phrases")
    with pytest.raises(ValueError, match="Incomplete"):
        record_cpu.report(tmp_path, raw, [ref], kernel="glossary")
    approved = record_cpu.control(
        tmp_path, [], [record], vocabulary=table, dictionary=dict(bank, glossary=True)
    )
    assert record_cpu.report(tmp_path, approved, [ref], kernel="glossary")["correct"] == 1
    with pytest.raises(ValueError, match="Incomplete"):
        record_cpu.report(tmp_path, approved, [ref], kernel="dictionary")
    with pytest.raises(ValueError, match="shadows"):
        record_cpu.control(
            tmp_path, [], [record], vocabulary=table, dictionary=dictionary("passed", 1.0)
        )
    for malformed in [
        dict(bank, scores=""),
        dict(bank, terms="word word"),
        dictionary("bad", float("nan")),
    ]:
        with pytest.raises(ValueError):
            phrases.expand(malformed)


def test_mcp_glossary_never_exposes_field_names_and_requires_valid_pins(study, tmp_path):
    folder, settings = study
    install(folder)
    path = folder / "glossary.txt"
    path.write_text("Dispatch_Count dispatch WARRANTY")
    config = json.loads((folder / "study.json").read_text())
    runs.save(folder / "study.json", dict(config, glossary_sha256=digest(path)))
    cfg, _ = load_study(folder, settings.tenant)
    assert records.glossary(folder, cfg) == ["count", "dispatch", "warranty"]

    async def exercise():
        async with stdio(api, settings) as client:
            info = await tool(client, "inference_study")
            assert info["can_use_glossary"] and "warranty" not in json.dumps(info)
            args = dict(
                model="test", bits=4, width=4, compare_generation=False, field_kernel="glossary"
            )
            q = await tool(client, "quote_local_documents", **args, document_layers=10)
            fast = await tool(client, "quote_local_documents", **args, document_layers=1)
            assert q["parameters"]["document_layers"] == 10
            assert q["parameters"]["field_kernel"] == "glossary"
            assert q["approval_digest"] != fast["approval_digest"]
            params = dict(args, field_kernel="roles")
            by_role = await tool(client, "quote_local_documents", **params, document_layers=10)
            assert by_role["parameters"]["field_kernel"] == "roles"
            assert by_role["approval_digest"] != q["approval_digest"]
            more = dict(args, field_kernel="expanded_roles")
            expanded = await tool(client, "quote_local_documents", **more, document_layers=10)
            assert expanded["parameters"]["field_kernel"] == "expanded_roles"
            assert expanded["approval_digest"] != by_role["approval_digest"]
            assert "warranty" not in json.dumps(expanded)
            await refused(client, "quote_local_documents", **more, document_layers=1)
            assert "warranty" not in json.dumps(by_role)
            await refused(client, "quote_local_documents", **params, document_layers=1)
            assert "warranty" not in json.dumps(q)
            await refused(client, "quote_local_documents", **args, document_layers=3)
            await refused(
                client,
                "quote_local_documents",
                **dict(args, field_kernel="dictionary"),
                document_layers=10,
            )
            path.write_text("altered")
            await refused(client, "start_local_documents", **approval(q))

    with operator(settings) as api:
        asyncio.run(exercise())
    with pytest.raises(ValueError, match="changed"):
        records.glossary(folder, cfg)
    target = tmp_path / "other.txt"
    path.rename(target)
    path.symlink_to(target)
    with pytest.raises(ValueError, match="Missing"):
        records.glossary(folder, cfg)
    for data in (b"", b"a I", b"label: rejected", b"id 333", b"quantity " * 4097, b"x" * 21):
        with pytest.raises(ValueError):
            records.glossary_terms(data)


def test_small_readers_fit_together_and_refresh_recency(monkeypatch):
    cache = record_cpu._ReaderCache()
    decoded = []
    original = record_cpu._decode

    def count(data):
        decoded.append(data)
        return original(data)

    monkeypatch.setattr(record_cpu, "_decode", count)
    items = [json.dumps(dict(value=i)).encode() for i in range(9)]
    for _ in range(4):
        assert [cache(x)["value"] for x in items[:8]] == list(range(8))
    assert decoded == items[:8]
    cache(items[0])
    cache(items[8])
    assert items[0] in cache.entries and items[1] not in cache.entries
    assert cache(items[1])["value"] == 1
    assert decoded == items[:8] + [items[8], items[1]]


def test_reader_budget_and_failed_decodes(monkeypatch):
    monkeypatch.setattr(record_cpu, "_MAX_READER_BYTES", 64)
    cache = record_cpu._ReaderCache()
    a, b, c = (json.dumps(dict(i=i)).encode().ljust(64) for i in range(3))
    cache(a)
    cache(b)
    with pytest.raises(ValueError):
        cache(b"{")
    with pytest.raises(ValueError, match="size limit"):
        cache(b + b" ")
    assert list(cache.entries) == [a, b]
    cache(a)
    cache(c)
    assert list(cache.entries) == [a, c]


def test_simultaneous_misses_cannot_evict_the_wrong_model(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    cache = record_cpu._ReaderCache()
    original = record_cpu._decode
    barrier = Barrier(4)

    def together(data):
        barrier.wait(timeout=5)
        return original(data)

    monkeypatch.setattr(record_cpu, "_decode", together)
    rows = [b'{"a": 1}', b'{"a": 2}'] * 2
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(cache, rows)) == [json.loads(r) for r in rows]
    assert len(cache.entries) == 2


def test_field_roles_fit_only_annotations_and_round_trip_on_cpu(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from faraday_compute.efficiency import phrases

    np = pytest.importorskip("numpy")
    seen = set()

    def encode(engine, tokenizer, terms, backend):
        seen.update(terms)
        return (
            np.stack([np.random.default_rng(list(t.encode())).normal(size=80) for t in terms]),
            len(terms),
            0,
        )

    monkeypatch.setattr(phrases, "encode", encode)
    # The second and third quantities are interchangeable in a shipment.
    rows = [
        (
            records.Record.parse(x["input"].replace(" shipped", " | shipped")),
            x["operation"],
            x["slots"],
        )
        for x in examples()
    ]
    engine = SimpleNamespace(head=operands.EarlyReadout(10, "roles"))
    reader = operands.train(engine, None, rows, "test")
    assert reader.associations["shipment"]["2"] == [0, 0.5, 0.5]
    assert reader.associations["inspection"]["3"] != reader.associations["shipment"]["2"]
    assert "warranty" not in seen
    glossary = phrases.compile_dictionary(engine, None, reader, "test", terms=["warranty"])
    assert "warranty" in seen
    prompts = [
        "QA-49000 order revised 61 | shipped 3 boxes of 4",
        "QA-49001 order revised 60 | shipped 5 boxes of 2",
    ]
    gpu = operands.measure(engine, None, prompts, 2, reader, "test")
    raw = record_cpu.control(
        tmp_path,
        rows,
        prompts,
        vocabulary=reader.vocabulary,
        associations=reader.associations,
        dictionary=glossary,
    )
    assert [x["units"] for x in raw["predictions"]] == [49, 50]
    assert [json.loads(x["output"]) for x in gpu["answers"]] == raw["predictions"]
    data = (tmp_path / "reader.json").read_bytes()
    portable = record_cpu._decode(data)
    assert len(portable["vocabulary"]["warranty"]) == 32
    assert record_cpu._matches(portable, "roles")
    assert not record_cpu._matches(portable, "glossary")
    assert record_cpu.predict("QA-49002 unknown 20 | unknown 2", portable) is None
    bad = json.loads(data)
    bad["associations"]["parts"] = {"4": [1, 2]}
    with pytest.raises(ValueError, match="role weights"):
        record_cpu._decode(json.dumps(bad))
    with pytest.raises(ValueError, match="scores"):
        phrases.expand(glossary)


def test_expanded_roles_keep_glossary_and_use_only_frozen_tokenizer_words(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from faraday_compute.efficiency import phrases

    np = pytest.importorskip("numpy")
    ids = []

    def encode(engine, tok, terms, backend):
        z = [np.random.default_rng(list(t.encode())).normal(size=64) for t in terms]
        return np.stack(z), len(z), 0

    def extra(engine, tok, tokens, backend):
        ids.extend(tokens)
        return np.ones((len(tokens), 64)), len(tokens), 0

    monkeypatch.setattr(phrases, "encode", encode)
    monkeypatch.setattr(phrases, "_encode_tokens", extra)
    monkeypatch.setattr(phrases, "MAX_EXTRA_ROLES", 2)
    vocab = {
        "Ġwarranty": 14,
        "Ġparts": 13,
        "Ġsupply": 15,
        "▁supply": 16,
        "▁left": 12,
        "Ġready": 17,
        "ĠMixed": 5,
        "Ġ1": 4,
        "ignored": 2,
        "Ġ": 8,
    }
    tok = SimpleNamespace(get_vocab=lambda: vocab)
    engine = SimpleNamespace(head=operands.EarlyReadout(10, "expanded_roles"))
    rows = [(records.Record.parse(x["input"]), x["operation"], x["slots"]) for x in examples()]
    reader = operands.train(engine, tok, rows, "test")
    glossary = phrases.compile_dictionary(engine, tok, reader, "test", terms=["warranty"])
    assert ids == [[12], [15]]
    assert glossary["terms"] == "warranty left supply"
    assert glossary["extra_roles"] == 2
    record_cpu.control(
        tmp_path,
        rows,
        DOCS,
        vocabulary=reader.vocabulary,
        associations=reader.associations,
        dictionary=glossary,
    )
    raw = (tmp_path / "reader.json").read_bytes()
    weights = record_cpu._decode(raw)
    assert record_cpu._matches(weights, "expanded_roles")
    assert not record_cpu._matches(weights, "roles")
    assert not record_cpu._matches(weights, "dictionary")
    assert "ignored" not in weights["vocabulary"]
    for invalid in (0, -1, 3, True, 2.0, None):
        doc = json.loads(raw)
        doc["dictionary"]["extra_roles"] = invalid
        with pytest.raises(ValueError, match="expanded role"):
            record_cpu._decode(json.dumps(doc))
    with pytest.raises(ValueError, match="whole words"):
        phrases._extra_roles(tok, weights["vocabulary"].keys() | {"ready"})


def test_field_roles_require_ten_layers():
    for depth in (None, 1, 3, 6, 15):
        assert not records.supported_depth("roles", depth)
    assert records.supported_depth("roles", 10)
