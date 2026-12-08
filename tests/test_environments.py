import copy
import inspect
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.data import check_overlap, read_dataset
from faraday_compute.environment_demo import example
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_runtime import (
    ReplaySession,
    ReplayTrainingEnvironment,
    parse_action,
)
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.portability import Completion
from faraday_compute.store import Conflict


@pytest.fixture
def environment(settings):
    service = EnvironmentService(settings)
    spec, content = example(settings.tenant)
    manifest = service.create(spec, content)
    return service, manifest, spec, content


def test_group_splits_exports_integrity_and_replay(environment):
    service, manifest, spec, content = environment
    assert service.create(spec, content)["id"] == manifest["id"]
    folder = service.artifacts._folder("environments", manifest["id"])
    groups = {}
    for split in ("train", "dev", "test"):
        tasks = service.artifacts.tasks(manifest["id"], split)
        groups[split] = {task["group"] for task in tasks}
        assert len(tasks) == manifest["counts"][split]
    assert not groups["train"] & (groups["dev"] | groups["test"])
    assert not groups["dev"] & groups["test"]
    rows, _ = read_dataset(folder / "train.grpo.jsonl", "grpo_env")
    assert all(row["split"] == "train" for row in rows)
    read_dataset(folder / "train.sft.jsonl", "sft")
    assert check_overlap(folder / "train.sft.jsonl", folder / "test.eval.jsonl")["passed"]
    assert check_overlap(folder / "train.grpo.jsonl", folder / "dev.eval.jsonl", "grpo_env")[
        "passed"
    ]
    # A leak constructed from a training task is detected by the existing overlap utility.
    leaky = folder.parent / "leak.jsonl"
    leaky.write_text(json.dumps({"id": "leak", "input": rows[0]["task"]["input"], "expected": "x"}))
    assert not check_overlap(folder / "train.grpo.jsonl", leaky, "grpo_env")["passed"]
    assert service.artifacts.verify_replay(manifest["id"])["checked"] == 60
    (folder / "train.tasks.jsonl").write_text("tampered")
    with pytest.raises(ValueError, match="integrity|hash", check=lambda e: bool(e)):
        service.artifacts.verify_replay(manifest["id"])
    assert service.list()["errors"] and not service.list()["items"]


@pytest.mark.parametrize(
    "mutation",
    ["unapproved", "numeric-approval", "extra", "duplicate", "one-group", "oversize", "bad-json"],
)
def test_review_boundary_rejects_unsafe_imports_without_echo(environment, mutation):
    service, _, spec, content = environment
    rows = [json.loads(line) for line in content.splitlines()]
    if mutation == "unapproved":
        rows[0]["approved"] = False
    elif mutation == "numeric-approval":
        rows[0]["approved"] = 1
    elif mutation == "extra":
        rows[0]["authorization"] = "secret-canary"
    elif mutation == "duplicate":
        rows[1]["input"] = rows[0]["input"].upper()
    elif mutation == "one-group":
        for row in rows:
            row["group"] = "one"
    elif mutation == "oversize":
        rows[0]["calls"][0]["result"] = "secret-canary" * 2000
    raw = "\n".join(json.dumps(row) for row in rows)
    if mutation == "bad-json":
        raw = '{"secret-canary": NaN}'
    with pytest.raises(ValueError) as error:
        service.create(spec, raw)
    assert "secret-canary" not in str(error.value)


def test_policy_and_tenant_are_explicit(environment):
    service, _, spec, content = environment
    with pytest.raises(ValueError, match="tenant"):
        service.create(
            spec.model_copy(update={"policy": spec.policy.model_copy(update={"tenant": "other"})}),
            content,
        )
    body = spec.model_dump()
    body["policy"]["allowed_uses"] = ["evaluation"]
    with pytest.raises(ValueError, match="training and evaluation"):
        type(spec).model_validate(body)


