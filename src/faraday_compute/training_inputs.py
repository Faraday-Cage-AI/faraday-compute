"""Export exact training inputs and stage them on explicitly mounted local volumes."""

import io
import json
import os
import re
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .data import read_dataset
from .model_snapshot import inspect_model, plain_path, regular_digest
from .models import TrainingSpec
from .render import LABEL, namespace_for
from .reward_artifact import verify_reward
from .service import digest_for
from .source_data import encode, sha
from .store import Conflict
from .training_draft_models import TrainingDraftSpec
from .training_drafts import TRAINING_FILES, TrainingDrafts

MAX_DATA_BYTES = 32 * 1024**2
MAX_MANIFEST_BYTES = 1024**2


def validate_plan(plan, expected):
    if (
        digest_for(plan["spec"], plan["manifests"], plan["target_context"], plan.get("provenance"))
        != expected
        or plan["digest"] != expected
    ):
        raise Conflict("Input package does not match the reviewed plan digest")
    spec = TrainingSpec.model_validate(plan["spec"])
    if (
        not re.fullmatch(r"[a-f0-9]{32}", plan["id"])
        or plan["namespace"] != namespace_for(spec, plan["id"])
        or not any(
            item.get("kind") == "Namespace"
            and item.get("metadata", {}).get("name") == plan["namespace"]
            and item.get("metadata", {}).get("labels", {}).get(LABEL) == plan["id"]
            for item in plan["manifests"]
        )
    ):
        raise Conflict("Input package plan identity does not match its reviewed resources")
    source = plan.get("provenance", {}).get("source")
    if (
        not source
        or source["kind"] not in ("datasets", "environments")
        or source["file"] != TRAINING_FILES[spec.method]
        or spec.dataset_path != f"/datasets/{source['id']}/{source['file']}"
        or spec.dataset_sha256 != source["sha256"]
    ):
        raise Conflict("Use a learning draft with reviewed data to prepare training inputs")
    return spec, source


class TrainingInputs:
    def __init__(self, service):
        self.service = service
        self.drafts = TrainingDrafts(service.settings, service)

    def prepare(self, identifier, db=None):
        plan = self.service.get(identifier)
        self.service._verify(plan)
        spec, source = validate_plan(plan, plan["digest"])
        current = self.drafts._source(
            TrainingDraftSpec(
                name=spec.name,
                method=spec.method,
                source={"kind": source["kind"], "id": source["id"]},
            ),
            db,
        )
        if current != source:
            raise Conflict("The reviewed data version changed; create a new learning draft")
        path = self.drafts.artifacts._folder(source["kind"], source["id"]) / source["file"]
        if path.stat().st_size > MAX_DATA_BYTES:
            raise ValueError("Training input packages support at most 32 MiB of training examples")
        data = path.read_bytes()
        if sha(data) != spec.dataset_sha256:
            raise Conflict("Training file integrity check failed")
        manifest = {"schema_version": 1, "plan": plan, "data_file": "training.jsonl"}
        if len(encode(manifest)) > MAX_MANIFEST_BYTES:
            raise ValueError("Training input manifest exceeds 1 MiB")
        return manifest, data

    def describe(self, identifier):
        manifest, data = self.prepare(identifier)
        plan = manifest["plan"]
        spec, source = validate_plan(plan, plan["digest"])
        return {
            "plan_id": plan["id"],
            "plan_digest": plan["digest"],
            "filename": f"{plan['id']}-inputs.zip",
            "source": source,
            "training_bytes": len(data),
            "model_sha256": spec.base_model_sha256,
            "volumes": [
                {"role": "model", "pvc": spec.base_model_pvc, "path": spec.base_model_path},
                {"role": "data", "pvc": spec.dataset_pvc, "path": spec.dataset_path},
                *(
                    [
                        {
                            "role": "reward",
                            "pvc": spec.reward_model_pvc,
                            "path": spec.reward_model_path,
                        }
                    ]
                    if spec.method == "grpo"
                    else []
                ),
            ],
            "cluster_verified": False,
            "workload_started": False,
        }

    def package(self, identifier, actor="local-operator"):
        with self.service.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            manifest, data = self.prepare(identifier, db)
            self.service.store._event(
                db,
                identifier,
                "training_inputs_exported",
                {
                    "actor": actor,
                    "plan_digest": manifest["plan"]["digest"],
                    "dataset_sha256": manifest["plan"]["spec"]["dataset_sha256"],
                    "training_bytes": len(data),
                },
            )
        # The source check and export authorization commit together. An already-
        # authorized download may finish after a subsequent withdrawal.
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in (
                ("training-inputs.json", encode(manifest)),
                ("training.jsonl", data),
            ):
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100600 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, content)
        return stream.getvalue()


