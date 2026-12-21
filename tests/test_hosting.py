import json

import pytest
from typer.testing import CliRunner

from faraday_compute.cli import app
from faraday_compute.config import Settings
from faraday_compute.host_backup import create_backup, restore_backup, verify_backup
from faraday_compute.hosting import check_storage, operator_lock


def test_secret_file_is_explicit_and_never_combined(tmp_path, monkeypatch):
    secret = tmp_path / "operator-token"
    secret.write_text("a" * 40 + "\n")
    monkeypatch.delenv("FARADAY_API_TOKEN", raising=False)
    monkeypatch.setenv("FARADAY_API_TOKEN_FILE", str(secret))
    assert Settings.from_env().token == "a" * 40
    monkeypatch.setenv("FARADAY_API_TOKEN", "b" * 40)
    with pytest.raises(ValueError, match="not both"):
        Settings.from_env()
    monkeypatch.delenv("FARADAY_API_TOKEN")
    secret.write_text(" " * 4100)
    with pytest.raises(ValueError, match="exceeds"):
        Settings.from_env()


def test_database_url_file_is_explicit_and_never_combined(tmp_path, monkeypatch):
    secret = tmp_path / "database-url"
    secret.write_text("postgresql://faraday:synthetic@postgres/faraday\n")
    monkeypatch.delenv("FARADAY_DATABASE_URL", raising=False)
    monkeypatch.setenv("FARADAY_DATABASE_URL_FILE", str(secret))
    settings = Settings(data_dir=tmp_path)
    assert settings.database_url == "postgresql://faraday:synthetic@postgres/faraday"
    assert "synthetic" not in repr(settings)
    monkeypatch.setenv("FARADAY_DATABASE_URL", "postgresql://other")
    with pytest.raises(ValueError, match="not both"):
        Settings(data_dir=tmp_path)


