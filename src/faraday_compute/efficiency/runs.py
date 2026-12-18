"""One private study per home operator. No model paths, texts or credentials over HTTP."""

import fcntl
import json
import math
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from ..compute_policy import require_local_compute
from . import distill, record_cpu, records
from .study import Request, TaskLabels, calibration_data, labels, load_study, questions, summarize


class Busy(Exception):
    pass


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, allow_nan=False))
    tmp.replace(path)


@contextmanager
def locked(folder):
    # The parent owns the descriptor until the worker thread finishes. Pass a copy
    # to the child too, so a restarted operator cannot double-book that device.
    with (folder / ".gpu.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy from exc
        yield handle


def work(folder, tenant, job, bits, fd):
    # Only runtime paths. Never forward Studio's token or the operator's cloud environment.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "CUDA_VISIBLE_DEVICES") if k in os.environ}
    env["HOME"] = str(job)
    env["PYTHONPATH"] = os.pathsep.join(str(Path(p).resolve()) for p in sys.path if p)
    with (job / "worker.log").open("ab") as log:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "faraday_compute.efficiency.worker",
                str(folder),
                tenant,
                str(bits),
            ],
            cwd=job,
            env=env,
            pass_fds=(fd,),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            check=True,
            timeout=1800,
        )


def report(model, entry, expected, price, *, token_labels=None):
    extract = entry["result"]["mode"] == "operands"
    if (entry.get("calibrated") or extract) and (
        (not extract and entry["calibrated"] is not True)
        or not math.isfinite(entry["fit_s"])
        or entry["fit_s"] <= 0
        or type(entry["fit_examples"]) is not int
        or not 16 <= entry["fit_examples"] <= 512
    ):
        raise ValueError("Expected a complete numerical fit")
    return {
        "model": model,
        "device": entry["device"],
        "compute": entry["compute"],
        "bits": entry["bits"],
        **(
            {key: entry[key] for key in ("classifier_layers", "total_layers", "label_count")}
            if "classifier_layers" in entry
            else {}
        ),
        **(
            {key: entry[key] for key in ("document_layers", "total_layers")}
            if "document_layers" in entry
            else {}
        ),
        **({"field_kernel": entry["field_kernel"]} if entry.get("field_kernel") else {}),
        "repeat": entry["repeat"],
        "load_s": entry["load_s"],
        "weight_bytes": entry["weight_bytes"],
        "hourly_usd": price,
        **(
            {
                "calibrated": not extract,
                "fit_s": entry["fit_s"],
                "fit_examples": entry["fit_examples"],
                "fit_usd": entry["fit_s"] * price / 3600 if price else None,
            }
            if entry.get("calibrated") or extract
            else {}
        ),
        **summarize(entry["result"], expected, price, token_labels=token_labels),
    }


def check_head(req, entry):
    if entry.get("field_kernel") != req.field_kernel:
        raise ValueError("Document kernel mismatch")
    if req.document_layers is not None:
        actual, total = entry.get("document_layers"), entry.get("total_layers")
        if (
            type(actual) is not int
            or type(total) is not int
            or actual != req.document_layers
            or not 1 <= actual < total
            or "classifier_layers" in entry
            or "label_count" in entry
        ):
            raise ValueError("Document depth mismatch")
        return
    if "document_layers" in entry:
        raise ValueError("Unexpected document depth")
    depth = req.classifier_layers
    actual, total, labels = (
        entry.get(k) for k in ("classifier_layers", "total_layers", "label_count")
    )
    if depth is None:
        if any(k in entry for k in ("classifier_layers", "total_layers", "label_count")):
            raise ValueError("Unexpected classifier")
    elif (
        any(type(n) is not int for n in (actual, total, labels))
        or not 1 <= actual <= total
        or not 2 <= labels <= 16
        or actual != (total if depth == "all" else depth)
    ):
        raise ValueError("Classifier does not match the request")


