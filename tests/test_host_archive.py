"""Pre-release backup checks use synthetic archives and no live service."""

import gzip
import io
import json
import tarfile
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from faraday_compute import host_archive, host_backup, host_recovery
from faraday_compute.hosting import hosting, operator_lock

ROOT = "20261225T030000Z"
POINT = datetime(2026, 12, 25, 3, tzinfo=UTC)
STATE = {"tables": 9, "rows": 42, "sha256": "a" * 64}
OTHER = {**STATE, "sha256": "b" * 64}


@pytest.fixture
def paired(tmp_path, monkeypatch):
    volume = tmp_path / "operator"
    folder = volume / "dataset"
    folder.mkdir(parents=True)
    (folder / "private-orders").write_bytes(b"private content")
    (folder / ".operator.lock").write_bytes(b"nested file")
    (folder / ("a" * 120)).write_bytes(b"long-path")
    (volume / ".operator.lock").touch()
    backup = tmp_path / "backup"
    monkeypatch.setenv("FARADAY_DATA_DIR", str(volume))
    monkeypatch.setenv("FARADAY_DATABASE_URL", "postgresql://private-database")
    points = iter([POINT, POINT + timedelta(seconds=1)])
    monkeypatch.setattr(host_recovery, "snapshot", lambda _: (next(points, POINT), STATE))
    monkeypatch.setattr(host_backup.time, "sleep", lambda _: None)
    host_backup.create_backup(volume, backup, postgres_url="fixture")
    return volume, backup


def archive(backup, extra=None):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as out:
        out.add(backup, arcname=ROOT)
        if extra:
            out.addfile(extra)
    return raw.getvalue()


def verify(source, **kwargs):
    result = CliRunner().invoke(hosting, ["verify-backup", str(source), "--current"], **kwargs)
    assert "private" not in result.output
    return result


def test_current_checks_directory_file_and_pipe_without_extracting(paired, tmp_path):
    volume, backup = paired
    path = tmp_path / "backup.tar.gz"
    path.write_bytes(archive(backup))
    before = host_backup.inventory(volume)
    assert len(before) == 3
    for result in (verify(backup), verify(path), verify("-", input=path.read_bytes())):
        assert result.exit_code == 0, result.output
        assert "2026-12-25T03:00:01+00:00" in result.output
    assert host_backup.inventory(volume) == before
    assert not (tmp_path / ROOT).exists()


@pytest.mark.parametrize("change", ["edit", "missing", "extra", "nested", "both"])
def test_current_catches_file_drift_independent_of_restore(paired, change, monkeypatch):
    volume, backup = paired
    item = volume / "dataset/private-orders"
    if change == "extra":
        item.with_name("new").write_bytes(b"later")
    elif change == "missing":
        item.unlink()
    elif change == "nested":
        item.with_name(".operator.lock").write_bytes(b"edited")
    else:
        item.write_bytes(b"private changed")
    # Verifying a recovery target intentionally only compares its database.
    assert CliRunner().invoke(hosting, ["verify-backup", str(backup)]).exit_code == 0
    if change == "both":
        monkeypatch.setattr(host_recovery, "snapshot", lambda _: (POINT, OTHER))
    result = verify(backup)
    assert result.exit_code == 1 and "artifact files" in result.output
    assert ("PostgreSQL records" in result.output) == (change == "both")


@pytest.mark.parametrize("kind", ["file", "database"])
def test_second_scan_rejects_late_writes(paired, monkeypatch, kind):
    volume, backup = paired
    snapshots = iter([STATE, OTHER])

    def changing(_):
        state = next(snapshots)
        if state is OTHER and kind == "file":
            (volume / "newer").touch()
            state = STATE
        return POINT, state

    monkeypatch.setattr(host_recovery, "snapshot", changing)
    result = verify(backup)
    assert result.exit_code == 1 and "new paired backup" in result.output


def test_current_refuses_running_wrong_and_incomplete_volumes(paired, tmp_path, monkeypatch):
    volume, backup = paired
    with operator_lock(volume):
        result = verify(backup)
        assert result.exit_code == 1 and "Another operator" in result.output
    (volume / ".restore-in-progress").touch()
    result = verify(backup)
    assert result.exit_code == 1 and "Incomplete restore" in result.output
    wrong = tmp_path / "other"
    wrong.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(wrong))
    result = verify(backup)
    assert result.exit_code == 1 and "original operator" in result.output
    assert not list(wrong.iterdir())


@pytest.mark.parametrize("kind", ["cut", "crc", "appended", "hash", "duplicate", "binding", "v1"])
def test_bad_archive_never_queries_database(paired, kind, monkeypatch):
    _, backup = paired
    manifest = backup / host_backup.MANIFEST
    if kind == "hash":
        (backup / "dataset/private-orders").write_bytes(b"changed")
    if kind == "duplicate":
        manifest.write_bytes(b'{"files": {},' + manifest.read_bytes()[1:])
    if kind == "binding":
        manifest.write_text(manifest.read_text().replace("03:00:01", "03:00:02"))
    if kind == "v1":
        contents = json.loads(manifest.read_text())
        del contents["postgres"], contents["binding_sha256"]
        contents["format"] = "faraday-host-backup/1"
        manifest.write_text(json.dumps(contents))
    raw = archive(backup)
    if kind == "cut":
        raw = raw[:-4]
    if kind == "crc":
        raw = raw[:-8] + bytes(8)
    if kind == "appended":
        raw += gzip.compress(b"another archive")
    monkeypatch.setattr(host_recovery, "snapshot", lambda _: pytest.fail("unexpected DB query"))
    assert verify("-", input=raw).exit_code == 1


@pytest.mark.parametrize(
    "path,kind",
    [
        (ROOT + "/dataset/private-orders", tarfile.REGTYPE),
        ("another/private-orders", tarfile.REGTYPE),
        (ROOT + "/../private-orders", tarfile.REGTYPE),
        ("/absolute", tarfile.REGTYPE),
        (ROOT + "/other", tarfile.SYMTYPE),
        (ROOT + "/other", tarfile.LNKTYPE),
        (ROOT + "/other", tarfile.FIFOTYPE),
    ],
)
def test_unsafe_members_are_rejected_before_database(paired, path, kind):
    _, backup = paired
    member = tarfile.TarInfo(path)
    member.type = kind
    member.linkname = "private-orders"
    with pytest.raises(ValueError, match="archive|regular"):
        host_archive.read_archive(io.BytesIO(archive(backup, member)))


def test_inventory_does_not_silently_skip_an_unreadable_directory(paired, monkeypatch):
    volume, _ = paired
    scan = host_backup.os.scandir

    def permission_error(path):
        if str(path) == str(volume / "dataset"):
            raise PermissionError("private directory")
        return scan(path)

    monkeypatch.setattr(host_backup.os, "scandir", permission_error)
    with pytest.raises(ValueError, match="complete artifact inventory"):
        host_backup.inventory(volume)


def test_rejects_manifest_larger_than_the_stream_limit(paired, monkeypatch):
    _, backup = paired
    monkeypatch.setattr(host_archive, "_MAX_MANIFEST", 128)
    result = verify("-", input=archive(backup))
    assert result.exit_code == 1 and "too large" in result.output


def test_current_uses_existing_lock_without_writing_the_data_mount(paired):
    volume, backup = paired
    lock = volume / ".operator.lock"
    lock.chmod(0o400)
    assert verify(backup).exit_code == 0
    lock.unlink()
    result = verify(backup)
    assert result.exit_code == 1 and "Missing operator lock" in result.output
    assert not lock.exists()
