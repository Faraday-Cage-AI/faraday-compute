"""A model may suggest alternatives. Only people can select them for upload."""

import csv
import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from test_inference import capture_policy, config
from test_inference import wire as wire
from test_reviewed_uploads import upload
from test_synthetic_suites import client

from faraday_compute.inference import InferenceService
from faraday_compute.reviewed_uploads import ReviewedUpload, build_reviewed
from faraday_compute.source_data import SourceStore

URL = "/v1/data/reply-drafts"
REPLIES = ["Could you share the invoice date?", "I can compare both copies before you pay."]


def setup(settings, wire, **options):
    service = InferenceService(settings)
    try:
        profile = service.register(config(wire, **options))
    finally:
        service.close()
    return {
        "model": profile["config"]["name"],
        "prompt": "Draft a reply about a duplicate invoice.",
        "request_id": str(uuid4()),
        "endpoint_digest": profile["digest"],
        "budget_digest": profile["budget"]["digest"],
        "approve_one_request": True,
    }


def respond(wire, text, finish="stop"):
    wire["payload"] = {
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": wire["usage"],
    }


def test_draft_schema_requires_approval_and_digests(settings):
    with client(settings) as api:
        document = api.get("/openapi.json").json()
    operation = document["paths"][URL]["post"]
    body = operation["requestBody"]
    assert body["required"]
    assert body["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ReplyDraft"
    }
    schema = document["components"]["schemas"]["ReplyDraft"]
    assert set(schema["required"]) == {
        "prompt",
        "model",
        "request_id",
        "endpoint_digest",
        "budget_digest",
        "approve_one_request",
    }
    assert schema["properties"]["approve_one_request"]["const"] is True
    assert schema["additionalProperties"] is False
    assert any(p["name"] == "X-Faraday-Profile-SHA256" for p in operation["parameters"])


def test_only_one_approved_prompt_at_a_time(settings, wire):
    spec = setup(settings, wire, limits={"max_requests": 1, "max_output_tokens": 128})
    respond(wire, json.dumps({"replies": REPLIES}))
    with client(settings) as api:
        for patch in [
            {"prompt": "example@example.org"},
            {"prompt": "Bearer secretValue"},
            {"prompt": "Cookie: sample-value"},
            {"prompt": "Phone +1 800 123 4567"},
            {"prompt": "request" * 600},
            {"prompt": "null"},
            {"prompt": "a\x01b"},
            {"group": "unneeded"},
            {"approve_one_request": False},
            {"approve_one_request": 1},
        ]:
            result = api.post(URL, json=spec | patch)
            assert result.status_code == 422
            assert "secretValue" not in result.text
        for key in ("budget_digest", "endpoint_digest"):
            assert api.post(URL, json=spec | {key: "0" * 64}).status_code == 409
        assert not wire["requests"]
        reply = api.post(URL, json=spec)
        assert reply.status_code == 200, reply.text
        assert reply.json() == dict(
            model=spec["model"], model_requests=1, request_id=spec["request_id"], replies=REPLIES
        )
        assert api.post(URL, json=spec).status_code == 409
        assert api.post(URL, json=spec | {"request_id": str(uuid4())}).status_code == 429
        ((_, payload, _),) = wire["requests"]
        assert payload["max_tokens"] == 128 and not payload.get("tools")
        (message,) = payload["messages"]
        assert json.loads(message["content"].splitlines()[-1]) == {"request": spec["prompt"]}
        usage = api.get("/v1/inference/requests/" + spec["request_id"])
        assert usage.status_code == 200
        assert spec["prompt"] not in usage.text and REPLIES[0] not in usage.text
        assert api.get("/v1/inference/budgets/fixture-budget").json()["requests"] == 1
        assert not api.get("/v1/data/workspace").json()["artifacts"]


