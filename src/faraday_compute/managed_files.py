"""Stage only approved training inputs; keep held-out data on the operator.

Shared artifact storage is separate from the operator's database. Jobs
receive individual read-only subdirectories, never the whole artifact mount.
"""

import os
import re
import stat
from pathlib import Path

from .connectors import strict_json
from .customer_compute import verify_data_target
from .model_snapshot import MAX_BYTES, inspect_model, plain_path, require_components, snapshot_files
from .reward_artifact import verify_reward, verify_reward_manifest
from .source_data import SourceStore, encode, sha
from .store import Conflict
from .training_artifact import TrainingBinding, binding_for, verify, verify_adapter


def read_file(path: Path, limit=1024 * 1024):
    path = plain_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Managed input must be a bounded regular file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Managed input exceeds its byte limit")
    return data


AWS_INPUT_LIMIT = 5 * 1024**3


class ModelFilesUnavailable(Conflict):
    """The operator rejected local files before starting a worker."""


def model_file_status(directory: Path, *, aws: bool, reward_sha256=None) -> str:
    """Inspect the selected folder, without hashing weights while reviewing a quote."""
    try:
        sizes = {}
        total = 0
        for name, path in snapshot_files(directory):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or (
                name.endswith(".safetensors") and not info.st_size
            ):
                return "unavailable"
            if aws and info.st_size > AWS_INPUT_LIMIT:
                return "oversized"
            total += info.st_size
            if total > MAX_BYTES:
                return "unavailable"
            sizes[name] = info.st_size
        require_components({name for name, size in sizes.items() if size})
        if reward_sha256 is not None:
            verify_reward_manifest(directory, reward_sha256)
        # Sharded Transformers models require their weight map. Bound the total
        # index reads even if a broken snapshot contains many different indexes.
        index_limit = 4 * 1024**2
        for name in sizes:
            if (
                re.fullmatch(r"model-[0-9]{5}-of-[0-9]{5}\.safetensors", name)
                and "model.safetensors.index.json" not in sizes
            ):
                return "unavailable"
            if name.endswith(".safetensors.index.json"):
                raw = read_file(directory / name, index_limit)
                index_limit -= len(raw)
                data = strict_json(raw.decode("utf-8"))
                weights = data.get("weight_map") if isinstance(data, dict) else None
                if not isinstance(weights, dict) or not weights:
                    return "unavailable"
                if any(
                    not isinstance(shard, str)
                    or not shard.endswith(".safetensors")
                    or not sizes.get(shard)
                    for shard in weights.values()
                ):
                    return "unavailable"
    except (OSError, ValueError, RecursionError):
        # Never forward mount paths, index contents or filenames to the client.
        return "unavailable"
    return "present"


def require_model_files(directory, *, aws, role, reward_sha256=None):
    status = model_file_status(directory, aws=aws, reward_sha256=reward_sha256)
    if status == "oversized":
        raise ModelFilesUnavailable(
            f"The {role} model has a file over 5 GiB. Use smaller shards on SageMaker."
        )
    if status != "present":
        raise ModelFilesUnavailable(
            f"The {role} model files are missing or incomplete. "
            "Restore the approved snapshot on the operator or select another model."
        )


def verify_staged_model(root, digest):
    # A local snapshot failure is distinct from a lost response to a provider create.
    try:
        return inspect_model(root, digest)
    except (ValueError, OSError) as exc:
        raise ModelFilesUnavailable(
            "Model file mismatch. Restore the approved snapshot and review a new run."
        ) from exc


def write_once(path: Path, data: bytes, mode=0o600):
    path = plain_path(path)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode)
    except FileExistsError:
        existing = read_file(path, len(data))
        if existing != data:
            raise Conflict("Staged run input changed; refusing to overwrite it") from None
        return
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


