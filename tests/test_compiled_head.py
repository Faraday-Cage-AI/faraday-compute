import hashlib
import io
import json
import subprocess
import sys
import zipfile

import pytest

from faraday_compute.efficiency.compiled import (
    Compiled,
    compile_scores,
    domain,
    equivalents,
    package,
)
from faraday_compute.efficiency.structured import encode, varied


def test_domain_is_exhaustive_and_label_free():
    keys = set(domain())
    assert len(keys) == 17600
    for case in varied(1000, 41653):
        assert keys.issuperset(encode(case.kind, case.prompt).features)
    # Both requested keys and every candidate undergo the same renaming.
    for key in ("LACA", "LACC", "LACF"):
        views = list(equivalents(key))
        assert len(set(views)) == 24
        assert all((v[1] == v[3]) == (key[1] == key[3]) for v in views)
        assert all((v[2] == v[3]) == (key[2] == key[3]) for v in views)
    for code in ("AAPA", "RCFG", "BCCM", "FAHG"):
        for v in equivalents(code):
            assert v in keys and v[:2] == code[:2]
            assert ord(v[2]) - ord(v[3]) == ord(code[2]) - ord(code[3])


def test_no_rule_shortcut_or_partial_checkpoint(tmp_path):
    scores = dict.fromkeys(domain(), [1.0, 0.0, -1.0])
    request = "Available = 87, Required = 89"
    feature = encode("available", request).features[0]
    scores[feature] = [0.0, 1.0, 0.0]  # Intentionally wrong.
    direct = compile_scores(scores)
    avg = compile_scores(scores, support={"AAFG": 13})

    def load(b):
        return Compiled(b, hashlib.sha256(b).hexdigest())

    model = load(direct)
    assert model.infer("available", request) == "ship"
    assert load(avg).infer("available", request) == "hold"
    with pytest.raises(ValueError):
        model.infer("chat", request)
    with pytest.raises(ValueError):
        load(direct[:-12])
    with pytest.raises(ValueError):
        Compiled(direct, "0" * 64)
    code = package(direct)
    assert code == package(direct)
    with zipfile.ZipFile(io.BytesIO(code)) as z:
        assert set(z.namelist()) == {
            "runtime/__init__.py",
            "runtime/codec.py",
            "runtime/handler.py",
            "runtime/compiled.py",
            "runtime/checkpoint.bin",
        }
        z.extractall(tmp_path)
    # The same model must run with no installed packages or API connection.
    script = """from runtime.handler import handle
import json
print(json.dumps(handle([['available', 'Available = 87, Required = 89']], None)))
for bad in ([], [['release', 'abc', 'hold']], [['chat', 'x']], [['release','x']] * 33):
    try:
        handle(bad, None)
    except ValueError:
        continue
    raise AssertionError('invalid batch')
"""
    actual = subprocess.check_output(
        [sys.executable, "-S", "-c", script], cwd=tmp_path, env={}, text=True
    )
    assert json.loads(actual) == ["ship"]
    scores[feature] = [0, 0, float("inf")]
    with pytest.raises(ValueError):
        compile_scores(scores)
    del scores[feature]
    with pytest.raises(ValueError):
        compile_scores(scores)


def test_expanded_view_preserves_order_flags_and_pointers():
    from faraday_compute.efficiency.expanded import spread

    keys = set(domain())
    changed = False
    for k in keys:
        v = spread(k)
        assert v in keys and v[:2] == k[:2]
        if k.startswith("L"):
            assert v == k
            continue
        assert (k[2] == k[3]) == (v[2] == v[3])
        assert (k[2] < k[3]) == (v[2] < v[3])
        assert spread(k[:2] + k[:1:-1])[2:] == v[:1:-1]
        changed |= k != v
    assert changed


def test_extra_evidence_can_change_prediction_without_changing_runtime():
    from faraday_compute.efficiency.expanded import compile_expanded, spread

    prompt = "Available = 116, Required = 100"
    key = encode("available", prompt).features[0]
    other = spread(key)
    scores = dict.fromkeys(domain(), [1.0, 0.0, 0.0])
    counts = {other: 100}
    with pytest.raises(ValueError):
        compile_expanded(scores, {})
    with pytest.raises(ValueError):
        compile_expanded(scores, {"other": 1})

    def decide(blob):
        return Compiled(blob, hashlib.sha256(blob).hexdigest()).infer("available", prompt)

    assert decide(compile_expanded(scores, counts)) == "hold"
    scores[other] = [0.0, 1.0, 0.0]
    assert decide(compile_scores(scores, support=counts)) == "hold"
    assert decide(compile_expanded(scores, counts)) == "ship"


def test_operator_inventory_matches_packaged_scores_for_all_grades_and_boundaries():
    from faraday_compute.efficiency import try_head

    # Include ties and deliberately unsafe scores so a rule shortcut cannot pass.
    scores = {key: [0, (i * 17 % 5) - 2, 0] for i, key in enumerate(domain())}
    scores[encode("release", "Stock 1 | Reserved 1 | Order 7 | QA D").features[0]] = [0, 2, 0]
    blob = compile_scores(scores)
    operator = try_head._decode(package(blob))
    reference = Compiled(blob, hashlib.sha256(blob).hexdigest())
    wrong = try_head.Release(task="release", stock=1, reserved=1, qa="D", order=7)
    assert try_head._one(operator, wrong) == "ship"
    values = [*range(24), 10**9 - 1, 10**9]
    for stock in values:
        for needed in values:
            prompt = f"Available = {stock}, Required = {needed}"
            available = try_head.Available(task="available", available=stock, required=needed)
            assert try_head._one(operator, available) == reference.infer("available", prompt)
            for grade in "ABCD":
                for reserved in (0, 11, 10**9):
                    prompt = f"Stock {stock} | Reserved {reserved} | QA {grade} | Order {needed}"
                    release = try_head.Release(
                        task="release", stock=stock, reserved=reserved, qa=grade, order=needed
                    )
                    assert try_head._one(operator, release) == reference.infer("release", prompt)
