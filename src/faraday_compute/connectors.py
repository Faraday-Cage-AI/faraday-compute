"""Read-only local adapters. No ERP operations, checkout changes or customer writes."""

import csv
import io
import json
import os
import subprocess
from pathlib import Path

from .source_models import SourceSpec

TEXT_EXTENSIONS = {
    ".md",
    ".txt",
    ".rst",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".sql",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".java",
    ".go",
    ".rs",
    ".cs",
}
BLOCKED_PARTS = {"node_modules", "vendor", "dist", "build", "__pycache__"}
SECRET_NAMES = {
    "credentials",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "id_rsa",
    "id_ed25519",
    "kubeconfig",
}
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


def strict_json(text: str):
    def reject_constant(_):
        raise ValueError("Nonfinite JSON numbers are not supported")

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON object keys are not supported")
            result[key] = value
        return result

    return json.loads(text, parse_constant=reject_constant, object_pairs_hook=unique_keys)


def field_value(row: dict, name: str):
    value = row
    for part in name.split("."):
        if not isinstance(value, dict) or part not in value:
            raise ValueError(f"Source record is missing mapped field: {name}")
        value = value[part]
    return value


def _safe_name(path: Path) -> bool:
    return (
        path.suffix.lower() in TEXT_EXTENSIONS
        and not any(part.startswith(".") or part.lower() in BLOCKED_PARTS for part in path.parts)
        and path.name.lower() not in SECRET_NAMES
        and not path.name.lower().startswith(("credentials.", "secrets.", "secret."))
    )


def _csv_rows(text: str):
    try:
        reader = csv.DictReader(io.StringIO(text), strict=True)
        headers = reader.fieldnames or []
        if (
            not headers
            or any(not name.strip() for name in headers)
            or len(set(headers)) != len(headers)
        ):
            raise ValueError("CSV requires unique, nonempty column names")
        yield from reader
    except csv.Error as exc:
        raise ValueError("Malformed or oversized CSV field; narrow fields or use JSONL") from exc


def _walk_error(error: OSError):
    raise ValueError("Could not read a source directory; no snapshot was created") from error


def read_source(spec: SourceSpec) -> tuple[list[dict], dict]:
    selected = Path(spec.path).expanduser()
    if selected.is_symlink():
        raise ValueError("Select a source directly, not a symbolic link")
    root = selected.resolve(strict=True)
    records, identities = [], set()
    total_bytes, skipped = 0, 0

    def append(identifier, content):
        nonlocal total_bytes
        if not isinstance(identifier, (str, int)) or isinstance(identifier, bool):
            raise ValueError("Every record requires a string or integer ID")
        identifier = str(identifier).strip()
        if not identifier or len(identifier) > 1000 or identifier in identities:
            raise ValueError("Source IDs must be nonempty, bounded and unique")
        size = len(json.dumps(content, allow_nan=False).encode())
        if size > spec.max_file_bytes:
            raise ValueError("Record exceeds max_file_bytes; narrow the selected fields")
        total_bytes += size
        if len(records) >= spec.max_records or total_bytes > MAX_SNAPSHOT_BYTES:
            raise ValueError(
                "Snapshot limit exceeded; narrow the export or select a smaller source"
            )
        identities.add(identifier)
        records.append({"external_id": identifier, "content": content})

    if spec.kind in ("erp_jsonl", "erp_csv"):
        if not root.is_file() or root.stat().st_size > MAX_SNAPSHOT_BYTES:
            raise ValueError("ERP export must be a file no larger than 32 MiB")
        with root.open("rb") as handle:
            data = handle.read(MAX_SNAPSHOT_BYTES + 1)
        if len(data) > MAX_SNAPSHOT_BYTES:
            raise ValueError("ERP export exceeds 32 MiB")
        text = data.decode("utf-8-sig")
        if spec.kind == "erp_jsonl":
            rows = (strict_json(line) for line in text.splitlines() if line.strip())
        else:
            rows = _csv_rows(text)
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("ERP exports must contain object records")
            if spec.kind == "erp_csv" and (None in row or None in row.values()):
                raise ValueError("CSV row width does not match its header")
            identifier = field_value(row, spec.id_field)
            if spec.include_fields:
                row = {key: field_value(row, key) for key in spec.include_fields}
            append(identifier, row)
        revision = {"kind": spec.kind}
    elif spec.kind == "git":
        if not root.is_dir():
            raise ValueError("Git source must be a local repository directory")

        def git(*args):
            # Do not let inherited Git environment variables redirect the selected repo.
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            env.update(
                GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_NO_LAZY_FETCH="1",
                GIT_OPTIONAL_LOCKS="0",
                GIT_TERMINAL_PROMPT="0",
                GIT_NO_REPLACE_OBJECTS="1",
                GIT_ALLOW_PROTOCOL="",
            )
            try:
                result = subprocess.run(
                    ["git", "-C", str(root), *args],
                    capture_output=True,
                    timeout=30,
                    check=False,
                    env=env,
                )
            except subprocess.TimeoutExpired as exc:
                raise ValueError("Reading the committed Git source timed out") from exc
            if result.returncode:
                raise ValueError("Could not read the committed Git source")
            return result.stdout

        if Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() != root:
            raise ValueError("Select the Git repository root")
        commit = git("rev-parse", "--verify", "HEAD").decode().strip()
        entries = git("ls-tree", "-r", "-z", commit).split(b"\0")
        for entry in filter(None, entries):
            metadata, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.decode().split()
            try:
                name = raw_path.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                skipped += 1
                continue
            path = Path(name)
            if mode not in ("100644", "100755") or kind != "blob" or not _safe_name(path):
                skipped += 1
                continue
            if int(git("cat-file", "-s", oid)) > spec.max_file_bytes:
                skipped += 1
                continue
            try:
                text = git("cat-file", "blob", oid).decode("utf-8")
            except UnicodeDecodeError:
                skipped += 1
                continue
            if "\0" in text:
                skipped += 1
                continue
            append(name, {"path": name, "text": text})
        revision = {"kind": "git", "commit": commit, "skipped_files": skipped}
    else:
        if not root.is_dir():
            raise ValueError("Document source must be a directory")
        visited = 0
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=_walk_error):
            eligible_dirs = [
                name
                for name in dirs
                if not name.startswith(".")
                and name.lower() not in BLOCKED_PARTS
                and not (Path(directory) / name).is_symlink()
            ]
            skipped += len(dirs) - len(eligible_dirs)
            dirs[:] = sorted(eligible_dirs)
            for name in sorted(files):
                visited += 1
                if visited > 100000:
                    raise ValueError("Source scan limit exceeded; select a smaller directory")
                path = Path(directory) / name
                relative = path.relative_to(root)
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or not path.resolve().is_relative_to(root)
                    or not _safe_name(relative)
                    or path.stat().st_size > spec.max_file_bytes
                ):
                    skipped += 1
                    continue
                try:
                    with path.open("rb") as handle:
                        data = handle.read(spec.max_file_bytes + 1)
                    if len(data) > spec.max_file_bytes:
                        skipped += 1
                        continue
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    skipped += 1
                    continue
                if "\0" in text:
                    skipped += 1
                    continue
                append(relative.as_posix(), {"path": relative.as_posix(), "text": text})
        revision = {"kind": "documents", "skipped_files": skipped}
    if not records:
        raise ValueError("Source contains no eligible records")
    return sorted(records, key=lambda record: record["external_id"]), revision
