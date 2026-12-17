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