def trace(task):
    call = task["calls"][0]
    return {k: task[k] for k in ("id", "group", "approved", "review_ref")} | {
        "tools": [
            {
                "type": "function",
                "function": {"name": call["name"], "description": call["description"]},
            }
        ],
        "messages": [
            {"role": "user", "content": task["input"]},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"]),
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call-1", "content": json.dumps(call["result"])},
            {"role": "assistant", "content": task["expected"]},
        ],
    }


def test_chat_trace_import_pairs_calls_and_reviewed_answers(environment):
    service, _, spec, content = environment
    traces = [trace(json.loads(line)) for line in content.splitlines()]
    traces[0]["reviewed_answer"] = "reviewer correction"
    spec = spec.model_copy(update={"format": "chat_traces"})
    result = service.create(spec, "\n".join(json.dumps(t) for t in traces))
    assert result["task_count"] == 60
    assert service.artifacts.verify_replay(result["id"])["passed"]
    for bad in [None, {"messages": ["secret-canary"]}, trace(json.loads(content.splitlines()[0]))]:
        if isinstance(bad, dict) and "tools" in bad:
            bad["messages"][2]["tool_call_id"] = "wrong-id"
        with pytest.raises(ValueError, match="Review task on line"):
            service.create(spec, json.dumps(bad))


def test_replay_hides_oracles_and_enforces_path_and_reset(environment):
    service, manifest, _, _ = environment
    task = service.artifacts.tasks(manifest["id"], "train")[0]
    task["expected"] = "answer-canary"
    task["calls"][0]["result"] = "observation-canary"
    session = ReplaySession(task)
    assert "answer-canary" not in str(session.messages)
    assert "observation-canary" not in str(session.messages)
    assert ReplaySession(task).step({"final": "answer-canary"})["status"] == "incomplete_tools"
    assert (
        ReplaySession(task).step({"tool": "unknown", "arguments": {}})["status"]
        == "out_of_coverage"
    )
    action = {"tool": task["calls"][0]["name"], "arguments": task["calls"][0]["arguments"]}
    result = session.step(action)
    assert result["reward"] == 0 and "observation-canary" in result["observation"]
    result = session.step({"final": "answer-canary"})
    assert result["reward"] == 1 and result["observation"] == "Answer recorded."
    with pytest.raises(ValueError, match="ended"):
        session.step({"final": "another guess"})
    adapter = ReplayTrainingEnvironment([task])
    assert {
        name
        for name, _ in inspect.getmembers(type(adapter), inspect.isfunction)
        if not name.startswith("_")
    } == {"act", "reset", "get_reward"}
    adapter.reset(task["id"])
    adapter.act(json.dumps(action))
    adapter.act(json.dumps({"final": "answer-canary"}))
    assert adapter.get_reward() == 1
    adapter.reset(task["id"])
    assert adapter.get_reward() == 0
    adapter.act('{"final":"wrong","final":"answer-canary"}')
    assert adapter.get_reward() == 0 and adapter.act("{}") == "This rollout is closed."
    with pytest.raises(ValueError, match="Unknown training task"):
        adapter.reset("held-out-id")
    with pytest.raises(ValueError):
        parse_action('{"tool":NaN}')


def test_json_reward_is_type_sensitive(environment):
    service, manifest, _, _ = environment
    task = service.artifacts.tasks(manifest["id"], "train")[0] | {
        "calls": [],
        "metric": "json_match",
        "expected": '{"a":true,"b":2}',
    }
    assert ReplaySession(task).step({"final": '{"b":2,"a":true}'})["reward"] == 1
    assert ReplaySession(task).step({"final": '{"b":2,"a":1}'})["reward"] == 0


@pytest.mark.parametrize("mutation", ["test", "mixed", "duplicate", "bad-task"])
def test_rl_training_rejects_wrong_partition_or_provenance(environment, tmp_path, mutation):
    service, manifest, _, _ = environment
    folder = service.artifacts._folder("environments", manifest["id"])
    rows, _ = read_dataset(folder / "train.grpo.jsonl", "grpo_env")
    if mutation == "test":
        rows[0]["split"] = "test"
    elif mutation == "mixed":
        rows[0]["environment_spec_sha256"] = "f" * 64
    elif mutation == "duplicate":
        rows.append(copy.deepcopy(rows[0]))
    else:
        rows[0]["task"]["approved"] = False
    path = tmp_path / "wrong.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows))
    with pytest.raises(ValueError, match="Invalid environment training package"):
        read_dataset(path, "grpo_env")


