"""Private AWS channels and bounded artifact import for one admitted run."""

import base64
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

from botocore.exceptions import BotoCoreError, ClientError

from .managed_files import AWS_INPUT_LIMIT, read_file, verify_staged_model
from .managed_sagemaker_contracts import check_run
from .model_snapshot import plain_path, regular_digest
from .source_data import encode, sha
from .store import Conflict

try:
    from isal import igzip as archive_gzip
except ImportError:  # Local installs without the AWS extra.
    import gzip as archive_gzip


def training_output_key(aws, tenant, identifier):
    job = f"{aws.prefix}-{identifier}-t"
    return f"{aws.prefix}/{tenant}/runs/{identifier}/outputs/{job}/output/model.tar.gz"


def _etag(response):
    # SageMaker expects an unquoted object identifier. The ETag is a version
    # condition, never the content digest (these are often multipart objects).
    tag = response.get("ETag", "")
    if not isinstance(tag, str) or not re.fullmatch(r'"[0-9a-f]{32}(?:-[0-9]+)?"', tag):
        raise Conflict("Missing or invalid training output ETag")
    if response.get("ServerSideEncryption") not in {"AES256", "aws:kms"}:
        raise Conflict("Missing training output encryption")
    return tag[1:-1]


class _TrainingDownload:
    """Hash the compressed object once while unpacking it into the quarantine directory."""

    def __init__(self, body, size):
        self.body = body
        self.remaining = size
        self.digest = hashlib.sha256()

    def readinto(self, buffer):
        # ISA-L reads directly into a buffer. Keep the same byte limits and hash.
        block = self.read(len(buffer))
        buffer[: len(block)] = block
        return len(block)

    def read(self, size=-1):
        # A one-byte probe at EOF also lets botocore validate its response checksum.
        limit = min(self.remaining + 1, 1024 * 1024)
        block = self.body.read(limit if size < 0 else min(size, limit))
        self.remaining -= len(block)
        if self.remaining < 0:
            raise Conflict("AWS artifact exceeds its declared size")
        if not block and self.remaining and size:
            raise Conflict("AWS artifact download was truncated")
        self.digest.update(block)
        return block


def extract_artifact(archive, destination, maximum):
    # Stream from S3 directly. No additional multi-GB archive on the shared volume.
    with archive_gzip.open(archive, "rb") as data:
        with tarfile.open(fileobj=data, mode="r|", bufsize=1024 * 1024) as stream:
            _extract_files(stream, destination, maximum)
            # Drain via tar's buffer so read-ahead never hides trailing data.
            # Reach the gzip checksum while limiting decompressed padding.
            tail = stream.fileobj.read(1024 * 1024 + 1)
            if len(tail) > 1024 * 1024 or tail.strip(b"\x00"):
                raise Conflict("Unexpected data after the AWS training archive")


def _extract_files(stream, destination, maximum):
    """Extract regular run/ files only, with no links, duplicates or unbounded expansion."""
    seen, total = set(), 0
    for entry in stream:
        path = PurePosixPath(entry.name)
        if (
            not entry.name
            or path.is_absolute()
            or "\\" in entry.name
            or any(part in {"", ".", ".."} for part in entry.name.rstrip("/").split("/"))
            or path.parts[0] != "run"
            or entry.name in seen
            or not (entry.isdir() or entry.isfile())
            or len(seen) >= 8192
        ):
            raise Conflict("AWS artifact contains an unsafe archive entry")
        seen.add(entry.name)
        target = plain_path(destination.joinpath(*path.parts))
        if entry.isdir():
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
            continue
        total += entry.size
        if entry.size < 0 or total > maximum:
            raise Conflict("AWS artifact exceeds its expanded byte limit")
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        source = stream.extractfile(entry)
        if source is None:
            raise Conflict("AWS artifact entry is unreadable")
        with source, target.open("xb") as out:
            remaining = entry.size
            while remaining:
                block = source.read(min(1024 * 1024, remaining))
                if not block:
                    raise Conflict("AWS artifact was truncated")
                out.write(block)
                remaining -= len(block)
            out.flush()
            os.fsync(out.fileno())
    if not (destination / "run/training-artifact.json").is_file():
        raise Conflict("AWS artifact has no training receipt")