def control_report(raw, expected, token_labels):
    elapsed = raw["seconds"]
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed <= 0:
        raise ValueError("Invalid CPU time")
    pairs = list(zip(raw["predictions"], expected, strict=True))
    mixed = isinstance(token_labels, TaskLabels)
    for i, (guess, _) in enumerate(pairs):
        allowed = token_labels.specs[token_labels.tasks[i]].labels if mixed else token_labels
        if guess not in allowed:
            raise ValueError("Invalid CPU prediction")
    return {
        "seconds": elapsed,
        "count": len(pairs),
        "correct": sum(x == y for x, y in pairs),
        "false_ship": sum(x == "ship" and y == "hold" for x, y in pairs),
        **({"worst_task_accuracy": token_labels.weakest(pairs)} if mixed else {}),
    }


def execute(folder, job, req, study, expected, info, lock):
    try:
        token_labels = None
        if study.tasks:
            token_labels = TaskLabels(
                tuple(r["task"] for r in questions(folder, study)), study.tasks
            )
        elif study.single_token:
            token_labels = study.numeric.labels
        seen = set()
        errors = []
        requested = {
            (v.bits, v.width, v.mode, i, fitted)
            for v in req.variants
            for i in range(1, req.repeats + 1)
            for fitted in ([False, True] if req.calibrate else [False])
        }
        for bits in dict.fromkeys(v.bits for v in req.variants):
            try:
                work(folder, study.tenant, job, bits, lock.fileno())
            except (subprocess.SubprocessError, OSError):
                errors.append(bits)
            if (job / "receipts.jsonl").exists():
                lines = (job / "receipts.jsonl").read_text().splitlines()
                for line in lines[len(seen) :]:
                    entry = json.loads(line)
                    raw = entry["result"]
                    key = (
                        entry["bits"],
                        raw["width"],
                        raw["mode"],
                        entry["repeat"],
                        entry.get("calibrated", False),
                    )
                    if key not in requested or key in seen or key[0] != bits:
                        raise ValueError("Unexpected receipt")
                    check_head(req, entry)
                    if "reader" in entry:
                        if (
                            not study.operations_sha256
                            or "reader" in info
                            or bits != req.variants[0].bits
                        ):
                            raise ValueError("Unexpected document reader")
                        info["reader"] = record_cpu.report(
                            job, entry["reader"], expected, kernel=req.field_kernel
                        )
                    if "cpu_control" in entry:
                        if req.classifier_layers is None or seen:
                            raise ValueError("Unexpected CPU control")
                        info["cpu_control"] = control_report(
                            entry["cpu_control"], expected, token_labels
                        )
                    seen.add(key)
                    info["rows"].append(
                        report(
                            req.model, entry, expected, study.hourly_usd, token_labels=token_labels
                        )
                    )
            if req.distill and bits not in errors:
                data = json.loads((job / f"transfer-{bits}.json").read_bytes())
                if data["bits"] != bits:
                    raise ValueError("Wrong student precision")
                info.setdefault("students", []).append(
                    distill.report(data, expected, study.hourly_usd)
                )
            info["failed_bits"] = errors
            save(job / "summary.json", info)
        missing_reader = any(v.mode == "operands" for v in req.variants) and "reader" not in info
        if errors or seen != requested or missing_reader:
            info["state"] = "partial" if info["rows"] else "failed"
        else:
            info["state"] = "completed"
    except Exception:
        info["state"] = "failed"
    finally:
        # Keep the visible state running until another job can acquire the GPU.
        try:
            save(job / "terminal.json", info)
        finally:
            lock.close()
        _publish_terminal(job)


def _publish_terminal(job):
    # A polling reader may win the rename after release, including after a crash.
    with suppress(FileNotFoundError):
        (job / "terminal.json").replace(job / "summary.json")


def new_run(folder, key, stamp, source):
    job = folder / "runs" / str(key)
    job.mkdir(parents=True, mode=0o700, exist_ok=False)
    info = {
        "id": str(key),
        "study": stamp,
        "source": source,
        "started": datetime.now(UTC).isoformat(),
        "rows": [],
        "state": "running",
    }
    return job, info