@pytest.fixture
def benchmark(environment, monkeypatch):
    service, manifest, _, _ = environment
    calls, behavior = [], {"kind": "correct"}
    tasks = service.artifacts.tasks(manifest["id"], "dev")

    class Fixture:
        def __init__(self, _):
            pass

        def __call__(self, target, messages):
            calls.append((target.name, messages))
            if behavior["kind"] == "crash":
                raise SystemExit("simulated process interruption")
            if behavior["kind"] == "failure":
                raise ValueError("provider-secret-canary")
            task = next(t for t in tasks if messages[0]["content"].endswith(t["input"]))
            call = task["calls"][0]
            action = (
                {"tool": call["name"], "arguments": call["arguments"]}
                if len(messages) == 1
                else {"final": task["expected"]}
            )
            if behavior["kind"] == "gap":
                action = {"tool": "unrecorded", "arguments": {}}
            return Completion(
                text=json.dumps(action),
                prompt_tokens=10,
                completion_tokens=5,
                usage_reported=behavior["kind"] != "unknown-usage",
            )

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Fixture)
    monkeypatch.setenv("ENV_TEST_KEY", "synthetic-key")
    service.inference.budgets.create(
        InferenceBudget(
            name="workflow",
            project="workflow",
            max_usd="2.00",
            reserve_per_request_usd="0.10",
            approval_ref="Synthetic test only",
        )
    )
    for name in ("baseline", "candidate"):
        service.inference.register(
            InferenceEndpoint(
                name=name,
                budget="workflow",
                provider="custom",
                model="fixture",
                base_url="http://127.0.0.1:9999/v1",
                api_key_env="ENV_TEST_KEY",
                model_revision="fixture",
                data_policy_ref="Synthetic only",
                limits={"max_requests": 100},
                pricing={
                    "input_usd_per_million": 1,
                    "output_usd_per_million": 2,
                    "reviewed_on": "2026-12-08",
                    "source": "Synthetic fixture",
                },
            )
        )
    return service, manifest, calls, behavior


def test_benchmark_budgeted_durable_and_no_content_in_report(benchmark):
    service, manifest, calls, _ = benchmark
    spec = EnvironmentBenchmark(
        protocol="json_actions", models=["baseline", "candidate"], max_cases=2
    )
    plan = service.plan(manifest["id"], spec)
    assert not calls and plan["maximum_model_requests"] == 8
    assert plan["budgets"]["workflow"]["reserved_usd"] == "0.80"
    run_id = str(uuid.uuid4())
    report = service.run(manifest["id"], spec, run_id)
    assert len(calls) == report["responses_received"] == 8
    assert report["status"] == "completed" and all(s["passed"] == 2 for s in report["summary"])
    assert report["request_accounting"]["completed"] == 8
    assert service.inference.budgets.get("workflow")["held_usd"] == "0.800000"
    for key in ("input", "expected", "arguments", "result", "messages"):
        assert f'"{key}":' not in json.dumps(report)
    with pytest.raises(Conflict):
        service.run(manifest["id"], spec, run_id)
    assert len(calls) == 8 and len(service.reports()) == 1
    assert service.plan(
        manifest["id"],
        EnvironmentBenchmark(
            protocol="json_actions", models=["baseline", "candidate"], max_cases=4
        ),
    )["blockers"]