class SageMakerStorage:
    def __init__(self, backend):
        self.backend = backend
        self.runs, self.aws = backend.runs, backend.aws

    def uri(self, key):
        return f"s3://{self.aws.bucket}/{key}"

    def prefix(self, run):
        check_run(self.backend, run)
        return f"{self.aws.prefix}/{run['tenant']}/runs/{run['id']}"

    def model_prefix(self, run):
        check_run(self.backend, run)
        if run["request"].get("weights_from"):
            # Keep private weights with this run's inputs, outside the catalog cache.
            return f"{self.prefix(run)}/data/weights/{run['model']['sha256']}/"
        return f"{self.aws.prefix}/{run['tenant']}/models/{run['model']['sha256']}/"

    def channels(self, run):
        prefix = self.prefix(run)
        channels = {"control": f"{prefix}/control/", "data": f"{prefix}/data/"}
        if run["request"].get("weights_from"):
            channels["data"] += "examples/"
        channels["model"] = self.model_prefix(run)
        if run["request"].get("reward_model"):
            _, reward = self.runs.files.reward_input(run)
            channels["reward"] = f"{self.aws.prefix}/{run['tenant']}/models/{reward['sha256']}/"
        return channels

    def base_inputs(self, run):
        """Recheck the original model snapshot before constructing a model-only channel."""
        digest = run["model"]["sha256"]
        if (
            run["serving_from"].get("evaluation_only") != "base"
            or run["request"]["serving_requests"]
            or run["result"]["artifact"]["sha256"] != digest
        ):
            raise Conflict("Only the reviewed base may run on this evaluation lease")
        root = self.runs.files.starting_folder(run)
        snapshot = verify_staged_model(root, digest)
        prefix = self.model_prefix(run)
        files = []
        for name, item in snapshot["files"].items():
            if item["bytes"] > AWS_INPUT_LIMIT:
                raise Conflict("AWS input shards must not exceed 5 GiB")
            files.append({"path": str(root / name), "key": prefix + name, **item})
        return {"kind": "Inputs", "run_id": run["id"], "role": "candidate", "files": files}

    def inputs(self, run):
        folder = self.runs.files.folder(run["id"])
        channels = self.channels(run)
        entries = []

        def record(path, key, digest, size):
            # Use one conditional PutObject; larger model shards need a separately
            # qualified multipart path, not an implicit unbounded upload.
            if size > AWS_INPUT_LIMIT:
                raise Conflict("AWS input shards must not exceed 5 GiB")
            entries.append({"path": str(path), "key": key, "sha256": digest, "bytes": size})

        def add(path, key, digest):
            observed, size = regular_digest(plain_path(path))
            if observed != digest:
                raise Conflict("Input changed before AWS staging")
            record(path, key, digest, size)

        add(
            folder / "control/training.json",
            channels["control"] + "training.json",
            run["result"]["training_input"]["config_sha256"],
        )
        add(
            folder / "inputs/train.jsonl", channels["data"] + "train.jsonl", run["source"]["sha256"]
        )
        if run["request"]["recipe"].get("sample_every_steps"):
            from .development_samples import INPUT

            add(
                folder / "inputs" / INPUT,
                channels["data"] + INPUT,
                run["result"]["training_input"]["development_sha256"],
            )
        models = [(self.runs.files.starting_folder(run), run["model"], "model")]
        if "reward" in channels:
            models.append((*self.runs.files.reward_input(run), "reward"))
        for root, model, channel in models:
            # inspect_model already streams every shard and checks the pinned snapshot.
            # A cache miss still revalidates the local file immediately before upload.
            snapshot = verify_staged_model(root, model["sha256"])
            for name, item in snapshot["files"].items():
                record(root / name, channels[channel] + name, item["sha256"], item["bytes"])
        return {"kind": "Inputs", "run_id": run["id"], "role": "training", "files": entries}

    def _check_key(self, key):
        root = f"{self.aws.prefix}/{self.runs.profile.tenant}/"
        if not key.startswith(root) or any(part in ("", ".", "..") for part in key.split("/")):
            raise Conflict("AWS upload is outside this workspace")

    def upload(self, path, key, digest, size):
        self._check_key(key)
        client = self.backend.client("s3")
        target = {"Bucket": self.aws.bucket, "Key": key, "ExpectedBucketOwner": self.aws.account_id}
        checksum = base64.b64encode(bytes.fromhex(digest)).decode()

        def existing():
            try:
                result = client.head_object(**target, ChecksumMode="ENABLED")
            except ClientError as error:
                if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                    return False
                raise
            if (
                result.get("ContentLength") != size
                or result.get("Metadata", {}).get("sha256") != digest
                or result.get("ServerSideEncryption") not in {"AES256", "aws:kms"}
            ):
                raise Conflict("Existing AWS object does not match its immutable input contract")
            if result.get("ChecksumSHA256") is None or result.get("ChecksumType") == "COMPOSITE":
                # Older imports may only have CRC32 or a multipart checksum.
                # Verify that specific object, never rely on uploader-provided metadata.
                self._verify_legacy_object(client, target, result.get("ETag"), digest, size)
            elif result["ChecksumSHA256"] != checksum:
                raise Conflict("Existing AWS object failed SHA-256 verification")
            return True

        if existing():
            return
        if regular_digest(path) != (digest, size):
            raise Conflict("AWS upload input changed")
        with path.open("rb") as data:
            try:
                client.put_object(
                    **target,
                    Body=data,
                    ContentLength=size,
                    IfNoneMatch="*",
                    ServerSideEncryption="AES256",
                    ChecksumSHA256=checksum,
                    Metadata={"sha256": digest},
                )
            except ClientError as error:
                if error.response["Error"]["Code"] not in {"PreconditionFailed", "412"}:
                    raise
        if not existing():
            raise Conflict("AWS upload was not confirmed")

    @staticmethod
    def _verify_legacy_object(client, target, etag, digest, size):
        if not etag:
            raise Conflict("Existing AWS object has no verifiable identity")
        obj = client.get_object(**target, IfMatch=etag)
        body = obj["Body"]
        try:
            if obj.get("ContentLength") != size:
                raise Conflict("Existing AWS object changed during verification")
            remaining = size
            observed = hashlib.sha256()
            while remaining:
                block = body.read(min(1024 * 1024, remaining))
                if not block or len(block) > remaining:
                    raise Conflict("Existing AWS object length changed during verification")
                observed.update(block)
                remaining -= len(block)
            if body.read(1) or observed.hexdigest() != digest:
                raise Conflict("Existing AWS object failed SHA-256 verification")
        finally:
            body.close()

    def ensure_inputs(self, contract):
        # Reject the whole manifest before staging even its first object.
        for item in contract["files"]:
            self._check_key(item["key"])
        for item in contract["files"]:
            self.upload(plain_path(Path(item["path"])), item["key"], item["sha256"], item["bytes"])
        return {
            "kind": "Inputs",
            "run_id": contract["run_id"],
            "role": contract["role"],
            "uid": sha(encode(contract)),
        }

    def collect(self, run, job):
        folder = self.runs.files.folder(run["id"])
        destination = folder / "output"
        key = f"{self.prefix(run)}/outputs/{job['TrainingJobName']}/output/model.tar.gz"
        if job.get("ModelArtifacts", {}).get("S3ModelArtifacts") != self.uri(key):
            raise Conflict("AWS returned an artifact outside this run's output prefix")
        direct = self.aws.use_training_archive
        existing = (destination / "training-artifact.json").exists()
        if existing:
            digest = json.loads(read_file(destination / "training-artifact.json"))["sha256"]
            self.runs.files.artifact(run, digest)
            if not direct:
                return
        if direct and key != training_output_key(self.aws, run["tenant"], run["id"]):
            raise Conflict("Unexpected training job identity")
        obj = self.backend.client("s3").get_object(
            Bucket=self.aws.bucket, Key=key, ExpectedBucketOwner=self.aws.account_id
        )
        maximum = self.aws.max_artifact_bytes
        try:
            length = obj["ContentLength"]
            etag = _etag(obj) if direct else None
            if not 0 < length <= maximum or shutil.disk_usage(folder).free < maximum:
                raise Conflict("Artifact exceeds the local import or free-space allowance")
            with tempfile.TemporaryDirectory(prefix=".aws-import-", dir=folder) as temporary:
                extracted = Path(temporary) / "extracted"
                extracted.mkdir(mode=0o700)
                download = _TrainingDownload(obj["Body"], length)
                extract_artifact(download, extracted, maximum)
                if download.read(1):
                    raise Conflict("AWS artifact contains unread trailing bytes")
                from .training_artifact import TrainingBinding, verify

                received = json.loads(read_file(extracted / "run/training-artifact.json"))["sha256"]
                if existing and received != digest:
                    raise Conflict("Training output changed during recovery")
                verify(
                    extracted / "run",
                    TrainingBinding.model_validate(run["result"]["training_input"]["binding"]),
                    received,
                )
                # The target starts empty and the verified tree becomes visible atomically.
                if not existing:
                    if destination.exists():
                        destination.rmdir()
                    os.replace(extracted / "run", destination)
                if direct:
                    return {
                        "bytes": length,
                        "sha256": download.digest.hexdigest(),
                        "output_etag": etag,
                        "artifact_sha256": received,
                    }
        finally:
            obj["Body"].close()

    def check_saved_archive(self, run):
        """Match the completed upload's server checksum, never just user metadata."""
        link = run["serving_from"]
        digest, size = link["archive_sha256"], link["archive_bytes"]
        owner = {"tenant": run["tenant"], "id": link["run_id"]}
        if "output_etag" in link:
            return self.checked_output(run, link["run_id"], digest, size, link["output_etag"])
        key = f"{self.prefix(owner)}/serving/{digest}/model.tar.gz"
        try:
            head = self.backend.client("s3").head_object(
                Bucket=self.aws.bucket,
                Key=key,
                ChecksumMode="ENABLED",
                ExpectedBucketOwner=self.aws.account_id,
            )
        except (ClientError, BotoCoreError, OSError):
            raise Conflict("Could not verify the saved serving archive") from None
        if (
            head.get("ChecksumSHA256") != base64.b64encode(bytes.fromhex(digest)).decode()
            or head.get("ContentLength") != size
            or head.get("Metadata", {}).get("sha256") != digest
            or head.get("ServerSideEncryption") not in {"AES256", "aws:kms"}
        ):
            raise Conflict("The saved serving archive failed verification")
        return {
            "kind": "Archive",
            "run_id": run["id"],
            "role": "candidate",
            "key": key,
            "sha256": digest,
            "bytes": size,
            "source_run_id": link["run_id"],
        }

    def checked_output(self, run, source, digest, size, etag):
        if not self.aws.use_training_archive or not 0 < size <= self.aws.max_artifact_bytes:
            raise Conflict("Direct serving is outside the profile limits")
        check_run(self.backend, run)
        check_run(self.backend, {"tenant": run["tenant"], "id": source})
        key = training_output_key(self.aws, run["tenant"], source)
        try:
            head = self.backend.client("s3").head_object(
                Bucket=self.aws.bucket,
                Key=key,
                ExpectedBucketOwner=self.aws.account_id,
                IfMatch=f'"{etag}"',
            )
        except (ClientError, BotoCoreError, OSError):
            raise Conflict("Could not verify the training output") from None
        if _etag(head) != etag or head.get("ContentLength") != size:
            raise Conflict("The training output changed after verification")
        return {
            "kind": "Archive",
            "role": "candidate",
            "run_id": run["id"],
            "key": key,
            "bytes": size,
            "sha256": digest,
            "output_etag": etag,
            **({"source_run_id": source} if source != run["id"] else {}),
        }

    def serving_archive(self, run):
        if "serving_from" in run:
            return self.check_saved_archive(run)
        if self.aws.use_training_archive:
            receipt = run["result"].get("training_archive", {})
            if receipt.get("artifact_sha256") != run["result"]["artifact"]["sha256"]:
                raise Conflict("Model does not match the verified training output")
            return self.checked_output(
                run, run["id"], receipt["sha256"], receipt["bytes"], receipt["output_etag"]
            )
        folder = self.runs.files.folder(run["id"])
        artifact = self.runs.files.artifact(run, run["result"]["artifact"]["sha256"])
        archive = folder / "serving.tar.gz"
        if not archive.exists():
            pending = folder / "serving.pending.tar.gz"
            pending.unlink(missing_ok=True)
            try:
                # The operator uses accelerated gzip. Keep standard tar.gz framing
                # so SageMaker and local installs can read the same archive.
                with (
                    archive_gzip.open(pending, "wb", compresslevel=1) as stream,
                    tarfile.open(fileobj=stream, mode="w", copybufsize=1024 * 1024) as bundle,
                ):
                    for path in sorted((folder / "output").rglob("*")):
                        plain_path(path)
                        if not path.is_file():
                            continue
                        name = path.relative_to(folder / "output").as_posix()
                        info = bundle.gettarinfo(str(path), arcname="run/" + name)
                        if not info.isfile():
                            raise Conflict("Serving artifacts must contain regular files")
                        info.uid = info.gid = 10000
                        info.uname = info.gname = ""
                        info.mode = 0o444
                        with path.open("rb") as data:
                            bundle.addfile(info, data)
                # Recheck the artifact after packaging to reject changes during the copy.
                self.runs.files.artifact(run, artifact["sha256"])
                os.replace(pending, archive)
            finally:
                pending.unlink(missing_ok=True)
        digest, size = regular_digest(archive)
        if size > min(self.aws.max_artifact_bytes, 5 * 1024**3):
            raise Conflict("Serving archive exceeds its qualified single-upload allowance")
        key = f"{self.prefix(run)}/serving/{digest}/model.tar.gz"
        return {
            "kind": "Archive",
            "run_id": run["id"],
            "role": "candidate",
            "path": str(archive),
            "key": key,
            "sha256": digest,
            "bytes": size,
        }