def test_enforce_workspace_and_capture_policy_before_sending(settings, wire):
    spec = setup(settings, wire, trace=capture_policy(True))
    with client(settings) as api:
        assert api.post(URL, json=spec).status_code == 409
        api.app.state.synthetic_only = True
        assert api.post(URL, json=spec).status_code == 403
    assert not wire["requests"]


def test_invalid_drafts_are_not_returned_or_retried(settings, wire):
    spec = setup(settings, wire, limits={"max_requests": 20})
    example = {"replies": REPLIES}
    with client(settings) as api:
        for n, (text, finish) in enumerate(
            [
                ("unstructured", "stop"),
                (json.dumps(example), "length"),
                (json.dumps(example | {"winner": "a"}), "stop"),
                ('{"replies":["a","b"],"replies":["x","y"]}', "stop"),
                *[
                    (json.dumps({"replies": pair}), "stop")
                    for pair in (
                        ["one"],
                        ["same", " SAME "],
                        ["ok", "sample@example.com"],
                        ["ok", "a" * 1001],
                        ["ok", "password=sample"],
                        ["yes", "no", "maybe"],
                        ['{"a":1}', '{ "a": 1 }'],
                    )
                ],
            ],
            1,
        ):
            respond(wire, text, finish)
            identity = str(uuid4())
            result = api.post(URL, json=spec | {"request_id": identity})
            assert result.status_code == 422 and result.json()["request_id"] == identity
            assert all(value not in result.text for value in ("sample", REPLIES[0], text))
            assert len(wire["requests"]) == n
        assert not api.get("/v1/data/workspace").json()["artifacts"]


def test_draft_declaration_stays_in_source_and_out_of_training_and_holdouts(settings, tmp_path):
    body = upload()
    store = SourceStore(tmp_path / "sources")
    original, dataset = build_reviewed(ReviewedUpload.model_validate(body), settings, store)
    body["rows"][0]["model_assisted"] = True
    assisted, updated = build_reviewed(ReviewedUpload.model_validate(body), settings, store)
    assert assisted["id"] != original["id"]
    root = store.directory / "snapshots" / assisted["id"]
    records = [
        json.loads(line)["content"] for line in (root / "records.jsonl").read_bytes().splitlines()
    ]
    assert [r["model_assisted"] for r in records] == [True] + [False] * 59
    for name in ("train.sft.jsonl", "train.rl.jsonl", "dev.eval.jsonl", "test.eval.jsonl"):
        rows = (store.directory / "datasets" / updated["id"] / name).read_text()
        assert "model_assisted" not in rows
        assert updated["counts"] == dataset["counts"]


@pytest.fixture
def reviewed_replies(settings, wire):
    """Replay the example file as prompts plus a scripted two-reply provider."""
    spec = setup(settings, wire, limits={"max_requests": 6})
    sample = Path("examples/datasets/replies-to-rank.csv")
    rows = []
    with client(settings) as api, sample.open(encoding="utf-8", newline="") as f:
        for index, example in enumerate(csv.DictReader(f)):
            options = [example["reply_a"], example["reply_b"]]
            respond(wire, json.dumps({"replies": options}))
            result = api.post(
                URL, json={**spec, "prompt": example["prompt"], "request_id": str(uuid4())}
            )
            assert result.status_code == 200, result.text
            pair = result.json()["replies"]
            # The reviewer fixture prefers alternating sides. No automatic winner.
            rows.append(
                {
                    "row": index + 2,
                    "group": sha256(example["group"].encode()).hexdigest(),
                    "prompt": example["prompt"],
                    "answer": pair[index % 2],
                    "rejected": pair[1 - index % 2],
                    "model_assisted": True,
                }
            )
        assert len(rows) == len(wire["requests"]) == 6
        body = {
            **upload(),
            "name": "replies",
            "evidence_kind": "synthetic",
            "project": "workspace",
            "rows": rows,
            "approve_retained_copy": True,
        }
        result = api.post("/v1/data/eval-suites", json=body)
        assert result.status_code == 201, result.text
        identifier = result.json()["dataset"]["id"]
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    stored = store.load("datasets", identifier)
    return store.directory / "datasets" / identifier, stored