@pytest.mark.parametrize("kind", ["gap", "failure", "unknown-usage", "crash"])
def test_benchmark_failure_coverage_and_crash_are_not_success(benchmark, kind):
    service, manifest, calls, behavior = benchmark
    behavior["kind"] = kind
    spec = EnvironmentBenchmark(protocol="json_actions", models=["baseline"], max_cases=2)
    if kind == "crash":
        with pytest.raises(SystemExit):
            service.run(manifest["id"], spec)
        report = service.reports()[0]
        assert report["status"] == "incomplete"
        assert report["request_accounting"]["pending"] == 1
    else:
        report = service.run(manifest["id"], spec)
        if kind == "gap":
            assert report["summary"][0]["coverage_gaps"] == 2
            assert report["summary"][0]["passed"] == 0
        elif kind == "failure":
            assert report["status"] == "stopped" and len(calls) == 1
            assert report["request_accounting"]["failed"] == 1
            assert "provider-secret-canary" not in json.dumps(report)
        else:
            assert all(
                not c["usage_complete"] and c["estimated_token_cost_usd"] is None
                for c in report["cases"]
            )


def test_api_benchmark_approval_and_duplicate_submission(benchmark, settings):
    _, manifest, calls, _ = benchmark
    client = TestClient(create_app(settings), headers={"Authorization": f"Bearer {settings.token}"})
    path = f"/v1/environments/{manifest['id']}/benchmarks"
    body = {"models": ["baseline"], "max_cases": 1, "protocol": "json_actions"}
    assert client.post(path, json=body).status_code == 422
    assert not calls
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    response = client.post(path, json=body | {"approved": True}, headers=headers)
    assert response.status_code == 201 and response.json()["summary"][0]["passed"] == 1
    assert len(calls) == 2
    assert client.post(path, json=body | {"approved": True}, headers=headers).status_code == 409
    assert len(calls) == 2


def test_environment_training_plan_keeps_existing_compute_gates(training, service):
    body = training.model_dump(mode="json") | {"method": "grpo_env"}
    spec = type(training).model_validate(body)
    plan = service.create(spec)
    job = next(m for m in plan["manifests"] if m["kind"] == "Job")
    volumes = job["spec"]["template"]["spec"]["volumes"]
    assert not any(v["name"] == "reward-model" for v in volumes)
    assert plan["status"] == "draft" and not spec.compute_budget
    with pytest.raises(ValueError, match="divisible"):
        type(training).model_validate(body | {"batch_size": 1, "gradient_accumulation_steps": 1})
    with pytest.raises(ValueError, match="Reward-model"):
        type(training).model_validate(body | {"reward_model_pvc": "unexpected"})