def test_host_rejects_ephemeral_directory_and_second_operator(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FARADAY_API_TOKEN", "test" * 10)
    result = CliRunner().invoke(app, ["host", "run"])
    assert result.exit_code == 1
    assert "mounted persistent volume" in result.output
    with operator_lock(tmp_path), pytest.raises(ValueError, match="Another operator"):
        with operator_lock(tmp_path):
            pytest.fail("Second process acquired the operator directory")
    with operator_lock(tmp_path):
        check_storage(tmp_path)


def test_backup_copies_artifacts_and_restores(tmp_path):
    source = tmp_path / "data"
    (source / "datasets").mkdir(parents=True)
    (source / "examples.jsonl").write_text('{"synthetic":true}\n')
    (source / "datasets" / "rows.jsonl").write_text('{"id":1}\n')
    backup = tmp_path / "backup"
    create_backup(source, backup)
    assert set(verify_backup(backup)["files"]) == {"examples.jsonl", "datasets/rows.jsonl"}
    # A replacement mount has the same absolute path, with the original kept intact.
    source.rename(tmp_path / "original")
    source.mkdir()
    restore_backup(backup, source)
    assert (source / "examples.jsonl").read_text() == '{"synthetic":true}\n'
    assert (source / "datasets" / "rows.jsonl").read_text() == '{"id":1}\n'
    with pytest.raises(ValueError, match="empty data directory"):
        restore_backup(backup, source)


def test_restore_rejects_corruption_and_unsafe_paths_before_writing(tmp_path):
    source = tmp_path / "data"
    source.mkdir()
    (source / "record").write_text("original")
    backup = tmp_path / "backup"
    create_backup(source, backup)
    source.rename(tmp_path / "original")
    source.mkdir()
    (backup / "record").write_text("changed")
    with pytest.raises(ValueError, match="hashes"):
        restore_backup(backup, source)
    assert not list(source.iterdir())
    manifest = backup / "faraday-backup.json"
    data = json.loads(manifest.read_text())
    data["files"]["../outside"] = "0" * 64
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Unsafe path"):
        restore_backup(backup, source)


def test_restore_accepts_empty_ext4_filesystem_directory(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "record").write_text("synthetic")
    backup = tmp_path / "backup"
    create_backup(data, backup)
    data.rename(tmp_path / "original")
    data.mkdir()
    filesystem_directory = data / "lost+found"
    filesystem_directory.mkdir()
    filesystem_inode = filesystem_directory.stat().st_ino

    restore_backup(backup, data)

    assert (data / "record").read_text() == "synthetic"
    assert filesystem_directory.stat().st_ino == filesystem_inode
    assert not list(filesystem_directory.iterdir())
    assert not (data / ".restore-in-progress").exists()


@pytest.mark.parametrize("existing", ["recovered-file", "directory", "symlink", "file"])
def test_restore_never_discards_lost_found_data(tmp_path, existing):
    data = tmp_path / "data"
    data.mkdir()
    backup = tmp_path / "backup"
    create_backup(data, backup)
    filesystem_directory = data / "lost+found"
    if existing == "symlink":
        other = tmp_path / "other"
        other.mkdir()
        filesystem_directory.symlink_to(other, target_is_directory=True)
    elif existing == "file":
        filesystem_directory.write_text("existing data")
    else:
        filesystem_directory.mkdir()
        if existing == "recovered-file":
            (filesystem_directory / "record").write_text("recovered data")
        else:
            (filesystem_directory / "recovered-directory").mkdir()

    with pytest.raises(ValueError, match="empty data directory"):
        restore_backup(backup, data)
    assert filesystem_directory.exists()
    assert not (data / ".restore-in-progress").exists()


def test_backup_rejects_links_and_incomplete_restore(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "escape").symlink_to(tmp_path / "private")
    with pytest.raises(ValueError, match="without links"):
        create_backup(data, tmp_path / "backup")
    (data / "escape").unlink()
    (data / ".restore-in-progress").write_text("interrupted")
    with pytest.raises(ValueError, match="incomplete restore"):
        check_storage(data)


def test_backup_refuses_live_operator(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    with operator_lock(tmp_path):
        result = CliRunner().invoke(app, ["host", "backup", str(tmp_path.parent / "backup")])
    assert result.exit_code == 1
    assert "Another operator" in result.output


def test_interrupted_restore_keeps_startup_blocked(tmp_path, monkeypatch):
    import faraday_compute.host_backup as recovery

    data = tmp_path / "data"
    data.mkdir()
    (data / "one").write_text("first artifact")
    backup = tmp_path / "backup"
    create_backup(data, backup)
    data.rename(tmp_path / "original")
    data.mkdir()

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(recovery.shutil, "copyfile", disk_full)
    with pytest.raises(OSError, match="disk full"):
        restore_backup(backup, data)
    with pytest.raises(ValueError, match="incomplete restore"):
        check_storage(data)


def test_paired_backups_reject_drift_and_restores_stay_blocked_on_late_change(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from faraday_compute import host_recovery
    from faraday_compute.host_backup import MANIFEST

    start = datetime(2026, 1, 1, 0, 0, 0, 900000, tzinfo=UTC)
    data = tmp_path / "data"
    data.mkdir()
    (data / "report").write_text("v1")
    backup = tmp_path / "backup"
    a = {"rows": 1, "sha256": "a" * 64}
    b = {"rows": 1, "sha256": "b" * 64}
    end = start + timedelta(seconds=1)
    snapshots = iter(
        [(start, a), (end, b), (start, a), (start, a), (start, a), (end, a), (end, a), (end, b)]
    )
    monkeypatch.setattr(host_recovery, "snapshot", lambda url: next(snapshots))
    monkeypatch.setattr("faraday_compute.host_backup.time.sleep", lambda _: None)
    for _ in range(2):
        with pytest.raises(ValueError, match="changed or clock"):
            create_backup(data, backup, postgres_url="fixture")
        assert not backup.exists()
    point = create_backup(data, backup, postgres_url="fixture")
    assert point["restore_at"] == "2026-01-01T00:00:01+00:00"
    path = backup / MANIFEST
    clean = path.read_text()
    path.write_text(clean.replace("00:00:01", "00:00:00"))
    with pytest.raises(ValueError, match="manifest changed"):
        verify_backup(backup, database_url="fixture")
    path.write_text(clean)
    (data / "report").unlink()
    with pytest.raises(ValueError, match="records differ"):
        restore_backup(backup, data, database_url="fixture")
    with pytest.raises(ValueError, match="incomplete restore"):
        check_storage(data)


def test_pairing_is_mandatory_when_requested_and_invalid_connections_stay_private(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    backup = tmp_path / "backup"
    create_backup(data, backup)
    with pytest.raises(ValueError, match="paired PostgreSQL"):
        restore_backup(backup, data, require_postgres=True)
    with pytest.raises(ValueError, match="direct PostgreSQL") as exc:
        create_backup(data, tmp_path / "next", postgres_url="bad://hidden")
    assert "hidden" not in str(exc.value) and not (tmp_path / "next").exists()


def test_backup_rejects_a_file_changing_while_copied(tmp_path, monkeypatch):
    import faraday_compute.host_backup as recovery

    directory = tmp_path / "operator"
    directory.mkdir()
    (directory / "record").write_text("one")
    copy = recovery.shutil.copyfile

    def update(source, target):
        copy(source, target)
        source.write_text("two")

    monkeypatch.setattr(recovery.shutil, "copyfile", update)
    with pytest.raises(ValueError, match="files changed"):
        create_backup(directory, tmp_path / "backup")
    assert not (tmp_path / "backup").exists()