class ManagedFiles:
    def __init__(self, settings, profile):
        self.settings, self.profile = settings, profile
        self.root = plain_path(profile.compute.shared_root)
        self.sources = SourceStore(settings.data_dir / settings.tenant / "sources")

    def folder(self, identifier):
        # Callers pass a verified ManagedStore run ID, not a path from a request.
        if len(identifier) != 32 or any(c not in "0123456789abcdef" for c in identifier):
            raise ValueError("Use the managed run identifier")
        return plain_path(self.root / "runs" / identifier)

    def model_folder(self, model):
        try:
            return plain_path(self.root / "models" / model["sha256"])
        except (OSError, ValueError) as exc:
            raise ModelFilesUnavailable(
                "Restore the approved model directory without links."
            ) from exc

    def starting_folder(self, run):
        start = run["request"].get("weights_from")
        if start is None:
            return self.model_folder(run["model"])
        if start["model_sha256"] != run["model"]["sha256"] or start["run_id"] == run["id"]:
            raise Conflict("Starting weights do not match this run")
        return plain_path(self.folder(start["run_id"]) / "output" / "merged")

    def reward_input(self, run):
        if binding := run.get("reward_binding"):
            return self.folder(binding["run_id"]) / "output" / "merged", binding
        registered = next(
            m for m in self.profile.models if m.name == run["request"]["reward_model"]
        )
        return self.model_folder(registered.model_dump()), registered.model_dump()

    def check_training_files(self, request, model, reward, serving_from):
        # A merged checkpoint session runs from its archive, even after a base is retired.
        if serving_from and serving_from.get("evaluation_only") != "base":
            return
        run = {
            "id": request.id.hex,
            "request": request.model_dump(mode="json"),
            "model": model.model_dump(mode="json"),
            "reward_binding": reward,
        }
        aws = self.profile.compute.aws is not None
        require_model_files(
            self.starting_folder(run), aws=aws, role="starting" if request.weights_from else "base"
        )
        if request.reward_model and not serving_from:
            folder, binding = self.reward_input(run)
            require_model_files(
                folder, aws=aws, role="reward", reward_sha256=binding["reward_sha256"]
            )

    def stage(self, run):
        # The namespace or PVC can be replaced after preflight, before job creation.
        verify_data_target(self.settings, self.profile)
        source = run["source"]
        manifest = self.sources.load(source["kind"], source["id"])
        if manifest["files"].get(source["file"]) != source["sha256"]:
            raise Conflict("The approved training file changed")
        base = self.starting_folder(run)
        aws = self.profile.compute.backend == "aws-sagemaker"
        # SageMakerStorage.inputs hashes the full snapshot against the pinned
        # digest before the first AWS operation. Avoid reading it twice over EFS.
        if not aws:
            verify_staged_model(base, run["model"]["sha256"])
        folder = self.folder(run["id"])
        for name in ("inputs", "control", "output", "claims"):
            plain_path(folder / name).mkdir(parents=True, exist_ok=True, mode=0o700)
        data = read_file(
            self.sources._folder(source["kind"], source["id"]) / source["file"], 64 * 1024 * 1024
        )
        if sha(data) != source["sha256"]:
            raise Conflict("Training input changed during staging")
        write_once(folder / "inputs" / "train.jsonl", data, 0o400)
        request = run["request"]
        local = self.profile.compute.backend == "local-qualification"
        contract = {
            **request["recipe"],
            "tenant": run["tenant"],
            "base_model_path": str(base)
            if local
            else ("/opt/ml/input/data/model" if aws else "/model"),
            "base_model_sha256": run["model"]["sha256"],
            "dataset_path": str(folder / "inputs/train.jsonl")
            if local
            else ("/opt/ml/input/data/data/train.jsonl" if aws else "/inputs/train.jsonl"),
            "dataset_sha256": source["sha256"],
        }
        if (
            aws
            and request["recipe"]["method"] in {"sft", "dpo"}
            and self.profile.compute.aws.enable_thinking is not None
        ):
            # Train with the same assistant prefix that the serving worker uses.
            # This choice is part of the hashed training and artifact contracts.
            contract["enable_thinking"] = self.profile.compute.aws.enable_thinking
        if aws and request["recipe"]["method"] in {"sft_env", "grpo_env"}:
            contract.update(workflow_protocol="harbor-json-v1", enable_thinking=False)
        if request["recipe"]["method"] == "reward":
            contract.update(
                feedback_origin=request["feedback_origin"], feedback_ref=request["feedback_ref"]
            )
        if request["recipe"]["method"] == "grpo":
            folder_path, reward = self.reward_input(run)
            verify_staged_model(folder_path, reward["sha256"])
            try:
                receipt = verify_reward(folder_path, reward["reward_sha256"])
            except (OSError, ValueError, RecursionError) as exc:
                raise ModelFilesUnavailable(
                    "Reward record mismatch. Restore the approved snapshot."
                ) from exc
            if "reward_binding" in run and any(
                receipt[k] != reward[k]
                for k in ("dataset_sha256", "feedback_origin", "feedback_ref")
            ):
                raise Conflict("The reward model evidence changed")
            if receipt["feedback_origin"] == "human" and source["evidence_kind"] == "synthetic":
                raise Conflict("Synthetic qualification requires a synthetic reward model")
            contract.update(
                reward_model_path=str(folder_path)
                if local
                else "/opt/ml/input/data/reward"
                if aws
                else "/reward",
                reward_model_sha256=reward["reward_sha256"],
            )
        sampling = {}
        if request["recipe"].get("sample_every_steps"):
            from .development_samples import stage

            sampling["development_sha256"] = stage(self, run)
            contract.update(sampling)
        binding = binding_for(run["id"], contract)
        config = {
            **contract,
            "output_path": str(folder / "output")
            if local
            else ("/opt/ml/model/run" if aws else "/output"),
            "artifact_binding": binding.model_dump(mode="json"),
        }
        write_once(folder / "control/training.json", encode(config))
        write_once(folder / "control/binding.json", encode(binding.model_dump(mode="json")))
        return {
            "binding": binding.model_dump(mode="json"),
            "config_sha256": sha(encode(config)),
            **sampling,
        }

    def stage_checkpoint(self, run, parent):
        """Verify in place. Only the new session's controls and claims are writable."""
        verify_data_target(self.settings, self.profile)
        artifact = parent["result"]["artifact"]
        binding = parent["result"]["training_input"]["binding"]
        if (
            not self.profile.customer_cluster
            or binding["run_id"] != parent["id"]
            or binding["tenant"] != run["tenant"]
            or binding["dataset_sha256"] != run["source"]["sha256"]
            or binding["base_model_sha256"] != run["model"]["sha256"]
        ):
            raise Conflict("The saved checkpoint does not match the original training run")
        manifest = self.artifact(parent, artifact["sha256"])
        if manifest["model"]["sha256"] != artifact["model_sha256"]:
            raise Conflict("The verified model differs from its checkpoint")
        folder = self.folder(run["id"])
        plain_path(folder / "claims").mkdir(parents=True, exist_ok=True, mode=0o700)
        return binding

    def artifact(self, run, digest, *, adapter_only=False):
        check = verify_adapter if adapter_only else verify
        return check(
            self.folder(run["id"]) / "output",
            TrainingBinding.model_validate(run["result"]["training_input"]["binding"]),
            digest,
        )

    def held_out(self, run):
        source = run["source"]
        manifest = self.sources.load(source["kind"], source["id"])
        name = (
            "test.tasks.jsonl"
            if run["request"]["recipe"]["method"] in {"sft_env", "grpo_env"}
            else "test.eval.jsonl"
        )
        if name not in manifest["files"]:
            raise Conflict("The selected data has no independent evaluation file")
        path = self.sources._folder(source["kind"], source["id"]) / name
        # This path is never put in a training configuration or pod volume mount.
        return path, manifest["files"][name]