def _claim(lock):
    # Tolerate a concurrent status check without waiting on a GPU job.
    for delay in (0.002, 0.008, 0.020, None):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError as exc:
            if delay is None:
                raise Busy from exc
            time.sleep(delay)


def start(folder, tenant, req: Request):
    require_local_compute()
    study, stamp = load_study(folder, tenant)
    if not req.approved or req.study != stamp:
        raise ValueError("Stale or unapproved request")
    study.checkpoint(req.model)
    if req.field_kernel in records.GLOSSARY_KERNELS:
        records.glossary(folder, study)
    expected = labels(folder, study)
    if any(v.mode == "operands" for v in req.variants) and not study.operations_sha256:
        raise ValueError("No document operations installed")
    if req.classifier_layers is not None and not study.single_token:
        raise ValueError("Classifier requires single-token labels")
    if study.single_token and not req.calibrate:
        raise ValueError("Use a paired single-token study")
    if req.calibrate:
        fit_rows = calibration_data(folder, study)
        if req.distill:
            distill.dataset(folder, study, fit_rows)
        if study.numeric and not set(expected).issubset(study.numeric.labels):
            raise ValueError("Study labels do not match calibration")
    # Ownership of this open file is transferred to the worker thread.
    lock = (folder / ".gpu.lock").open("a")
    try:
        _claim(lock)
        job, info = new_run(folder, req.id, stamp, "local")
        if req.distill:
            info["distill"] = True
        if req.document_layers is not None:
            info["document_layers"] = req.document_layers
            if req.field_kernel:
                info["field_kernel"] = req.field_kernel
        if req.classifier_layers is not None:
            info["classifier_layers"] = req.classifier_layers
        info["model"] = req.model
        info["expected"] = len(req.variants) * req.repeats * (2 if req.calibrate else 1)
        (job / "request.json").write_text(req.model_dump_json())
        save(job / "summary.json", info)
        threading.Thread(
            target=execute, args=(folder, job, req, study, expected, info, lock), daemon=False
        ).start()
    except BaseException:
        lock.close()
        raise


def overview(folder, tenant, run_id: UUID | None = None):
    if not folder:
        return {"available": False}
    study, stamp = load_study(folder, tenant)
    count = len(labels(folder, study))
    if run_id is not None:
        # Archive links remain useful after a run leaves the recent list.
        target = folder / "runs" / str(UUID(str(run_id))) / "summary.json"
        summaries = [target] if target.is_file() else []
    else:
        summaries = sorted(
            (folder / "runs").glob("*/summary.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )
    runs = []
    for path in summaries[:48]:
        info = json.loads(path.read_bytes())
        if info["study"] != stamp or info["id"] != path.parent.name:
            continue
        if info["state"] == "running":
            try:
                with locked(folder):
                    if info.get("source") == "local":
                        _publish_terminal(path.parent)
                    info = json.loads(path.read_bytes())
                    if info["study"] != stamp or info["id"] != path.parent.name:
                        continue
                    if info["state"] == "running":
                        info["state"] = "interrupted"
                        save(path, info)
            except Busy:
                pass
        runs.append(info)
    return {
        "available": True,
        "study": stamp,
        "count": count,
        "backend": study.backend,
        "hourly_usd": study.hourly_usd,
        "models": [m.name for m in study.checkpoints],
        "max_tokens": study.max_tokens,
        "can_distill": study.transfer is not None,
        "can_calibrate": bool(study.specs),
        **({"task_count": len(study.tasks)} if study.tasks else {}),
        "category_calibration": any(s.category for s in study.specs),
        "learn_cutoffs": any(s.learn_cutoffs for s in study.specs),
        "single_token": study.single_token,
        "can_classify": study.single_token,
        "can_extract": bool(study.operations_sha256),
        **({"can_use_glossary": True} if study.glossary_sha256 else {}),
        "runs": runs,
    }