def _load_package(path: Path, expected: str):
    path = plain_path(path)
    if path.stat().st_size > MAX_DATA_BYTES + MAX_MANIFEST_BYTES + 65536:
        raise ValueError("Training input package exceeds its size limit")
    with zipfile.ZipFile(path) as archive:
        items = archive.infolist()
        if len(items) != 2 or {i.filename for i in items} != {
            "training-inputs.json",
            "training.jsonl",
        }:
            raise ValueError("Input package must contain only its manifest and training file")
        for item in items:
            limit = (
                MAX_MANIFEST_BYTES if item.filename == "training-inputs.json" else MAX_DATA_BYTES
            )
            if item.file_size > limit:
                raise ValueError("Training input package exceeds its size limit")
        manifest = json.loads(archive.read("training-inputs.json"))
        if manifest.get("schema_version") != 1 or manifest.get("data_file") != "training.jsonl":
            raise ValueError("Unsupported training input package")
        plan = manifest["plan"]
        spec, _ = validate_plan(plan, expected)
        data = archive.read("training.jsonl")
    if sha(data) != spec.dataset_sha256:
        raise ValueError("Training file SHA-256 mismatch")
    return plan, spec, data


def load_package(path: Path, expected: str):
    try:
        return _load_package(path, expected)
    except (zipfile.BadZipFile, KeyError, TypeError, AttributeError, NotImplementedError):
        raise ValueError(
            "Invalid training input package; download it again from the reviewed plan"
        ) from None


def destination(root: Path, mounted: str, prefix: str):
    root = plain_path(root)
    if not root.is_dir():
        raise ValueError("Volume roots must already be mounted directories")
    relative = PurePosixPath(mounted).relative_to(prefix)
    if not relative.parts or any(part in (".", "..") for part in relative.parts):
        raise ValueError("Invalid input destination")
    return root, plain_path(root.joinpath(*relative.parts))


def separate(paths):
    for index, first in enumerate(paths):
        for second in paths[index + 1 :]:
            if first == second or first in second.parents or second in first.parents:
                raise ValueError("Use separate, non-overlapping source and volume directories")


@contextmanager
def lock_target(target):
    # A trusted local operator owns these directories. This lock prevents competing
    # Faraday writers, not a malicious process with write access to the same filesystem.
    target.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    lock = target.parent / (".faraday-" + sha(target.name.encode())[:20] + ".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise Conflict(
            "Input staging is locked; check for another writer or an interrupted copy"
        ) from None
    try:
        os.close(fd)
        yield
    finally:
        lock.unlink()


def copy_tree(source, target, expected, verifier):
    with lock_target(target):
        if target.exists():
            verifier(target, expected)
            return "reused"
        temporary = Path(tempfile.mkdtemp(prefix=".faraday-copy-", dir=target.parent))
        temporary.chmod(0o750)
        try:
            for root, dirs, names in os.walk(source, followlinks=False):
                out = temporary / Path(root).relative_to(source)
                for name in dirs:
                    if (Path(root) / name).is_symlink():
                        raise ValueError("Input changed during staging")
                    (out / name).mkdir(mode=0o750)
                for name in names:
                    item = Path(root) / name
                    regular_digest(item)
                    with os.fdopen(
                        os.open(item, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
                    ) as src:
                        with (out / name).open("xb") as dest:
                            (out / name).chmod(0o640)
                            shutil.copyfileobj(src, dest, 1024**2)
                            dest.flush()
                            os.fsync(dest.fileno())
            verifier(temporary, expected)
            if target.exists():
                raise Conflict("Input destination appeared while staging; nothing was overwritten")
            temporary.rename(target)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    return "copied"


def copy_data(data, target, digest):
    with lock_target(target):
        if target.exists():
            if regular_digest(target)[0] != digest:
                raise Conflict("Existing training data differs; choose an empty volume location")
            return "reused"
        fd, name = tempfile.mkstemp(prefix=".faraday-copy-", dir=target.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o640)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temporary, target)  # Fails if another writer created the destination.
        finally:
            temporary.unlink()
    return "copied"


