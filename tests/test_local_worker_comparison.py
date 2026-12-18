"""Exercise the actual LoRA inference loop on CPU-only CI with tiny tensor stand-ins."""

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from faraday_compute.local_lora import prediction


@pytest.fixture
def worker():
    # Isolate optional Apple-only imports, even when the host has real MLX installed.
    name = "faraday_compute.local_lora.worker"
    spec = spec_from_file_location(name, Path(prediction.__file__).with_name("worker.py"))
    module = module_from_spec(spec)
    imports = (
        "mlx",
        "mlx.core",
        "mlx.nn",
        "mlx.optimizers",
        "mlx.utils",
        "mlx_lm.tuner.trainer",
        "mlx_lm.tuner.utils",
        "mlx_lm.utils",
        "transformers",
    )
    with patch.dict(sys.modules, {key: MagicMock() for key in imports}):
        spec.loader.exec_module(module)
    return module


def tensor(value):
    return SimpleNamespace(shape=(1,), dtype="f16", value=value)


@pytest.fixture
def exercise(worker, tmp_path, monkeypatch):
    old = uuid4()
    for identifier, data in ((old, b"earlier"), (uuid4(), b"latest")):
        folder = tmp_path / identifier.hex
        folder.mkdir()
        (folder / worker.ADAPTER).write_bytes(data)
    monkeypatch.chdir(folder)
    events = []
    weights = {
        b"earlier": {"a": tensor(1), "b": tensor(2)},
        b"latest": {"a": tensor(3), "b": tensor(4)},
    }
    current = {}
    model = MagicMock()
    model.parameters.return_value = current
    model.trainable_parameters.return_value = current
    model.load_weights.side_effect = lambda items, strict: current.update(items)

    def attach(target):
        assert target is model and not current
        events.append("attach")
        return {"a": tensor(0), "b": tensor(0)}

    def read(stream, *, format):
        assert format == "safetensors"
        return weights[stream.read()]

    def evaluate(target, tokenizer, inputs):
        assert target is model and inputs.prompts in (["One", "Two"], ["One+", "Two+"])
        state = tuple(t.value for t in current.values())
        events.append((state, inputs.labels))
        index = {(): int(inputs.labels[0] == "A"), (3, 4): 1, (1, 2): 0}[state]
        return [worker.Choice(index=i, ms=2) for i in (index, 1 - index)]

    worker.attach = attach
    worker.mx.load.side_effect = read
    worker.mx.array_equal.side_effect = lambda a, b: SimpleNamespace(item=lambda: a == b)
    worker.tree_flatten = lambda values: values.items()
    worker.evaluate_batch = evaluate

    def infer(labels, *, different=False):
        batch = prediction.PairedInput(
            evaluate=True,
            prompts=["One", "Two"],
            labels=("A", "B"),
            adapter_sha256=worker.digest(b"latest"),
            earlier=prediction.EarlierInput(
                run_id=old,
                adapter_sha256=worker.digest(b"earlier"),
                labels=labels,
            ),
        )
        if different:
            batch.earlier = prediction.DifferentInputs(
                **batch.earlier.model_dump(), prompts=["One+", "Two+"]
            )
        return worker.infer(model, None, batch)

    return infer, events, weights, model


@pytest.mark.parametrize("labels", [("A", "B"), ("First", "Second")])
def test_compare_reuses_only_identical_bases_and_replaces_both_tensors(exercise, labels):
    infer, events, _, model = exercise
    pair = infer(labels)
    latest = ("A", "B")
    bases = [((), latest)] if latest == labels else [((), latest), ((), labels)]
    assert events == [*bases, "attach", ((3, 4), latest), ((1, 2), labels)]
    assert model.load_weights.call_count == 2
    assert [v.base.index for v in pair.predictions] == [1, 0]
    assert [v.base.index for v in pair.earlier] == ([1, 0] if labels == latest else [0, 1])
    assert [v.tuned.index for v in pair.predictions] == [1, 0]
    assert [v.tuned.index for v in pair.earlier] == [0, 1]


def test_distinct_inputs_need_separate_base_answers_with_identical_labels(worker, exercise):
    infer, _, _, _ = exercise
    calls = []
    original = worker.evaluate_batch

    def evaluate(target, tokenizer, inputs):
        calls.append(inputs.prompts)
        return original(target, tokenizer, inputs)

    worker.evaluate_batch = evaluate
    infer(("A", "B"), different=True)
    assert calls == [["One", "Two"], ["One+", "Two+"]] * 2


@pytest.mark.parametrize("problem", ["missing", "shape", "dtype", "ignored"])
def test_second_adapter_cannot_inherit_the_first_adapters_weights(exercise, problem):
    infer, events, weights, model = exercise
    earlier = weights[b"earlier"]
    if problem == "missing":
        del earlier["b"]
    elif problem == "shape":
        earlier["b"].shape = (2,)
    elif problem == "dtype":
        earlier["a"].dtype = "f32"
    else:
        # A permissive model loader silently ignored the replacement.
        apply = model.load_weights.side_effect
        model.load_weights.side_effect = lambda items, strict: (
            apply(items, strict) if model.load_weights.call_count == 1 else None
        )
    with pytest.raises(ValueError, match="Incomplete adapter|Adapter failed to reload"):
        infer(("A", "B"))
    assert events == [((), ("A", "B")), "attach", ((3, 4), ("A", "B"))]
