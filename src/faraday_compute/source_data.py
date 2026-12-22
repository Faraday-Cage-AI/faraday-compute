"""Content-addressed local data artifacts, with explicit lineage and group holdouts."""

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from .connectors import MAX_SNAPSHOT_BYTES, field_value, read_source, strict_json
from .source_models import DatasetSpec, SourceSpec

MAX_PACKAGE_BYTES = 128 * 1024 * 1024
PACKAGE_FILES = {
    "records.jsonl",
    "train.sft.jsonl",
    "train.dpo.jsonl",
    "train.rl.jsonl",
    "dev.eval.jsonl",
    "test.eval.jsonl",
    "lineage.jsonl",
    "train.grpo.jsonl",
    "train.tasks.jsonl",
    "dev.tasks.jsonl",
    "test.tasks.jsonl",
    "environment.py",
}


def encode(value) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def jsonl(rows: list[dict]) -> bytes:
    return b"".join(encode(row) + b"\n" for row in rows)


def normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


class SourceStore:
    """Single-operator store. OS access controls remain the local trust boundary."""

    def __init__(self, directory: Path):
        self.directory = directory.expanduser().resolve()

    def _folder(self, kind: str, identifier: str) -> Path:
        if kind not in ("snapshots", "datasets", "environments") or not re.fullmatch(
            r"[a-f0-9]{64}", identifier
        ):
            raise ValueError("Use a valid artifact kind and SHA-256 identifier")
        return self.directory / kind / identifier

    def metadata(self, kind: str, identifier: str) -> dict:
        """Verify manifest identity only. Payload bytes still require load() before use."""
        folder = self._folder(kind, identifier)
        if folder.is_symlink():
            raise ValueError("Artifact directories cannot be symbolic links")
        path = folder / "manifest.json"
        if path.is_symlink():
            raise ValueError("Invalid artifact manifest")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                raise ValueError("Invalid artifact manifest")
            content = stream.read(1024 * 1024 + 1)
        if len(content) > 1024 * 1024:
            raise ValueError("Invalid artifact manifest")
        manifest = strict_json(content.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("Invalid artifact manifest")
        payload = {key: value for key, value in manifest.items() if key != "id"}
        if (
            manifest.get("id") != identifier
            or sha(encode(payload)) != identifier
            or manifest.get("schema_version") != 1
            or manifest.get("kind") != kind
        ):
            raise ValueError("Artifact manifest integrity check failed")
        files = manifest.get("files")
        if not isinstance(files, dict) or not files or not set(files) <= PACKAGE_FILES:
            raise ValueError("Invalid artifact file inventory")
        return manifest

    def load(self, kind: str, identifier: str) -> dict:
        manifest = self.metadata(kind, identifier)
        folder = self._folder(kind, identifier)
        total = 0
        for name, expected in manifest["files"].items():
            file = folder / name
            if file.is_symlink():
                raise ValueError("Artifact files cannot be symbolic links")
            total += file.stat().st_size
            if total > MAX_PACKAGE_BYTES or sha(file.read_bytes()) != expected:
                raise ValueError("Artifact file integrity check failed")
        return manifest

    @staticmethod
    def manifest(kind: str, metadata: dict, files: dict[str, bytes]) -> dict:
        if sum(map(len, files.values())) > MAX_PACKAGE_BYTES:
            raise ValueError("Artifact exceeds 128 MiB; use a smaller input")
        payload = {
            "schema_version": 1,
            "kind": kind,
            **metadata,
            "files": {name: sha(data) for name, data in sorted(files.items())},
        }
        identifier = sha(encode(payload))
        return {"id": identifier, **payload}

    def _write(self, kind: str, metadata: dict, files: dict[str, bytes]) -> dict:
        manifest = self.manifest(kind, metadata, files)
        identifier = manifest["id"]
        folder = self._folder(kind, identifier)
        if folder.exists():
            return self.load(kind, identifier)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".pending-", dir=folder.parent))
        try:
            for name, data in {**files, "manifest.json": encode(manifest) + b"\n"}.items():
                with (temporary / name).open("xb") as handle:
                    (temporary / name).chmod(0o600)
                    handle.write(data)
            try:
                temporary.rename(folder)
            except OSError:
                # A concurrent identical import may have won. Never replace its contents.
                if not folder.exists():
                    raise
            return self.load(kind, identifier)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)

    def snapshot(self, spec: SourceSpec) -> dict:
        records, revision = read_source(spec)
        for record in records:
            record["sha256"] = sha(encode(record["content"]))
        return self._write(
            "snapshots",
            {
                "source": spec.model_dump(mode="json", exclude={"path"}),
                "revision": revision,
                "record_count": len(records),
            },
            {"records.jsonl": jsonl(records)},
        )

    def build(
        self, spec: DatasetSpec, *, reviewed_upload: bool = False, auto_split: bool = False
    ) -> dict:
        cases, sources, groups, prompts = [], [], {}, {}
        total, boundary, principals, evidence_kind = 0, None, None, None
        for identifier in spec.snapshot_ids:
            manifest = self.load("snapshots", identifier)
            source = manifest["source"]
            policy = source["policy"]
            if source["kind"] not in ("erp_jsonl", "erp_csv"):
                raise ValueError("Supervised datasets require explicitly labeled ERP records")
            if not {"training", "evaluation"} <= set(policy["allowed_uses"]):
                raise ValueError("Every source must explicitly permit training and evaluation")
            current_boundary = (policy["tenant"], policy["project"])
            if boundary is not None and current_boundary != boundary:
                raise ValueError("Cannot mix customer or project boundaries")
            if evidence_kind is not None and source["evidence_kind"] != evidence_kind:
                raise ValueError("Cannot mix customer and synthetic evidence")
            boundary, evidence_kind = current_boundary, source["evidence_kind"]
            allowed = set(policy["principals"])
            principals = allowed if principals is None else principals & allowed
            if not principals:
                raise ValueError("Sources have no common authorized principal")
            sources.append({"id": identifier, "name": source["name"], "policy": policy})
            data = (self._folder("snapshots", identifier) / "records.jsonl").read_bytes()
            total += len(data)
            if total > MAX_SNAPSHOT_BYTES:
                raise ValueError("Combined dataset sources exceed 32 MiB")
            for line in data.decode("utf-8").splitlines():
                record = strict_json(line)
                content = record["content"]
                if sha(encode(content)) != record["sha256"]:
                    raise ValueError("Source record integrity check failed")
                case = self._case(spec, identifier, record)
                prompt_key = normalize(case["input"])
                if prompt_key in prompts:
                    if prompts[prompt_key] != case["expected"]:
                        raise ValueError("Conflicting labels for an identical normalized prompt")
                    raise ValueError(
                        "Duplicate normalized prompt; resolve overlap before splitting"
                    )
                prompts[prompt_key] = case["expected"]
                groups[case["group"]] = self._split(case["group"], spec)
                cases.append(case)
                if len(cases) > 10000:
                    raise ValueError("Dataset exceeds 10000 examples")

        if auto_split and len(set(groups.values())) < 3:
            spec = self.choose_split(spec, set(groups))
            groups = {group: self._split(group, spec) for group in groups}

        files, lineage, counts, group_counts = {}, [], {}, {}
        for split in ("train", "dev", "test"):
            selected = [case for case in cases if groups[case["group"]] == split]
            if not selected:
                raise ValueError(
                    f"Empty {split} split. Add independent groups or choose another split seed."
                )
            counts[split] = len(selected)
            group_counts[split] = len({case["group"] for case in selected})
            if split == "train":
                files["train.rl.jsonl"] = jsonl([{"prompt": case["input"]} for case in selected])
                files["train.sft.jsonl"] = jsonl(
                    [{"prompt": case["input"], "completion": case["expected"]} for case in selected]
                )
                if spec.rejected_field:
                    files["train.dpo.jsonl"] = jsonl(
                        [
                            {
                                "prompt": case["input"],
                                "chosen": case["expected"],
                                "rejected": case["rejected"],
                            }
                            for case in selected
                        ]
                    )
            else:
                files[f"{split}.eval.jsonl"] = jsonl(
                    [{key: case[key] for key in ("id", "input", "expected")} for case in selected]
                )
            lineage.extend(
                {
                    **{
                        key: case[key]
                        for key in ("id", "snapshot_id", "external_id", "source_sha256", "group")
                    },
                    "split": split,
                }
                for case in selected
            )
        files["lineage.jsonl"] = jsonl(lineage)
        return self._write(
            "datasets",
            {
                "spec": spec.model_dump(mode="json"),
                "sources": sources,
                **({"reviewed_upload": True} if reviewed_upload else {}),
                "policy": {
                    "tenant": boundary[0],
                    "project": boundary[1],
                    "principals": sorted(principals),
                },
                "evidence_kind": evidence_kind,
                "counts": counts,
                "group_counts": group_counts,
                "split_method": "sha256(seed + NUL + group), fixed thresholds",
                "checks": {"group_overlap": 0, "normalized_prompt_overlap": 0},
            },
            files,
        )

    @classmethod
    def choose_split(cls, spec: DatasetSpec, groups: set[str]) -> DatasetSpec:
        """Keep the first covering seed. Only independent group IDs affect this choice."""
        if len(groups) < 3:
            raise ValueError("Use at least three independent groups")
        for i in range(64):
            candidate = (
                spec if not i else spec.model_copy(update={"split_seed": f"faraday-upload-v1-{i}"})
            )
            seen = set()
            for group in groups:
                seen.add(cls._split(group, candidate))
                if len(seen) == 3:
                    return candidate
        raise ValueError(
            "Add more independent groups or adjust the training and development fractions"
        )

    @staticmethod
    def _split(group: str, spec: DatasetSpec) -> str:
        fraction = int(sha((spec.split_seed + "\0" + group).encode()), 16) / (1 << 256)
        if fraction < spec.train_fraction:
            return "train"
        return "dev" if fraction < spec.train_fraction + spec.dev_fraction else "test"

    @staticmethod
    def _case(spec: DatasetSpec, identifier: str, record: dict) -> dict:
        content = record["content"]

        def text(field: str, structured: bool = False) -> str:
            value = field_value(content, field)
            if structured and not isinstance(value, str):
                value = encode(value).decode()
            if not isinstance(value, str) or not value.strip() or len(value) > 32000:
                raise ValueError("Mapped input/target/rejected fields need bounded nonempty text")
            return value

        group = field_value(content, spec.group_field)
        if isinstance(group, bool) or not isinstance(group, (str, int)):
            raise ValueError("Group requires a nonempty string or integer entity ID")
        group = str(group).strip()
        if not group or len(group) > 1000:
            raise ValueError("Group requires a bounded nonempty entity ID")
        expected = text(spec.target_field, structured=spec.metric == "json_match")
        if spec.metric == "json_match":
            try:
                expected = encode(strict_json(expected)).decode()
            except ValueError as exc:
                raise ValueError("json_match targets must be valid JSON") from exc
        case = {
            "id": "case-" + sha(encode([identifier, record["external_id"]]))[:40],
            "input": text(spec.input_field),
            "expected": expected,
            "group": group,
            "snapshot_id": identifier,
            "external_id": record["external_id"],
            "source_sha256": record["sha256"],
        }
        if spec.rejected_field:
            case["rejected"] = text(spec.rejected_field, structured=spec.metric == "json_match")
            if spec.metric == "json_match":
                try:
                    case["rejected"] = encode(strict_json(case["rejected"])).decode()
                except ValueError:
                    # An invalid-JSON model answer can be a legitimate rejected preference.
                    pass
            if normalize(case["rejected"]) == normalize(expected):
                raise ValueError("DPO choices must differ")
        return case

    def summary(self, manifest: dict) -> dict:
        """Print identifiers/counts, not customer examples, principals or rights notes."""
        return {
            "id": manifest["id"],
            "kind": manifest["kind"],
            "path": str(self._folder(manifest["kind"], manifest["id"])),
            "counts": manifest.get("counts", {"records": manifest.get("record_count")}),
            "evidence_kind": manifest.get(
                "evidence_kind", manifest.get("source", {}).get("evidence_kind")
            ),
            "files": manifest["files"],
            "revision": manifest.get("revision"),
            "checks": manifest.get("checks"),
        }