def stage_inputs(
    package,
    expected_plan_digest,
    model_volume,
    data_volume,
    *,
    model_source=None,
    model_digest=None,
    reward_volume=None,
    reward_source=None,
    verify_only=False,
):
    plan, spec, data = load_package(package, expected_plan_digest)
    # Validate examples before any volume is changed, even for a hand-edited package.
    with tempfile.TemporaryDirectory(prefix="faraday-check-inputs-") as directory:
        path = Path(directory) / "training.jsonl"
        path.write_bytes(data)
        path.chmod(0o600)
        read_dataset(path, spec.method, spec.dataset_sha256)
    expected_model = spec.base_model_sha256 or model_digest
    if not expected_model:
        raise ValueError(
            "Pin base_model_sha256 in a new plan or provide --model-digest from inspect-model"
        )
    if spec.base_model_sha256 and model_digest and model_digest != spec.base_model_sha256:
        raise Conflict("Model digest conflicts with the reviewed plan")
    roots, targets = [], {}
    for role, root, mounted, prefix in (
        ("model", model_volume, spec.base_model_path, "/models"),
        ("data", data_volume, spec.dataset_path, "/datasets"),
    ):
        root, target = destination(root, mounted, prefix)
        roots.append(root)
        targets[role] = target
    if spec.method == "grpo":
        if reward_volume is None:
            raise ValueError("GRPO requires --reward-volume for the reviewed reward model")
        root, targets["reward"] = destination(reward_volume, spec.reward_model_path, "/rewards")
        roots.append(root)
    elif reward_volume is not None or reward_source is not None:
        raise ValueError("Reward inputs apply only to GRPO")
    sources = []
    if not verify_only:
        if model_source is None:
            raise ValueError("Provide --model-source with the approved local model")
        model_source = plain_path(model_source)
        sources.append(model_source)
        inspect_model(model_source, expected_model)
        if spec.method == "grpo":
            if reward_source is None:
                raise ValueError("GRPO requires --reward-source")
            reward_source = plain_path(reward_source)
            sources.append(reward_source)
            verify_reward(reward_source, spec.reward_model_sha256)
    separate([*roots, *sources])
    if targets["model"].exists():
        inspect_model(targets["model"], expected_model)
    if targets["data"].exists() and regular_digest(targets["data"])[0] != spec.dataset_sha256:
        raise Conflict("Existing training data differs; choose an empty volume location")
    if "reward" in targets and targets["reward"].exists():
        verify_reward(targets["reward"], spec.reward_model_sha256)
    copied = {}
    if not verify_only:
        copied["model"] = copy_tree(model_source, targets["model"], expected_model, inspect_model)
        if reward_source is not None:
            copied["reward"] = copy_tree(
                reward_source, targets["reward"], spec.reward_model_sha256, verify_reward
            )
        copied["data"] = copy_data(data, targets["data"], spec.dataset_sha256)
    snapshot = inspect_model(targets["model"], expected_model)
    rows, digest = read_dataset(targets["data"], spec.method, spec.dataset_sha256)
    if "reward" in targets:
        verify_reward(targets["reward"], spec.reward_model_sha256)
    return {
        "status": "local_inputs_verified" if verify_only else "local_inputs_staged",
        "plan_id": plan["id"],
        "plan_digest": plan["digest"],
        "model_sha256": snapshot["sha256"],
        "model_digest_bound_to_plan": bool(spec.base_model_sha256),
        "dataset_sha256": digest,
        "training_rows": len(rows),
        "paths": {key: str(value) for key, value in targets.items()},
        "copies": copied,
        "cluster_verified": False,
        "workload_started": False,
        "remaining": [
            "Verify these mounts are the recorded PVCs in the plan namespace and context.",
            "Confirm UID/GID 10000 can read inputs; prepare separate writable output storage.",
            "Check image, GPU fit, network isolation, storage encryption and the job budget.",
            "Review and approve the exact job plan before submitting.",
            *(
                []
                if spec.base_model_sha256
                else ["Pin this hash as base_model_sha256 in a new plan to verify it at runtime."]
            ),
        ],
    }
