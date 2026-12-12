"""Exercise the actual kernel boundary in a sacrificial process, never pytest itself."""

import errno
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import time
import traceback
import urllib.request
from pathlib import Path

import pytest

from faraday_compute.worker_egress import lock_egress


def test_unsupported_host_does_not_silently_skip_isolation(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Unsupported")
    with pytest.raises(RuntimeError, match="Linux x86_64"):
        lock_egress()


def test_worker_rejects_credentials_before_runtime_import():
    marker = "synthetic-secret-must-not-appear"
    child = subprocess.run(
        [sys.executable, "-m", "faraday_compute.isolated_worker", "train", "--config", "/missing"],
        env={**os.environ, "AWS_ACCESS_KEY_ID": marker},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert child.returncode != 0
    assert "credential material" in child.stderr
    assert marker not in child.stdout + child.stderr
    assert "training.py" not in child.stderr


def test_existing_threads_fail_before_descriptors_are_closed(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(os, "listdir", lambda path: ["thread-one", "thread-two"])
    monkeypatch.setattr(os, "close", lambda fd: pytest.fail("A descriptor was closed"))
    with pytest.raises(RuntimeError, match="before starting threads"):
        lock_egress()


@pytest.mark.skipif(
    platform.system() != "Linux" or platform.machine() != "x86_64",
    reason="The syscall policy must be exercised on native Linux x86_64",
)
def test_kernel_blocks_outbound_and_descendants_but_serves_inbound():
    # A real reachable control socket rules out testing only an absent service.
    control = socket.socket()
    control.bind(("127.0.0.1", 0))
    control.listen(5)
    address = control.getsockname()
    with socket.create_connection(address, timeout=2):
        pass
    fd = control.detach()
    # CUDA needs to create a local sequenced-packet socket. A live abstract Unix
    # listener proves the fence still denies connecting, not just a missing path.
    unix_address = f"\0faraday-egress-{os.getpid()}-{time.monotonic_ns()}"
    unix_control = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    unix_control.bind(unix_address)
    unix_control.listen(5)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
        client.connect(unix_address)
    unix_fd = unix_control.detach()
    expected_uid = 10000 if os.geteuid() == 0 else os.geteuid()
    # CI's checkout is private to its runner account. Execute the actual Python
    # binary from /, not a venv symlink through that directory after dropping UID.
    child_python = os.path.realpath(sys.executable)
    pid = os.fork()
    if pid == 0:
        try:
            signal.alarm(20)
            from faraday_compute.worker_cache import prepare_worker_cache

            prepare_worker_cache()
            proof = lock_egress()
            for key in ("TRITON_CACHE_DIR", "TORCHINDUCTOR_CACHE_DIR", "HF_HOME", "TMPDIR"):
                cache = Path(os.environ[key])
                assert cache.stat().st_uid == expected_uid
                assert cache.stat().st_mode & 0o777 == 0o700
                (cache / "worker-write-check").write_text("private writable runtime cache")
            with pytest.raises(OSError):
                os.fstat(fd)
            with pytest.raises(OSError):
                os.fstat(unix_fd)
            assert proof["uid"] == expected_uid
            assert proof["effective_capabilities"] == 0
            assert proof["policy_version"] == "linux-x86_64-v2"

            def denied():
                for target in (address, ("169.254.170.2", 80), ("1.1.1.1", 443)):
                    with pytest.raises(OSError) as exc:
                        socket.create_connection(target, timeout=1)
                    assert exc.value.errno == errno.EPERM
                for family, kind in (
                    (socket.AF_INET, socket.SOCK_DGRAM),
                    (socket.AF_INET6, socket.SOCK_DGRAM),
                    (socket.AF_INET, socket.SOCK_RAW),
                    (socket.AF_UNIX, socket.SOCK_STREAM),
                    (socket.AF_UNIX, socket.SOCK_DGRAM),
                ):
                    with pytest.raises(OSError) as exc:
                        socket.socket(family, kind)
                    assert exc.value.errno == errno.EPERM
                for flags in (0, socket.SOCK_CLOEXEC, socket.SOCK_NONBLOCK):
                    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET | flags) as local:
                        with pytest.raises(OSError) as exc:
                            local.connect(unix_address)
                        assert exc.value.errno == errno.EPERM

            denied()
            import ctypes

            libc = ctypes.CDLL(None, use_errno=True)
            # Bad arguments would normally yield EBADF/EFAULT/ESRCH. The installed
            # policy rejects alternate dispatch and foreign descriptor access first.
            for syscall in (46, 307, 425, 101, 310, 311, 438):
                assert libc.syscall(syscall, -1, 0, 0, 0, 0, 0) == -1
                assert ctypes.get_errno() == errno.EPERM
            import threading

            failures = []

            def threaded():
                try:
                    denied()
                except BaseException:
                    failures.append(True)

            thread = threading.Thread(target=threaded)
            thread.start()
            thread.join()
            assert not failures
            child = subprocess.run(
                [
                    child_python,
                    "-I",
                    "-c",
                    "import errno,socket\n"
                    "try: socket.create_connection(('169.254.170.2',80),timeout=1)\n"
                    "except OSError as e: assert e.errno==errno.EPERM\n"
                    "else: raise AssertionError('Child escaped the socket restriction')",
                ],
                capture_output=True,
                cwd="/",
                timeout=5,
            )
            assert child.returncode == 0, child.stderr.decode(errors="replace")
            from http.server import BaseHTTPRequestHandler, HTTPServer

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    body = json.dumps(proof).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass

            with HTTPServer(address, Handler) as listener:
                listener.handle_request()
            os._exit(0)
        except BaseException:
            os.write(2, traceback.format_exc().encode())
            os._exit(1)
    os.close(fd)
    os.close(unix_fd)
    waited = False
    try:
        observed = None
        for _ in range(40):
            try:
                with urllib.request.urlopen(
                    f"http://{address[0]}:{address[1]}", timeout=1
                ) as reply:
                    observed = json.load(reply)
                break
            except OSError:
                time.sleep(0.1)
        assert observed is not None, "Isolated child did not serve a verified reply"
        assert observed["seccomp_installed"] and observed["uid"] > 0
        _, status = os.waitpid(pid, 0)
        waited = True
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        if not waited:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
