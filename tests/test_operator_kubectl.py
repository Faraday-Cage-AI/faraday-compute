"""Build-time installer retries with an offline release fixture."""

import hashlib
import importlib.util
import io
import ssl
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("installer", ROOT / "deploy/install-kubectl.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

PAYLOAD = b"verified client fixture"


@pytest.fixture
def build(tmp_path, monkeypatch):
    target = tmp_path / "kubectl"
    target.write_bytes(b"old")
    monkeypatch.setattr(installer.platform, "machine", lambda: "x86_64")
    monkeypatch.setitem(installer.CHECKSUMS, "amd64", hashlib.sha256(PAYLOAD).hexdigest())
    urlopen = Mock()
    wait = Mock()
    monkeypatch.setattr(installer.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(installer.time, "sleep", wait)
    return target, urlopen, wait


class Dropped(io.BytesIO):
    def read(self, size):
        if self.tell():
            raise ConnectionResetError()
        return super().read(size)


def test_partial_download_and_reset_retry_from_an_empty_file(build):
    target, urlopen, wait = build
    urlopen.side_effect = [
        URLError(ConnectionResetError()),
        Dropped(b"partial"),
        io.BytesIO(PAYLOAD),
    ]
    installer.install(target)
    assert urlopen.call_count == 3
    assert [x.args for x in wait.call_args_list] == [(1,), (2,)]
    assert len({x.args[0] for x in urlopen.call_args_list}) == 1
    assert target.read_bytes() == PAYLOAD and target.stat().st_mode & 0o777 == 0o755
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize(
    "error", [TimeoutError(), IncompleteRead(b"partial"), HTTPError("url", 503, "", {}, None)]
)
def test_stops_after_three_transient_failures(build, error):
    target, urlopen, wait = build
    urlopen.side_effect = error
    with pytest.raises(type(error)):
        installer.install(target)
    assert urlopen.call_count == 3 and wait.call_count == 2
    assert target.read_bytes() == b"old"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize(
    "error", [HTTPError("url", 404, "", {}, None), URLError(ssl.SSLCertVerificationError()), None]
)
def test_permanent_errors_and_checksum_mismatch_fail_immediately(build, error):
    target, urlopen, wait = build
    urlopen.side_effect = [error if error else io.BytesIO(b"wrong release"), io.BytesIO(PAYLOAD)]
    with pytest.raises(type(error) if error else ValueError):
        installer.install(target)
    assert urlopen.call_count == 1 and not wait.called
    assert target.read_bytes() == b"old"
    assert list(target.parent.iterdir()) == [target]