def test_api_auth_limits_and_cli(settings, monkeypatch, tmp_path):
    client = TestClient(create_app(settings))
    assert client.get("/v1/environments").status_code == 401
    client.headers["Authorization"] = f"Bearer {settings.token}"
    result = client.post("/v1/environments/example")
    assert result.status_code == 201
    identifier = result.json()["id"]
    assert client.get(f"/v1/environments/{'f' * 64}").status_code == 404
    assert client.post(f"/v1/environments/{identifier}/verify").json()["model_requests"] == 0
    assert (
        client.get(
            f"/v1/data/artifacts/environments/{identifier}/files/train.grpo.jsonl"
        ).status_code
        == 200
    )
    assert client.post("/v1/environments/imports", content="x" * 2_097_153).status_code == 413
    bad = client.post("/v1/environments/imports", json={"credential": "secret-canary"})
    assert bad.status_code == 422 and "secret-canary" not in bad.text
    assert (
        client.post(
            f"/v1/environments/{identifier}/benchmarks", json={"models": ["one"], "approved": 1}
        ).status_code
        == 422
    )
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "cli"))
    runner = CliRunner()
    result = runner.invoke(app, ["env", "example"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["check"]["model_requests"] == 0
    assert runner.invoke(app, ["env", "benchmark", "--help"]).exit_code == 0


@pytest.mark.parametrize("method", ["sft_env", "grpo_env"])
def test_real_trl_environment_training_on_local_tiny_model(environment, tmp_path, method):
    pytest.importorskip("trl")
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast
    from trl.chat_template_utils import add_response_schema, qwen3_training_chat_template

    from faraday_compute.source_data import sha
    from faraday_compute.training import train

    service, manifest, _, _ = environment
    folder = service.artifacts._folder("environments", manifest["id"])
    row = json.loads((folder / "train.grpo.jsonl").read_text().splitlines()[0])
    dataset = tmp_path / "tiny-train.jsonl"
    dataset.write_text(json.dumps(row) + "\n")
    vocab = {
        word: i for i, word in enumerate(["<pad>", "<|im_end|>", "<unk>", "hello", "good", "act"])
    }
    raw = Tokenizer(WordLevel(vocab, unk_token="<unk>"))
    raw.pre_tokenizer = Whitespace()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=raw,
        pad_token="<pad>",
        eos_token="<|im_end|>",
        unk_token="<unk>",
        chat_template=qwen3_training_chat_template,
    )
    tokenizer = add_response_schema(tokenizer)
    # Exercise the installed parser with the actual adapter schema/protocol as well as training.
    parsed = tokenizer.parse_response(
        '<tool_call>\n{"name":"act","arguments":{"action_json":"{\\"final\\":\\"wrong\\"}"}}\n</tool_call><|im_end|>',
        prefix="<|im_start|>assistant\n",
    )
    assert parsed["tool_calls"][0]["function"]["name"] == "act"
    adapter = ReplayTrainingEnvironment([row["task"]])
    adapter.reset(row["task"]["id"])
    assert adapter.act(**parsed["tool_calls"][0]["function"]["arguments"]) == "Answer recorded."
    assert adapter.get_reward() == 0
    base = tmp_path / "base"
    tokenizer.save_pretrained(base)
    GPT2LMHeadModel(
        GPT2Config(
            vocab_size=len(vocab),
            bos_token_id=1,
            n_positions=2048,
            n_embd=16,
            n_layer=1,
            n_head=2,
            eos_token_id=1,
            pad_token_id=0,
        )
    ).save_pretrained(base)
    config = {
        "method": method,
        "base_model_path": str(base),
        "dataset_path": str(dataset),
        "dataset_sha256": sha(dataset.read_bytes()),
        "output_path": str(tmp_path / "output"),
        "max_steps": 2,
        "max_length": 2048,
        "lora_rank": 2,
        "learning_rate": 0.0002,
        "batch_size": 1,
        "gradient_accumulation_steps": 2,
        "num_generations": 2,
        "max_completion_length": 256,
        "kl_beta": 0.04,
    }
    if method == "grpo_env":
        from faraday_compute.workflow_training import NoRewardSignalError

        with pytest.raises(ValueError, match="completion token budget"):
            train(config | {"max_completion_length": 4})
        with pytest.raises(NoRewardSignalError, match="no model exported"):
            train(config)
        report = json.loads((tmp_path / "output/training-report.json").read_text())
        assert report["status"] == "no_reward_signal"
        assert report["reward_signal"]["rollouts"] == 4
        assert report["reward_signal"]["groups"] == 2
        assert report["reward_signal"]["groups_with_reward_contrast"] == 0
        assert not report["exported"]
        assert not (tmp_path / "output/merged").exists()
        assert not (tmp_path / "output/adapter").exists()
        assert report["learning_kind"] == "verifiable_reward_rl"
    else:
        import torch
        from safetensors.torch import load_file

        with pytest.raises(ValueError, match="sequence limit"):
            train(config | {"max_length": 8})
        report = train(config)
        assert report["rows"] == 2 and report["training_tasks"] == 1
        assert report["learning_kind"] == "workflow_supervision"
        assert report["status"] == "completed_pending_evaluation"
        weights = load_file(tmp_path / "output/adapter/adapter_model.safetensors")
        # LoRA B starts at zero: optimizer counters alone are not evidence of weight updates.
        assert any(torch.count_nonzero(v).item() for k, v in weights.items() if "lora_B" in k)
        restored = GPT2LMHeadModel.from_pretrained(tmp_path / "output/merged")
        assert restored.config.vocab_size == len(vocab)
    assert report["steps"] == 2
    assert report["evidence_kind"] == "synthetic"
    from faraday_compute.environment_runtime import protocol_metadata

    assert report["protocol_contract"] == protocol_metadata()
    assert len(report["chat_template_sha256"]) == 64
