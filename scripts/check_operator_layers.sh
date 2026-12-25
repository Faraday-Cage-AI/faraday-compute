#!/usr/bin/env bash
# CI has already built faraday-compute:check from HEAD. Rebuild the Python
# environment from scratch in another context with one changed source file.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git archive HEAD | tar -x -C "$work"
printf '\n# Operator layer check\n' >> "$work/src/faraday_compute/health_probe.py"
bash scripts/build_ci_image.sh --no-cache-filter dependencies,operator-base,package,operator \
    -f "$work/deploy/operator.Dockerfile" -t faraday-compute:next "$work"

python3 - <<'PY'
import json
import subprocess


def layers(tag):
    image = f"faraday-compute:{tag}"
    result = subprocess.check_output(["docker", "image", "inspect", image])
    return json.loads(result)[0]["RootFS"]["Layers"]


before, after = layers("check"), layers("next")
changed = [i for i, pair in enumerate(zip(before, after)) if pair[0] != pair[1]]
print(f"Changed layer indexes {changed} in {len(before)} layers")
if len(before) != len(after) or len(before) < 3 or changed != [len(before) - 1]:
    raise SystemExit("A source-only edit must replace just the final operator layer")
PY

docker run --rm --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --entrypoint python \
    faraday-compute:next -I -c '
import os, pathlib, sys
from faraday_compute.studio_assets import STUDIO_DIRECTORY, studio_built

assert os.getuid() == 10000
assert sys.prefix == "/app/.venv"
assert studio_built(STUDIO_DIRECTORY)
assert (STUDIO_DIRECTORY / "media/v1/runtime.bin").stat().st_size > 0
assert "Operator layer check" in (STUDIO_DIRECTORY.parent / "health_probe.py").read_text()
for path in ("/backups", "/data"):
    info = pathlib.Path(path).stat()
    assert (info.st_uid, info.st_gid, info.st_mode & 0o777) == (10000, 10000, 0o700)
'
# Use the actual interpreter in both builds. The edited probe must have
# matching bytecode too, and none of these modules should need recompilation.
for tag in check next; do
    docker run --rm -i --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --entrypoint python \
        "faraday-compute:$tag" -I -B - <<'PYTHON'
import importlib, importlib.util, pathlib, sys, time

compiled = set()
def observe(event, args):
    if event == "compile":
        compiled.add(args[1])

sys.addaudithook(observe)
start = time.monotonic()
for name in ("faraday_compute.cli", "faraday_compute.api", "faraday_compute.health_probe",
             "fastapi.applications", "typer.main"):
    mod = importlib.import_module(name)
    source = pathlib.Path(mod.__file__)
    assert str(source) not in compiled, f"Recompiled {source} at startup"
    header = pathlib.Path(mod.__cached__).read_bytes()[:16]
    assert header[4:8] == (3).to_bytes(4, "little"), f"Expected checked hash for {source}"
    assert header[8:] == importlib.util.source_hash(source.read_bytes()), f"Stale {source}"
print(f"Loaded verified application and library caches in {time.monotonic() - start:.3f}s")
PYTHON
done

docker image history --no-trunc --format '{{.Size}} {{.CreatedBy}}' faraday-compute:next |
    grep -E 'COPY (/runtime/|/fixed/|/bytecode/|/release/)' || true