def test_reviewed_drafts_match_across_methods_and_leave_out_holdouts(reviewed_replies):
    from faraday_compute.data import check_overlap, read_dataset

    root, stored = reviewed_replies
    assert sum(stored["counts"].values()) == 6
    pairs = read_dataset(root / "train.dpo.jsonl", "dpo")[0]
    answers = read_dataset(root / "train.sft.jsonl", "sft")[0]
    assert [(p["prompt"], p["chosen"]) for p in pairs] == [
        (p["prompt"], p["completion"]) for p in answers
    ]
    for split in ("dev", "test"):
        assert check_overlap(root / "train.dpo.jsonl", root / f"{split}.eval.jsonl", "dpo")[
            "passed"
        ]


@pytest.mark.parametrize("method", ["sft", "dpo"])
def test_train_reviewed_replies(reviewed_replies, tmp_path, method, offline_model_kernels):
    """Exercise real LoRA updates, weight export and reload on a tiny offline CPU model."""
    import torch
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import WhitespaceSplit
    from transformers import (
        AutoModelForCausalLM,
        GPT2Config,
        GPT2LMHeadModel,
        PreTrainedTokenizerFast,
    )

    from faraday_compute.data import read_dataset
    from faraday_compute.model_snapshot import inspect_model
    from faraday_compute.training import train
    from faraday_compute.training_artifact import binding_for, verify

    root, stored = reviewed_replies
    name = f"train.{method}.jsonl"
    data, digest = read_dataset(root / name, method, stored["files"][name])
    words = [
        "<pad>",
        "<eos>",
        "<unk>",
        *sorted({word for row in data for value in row.values() for word in value.split()}),
    ]
    raw = Tokenizer(WordLevel({word: i for i, word in enumerate(words)}, unk_token="<unk>"))
    raw.pre_tokenizer = WhitespaceSplit()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=raw, pad_token="<pad>", eos_token="<eos>", unk_token="<unk>"
    )
    base = tmp_path / "base"
    tokenizer.save_pretrained(base)
    torch.manual_seed(5)
    original = GPT2LMHeadModel(
        GPT2Config(
            vocab_size=len(words),
            n_positions=96,
            n_embd=24,
            n_layer=1,
            n_head=2,
            bos_token_id=1,
            eos_token_id=1,
            pad_token_id=0,
        )
    )
    original.save_pretrained(base)
    spec = {
        "tenant": "demo",
        "method": method,
        "base_model_path": str(base),
        "base_model_sha256": inspect_model(base)["sha256"],
        "dataset_path": str(root / name),
        "dataset_sha256": digest,
        "max_steps": 2,
        "max_length": 96,
        "lora_rank": 2,
        "learning_rate": 0.0002,
        "batch_size": 1,
        "gradient_accumulation_steps": 1,
    }
    binding = binding_for(uuid4().hex, spec)
    output = tmp_path / "out"
    report = train({**spec, "output_path": str(output), "artifact_binding": binding.model_dump()})
    assert report["steps"] == 2 and report["rows"] == len(data)
    assert (output / "adapter" / "adapter_model.safetensors").is_file()
    assert verify(output, binding, report["artifact_sha256"])["state"] == "requires_evaluation"
    restored = AutoModelForCausalLM.from_pretrained(
        output / "merged", local_files_only=True, use_safetensors=True, use_kernels=False
    )
    assert any(
        not torch.equal(a, b)
        for a, b in zip(original.parameters(), restored.parameters(), strict=True)
    )
    prompt = read_dataset(root / "dev.eval.jsonl", "evaluation")[0][0]["input"]
    tokens = tokenizer(prompt, return_tensors="pt")
    completion = restored.generate(**tokens, max_new_tokens=2, do_sample=False)
    assert completion.shape[1] > tokens.input_ids.shape[1]
