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
import urllib.request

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
    platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() != 0,
    reason="The real root-to-worker transition requires a dedicated root Linux process",
)
def test_root_drop_preserves_cuda_thread_metadata_and_network_fence():
    # Reproduce the exact setuid failure without requiring a GPU: CUDA names its
    # native threads by writing procfs. Running only as an existing non-root user
    # misses this SageMaker startup path.
    broken = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os\nfrom pathlib import Path\n"
            "os.setgroups([]); os.setgid(10000); os.setuid(10000)\n"
            "p=Path(f'/proc/self/task/{os.getpid()}/comm')\n"
            "assert p.stat().st_uid == 0\n"
            "try: p.write_text('cuda-test')\n"
            "except PermissionError: print('reproduced')\n"
            "else: raise AssertionError('Expected the root-owned procfs regression')",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert broken.returncode == 0 and broken.stdout.strip() == "reproduced", broken.stderr
    source = """
import ctypes, errno, json, os, resource, socket, threading
from pathlib import Path
from faraday_compute.worker_egress import lock_egress
proof = lock_egress()
assert os.getuid() == os.geteuid() == 10000
assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
assert proof['own_thread_metadata_writable']
failures = []
def check():
    try:
        p = Path(f'/proc/self/task/{threading.get_native_id()}/comm')
        assert p.stat().st_uid == 10000
        before = p.read_text()
        p.write_text('cuda-test')
        assert p.read_text().strip() == 'cuda-test'
        p.write_text(before)
        try: socket.create_connection(('169.254.170.2', 80), timeout=1)
        except OSError as error: assert error.errno == errno.EPERM
        else: raise AssertionError('Outbound connection escaped')
        libc = ctypes.CDLL(None, use_errno=True)
        for number in (101, 310, 311, 438):
            assert libc.syscall(number, -1, 0, 0, 0, 0, 0) == -1
            assert ctypes.get_errno() == errno.EPERM
    except BaseException as error:
        failures.append(type(error).__name__)
check()
t = threading.Thread(target=check); t.start(); t.join()
assert not failures, failures
print(json.dumps(proof))
"""
    fixed = subprocess.run(
        [sys.executable, "-c", source], capture_output=True, text=True, timeout=10
    )
    assert fixed.returncode == 0, fixed.stderr
    assert json.loads(fixed.stdout)["effective_capabilities"] == 0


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
    pid = os.fork()
    if pid == 0:
        try:
            signal.alarm(20)
            proof = lock_egress()
            with pytest.raises(OSError):
                os.fstat(fd)

            def denied():
                for target in (address, ("169.254.170.2", 80), ("1.1.1.1", 443)):
                    with pytest.raises(OSError) as exc:
                        socket.create_connection(target, timeout=1)
                    assert exc.value.errno == errno.EPERM
                for family, kind in (
                    (socket.AF_INET, socket.SOCK_DGRAM),
                    (socket.AF_INET6, socket.SOCK_DGRAM),
                    (socket.AF_INET, socket.SOCK_RAW),
                ):
                    with pytest.raises(OSError) as exc:
                        socket.socket(family, kind)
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
                    sys.executable,
                    "-c",
                    "import errno,socket\n"
                    "try: socket.create_connection(('169.254.170.2',80),timeout=1)\n"
                    "except OSError as e: assert e.errno==errno.EPERM\n"
                    "else: raise AssertionError('Child escaped the socket restriction')",
                ],
                capture_output=True,
                timeout=5,
            )
            assert child.returncode == 0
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
            os._exit(1)
    os.close(fd)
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
