"""Exercise the systemd listener with a disposable origin. Run via rehearse.sh."""

import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCKS = Path("/usr/local/share/faraday-studio")
PATH = "/v1/workspaces/home/reads?item=one%2Ftwo&item=three"
HEADERS = {
    "Host": "studio.invalid",
    "Cookie": "session=synthetic",
    "Cf-Access-Jwt-Assertion": "synthetic-assertion",
    "Authorization": "Bearer synthetic",
}
HOOK = """
unit=$1
systemctl() {
    [[ $* == 'is-active --quiet faraday-studio-handoff.service' ]] || return 1
    /usr/bin/systemctl is-active --quiet "$unit"
}
source /usr/local/share/faraday-studio/handoff.sh
studio_drain || { echo busy; exit 1; }
echo drained
while read -r -t 30 line; do
    [[ $line == resume ]] || exit 2
    if studio_resume; then exit 0; fi
    echo paused
done
exit 1
"""


def check_isolation(unit, network, admission, inflight):
    # Fail before binding a port or making even a local request.
    if (
        not re.fullmatch(r"studio-rehearse-[A-Za-z0-9]{8}\.service", unit)
        or network != os.readlink("/proc/self/ns/net")
        or network == os.readlink("/proc/1/ns/net")
        or socket.if_nameindex() != [(1, "lo")]
    ):
        raise RuntimeError("Expected an isolated test network")
    for name, expected in (("admission", admission), ("inflight", inflight)):
        st = (LOCKS / name).stat()
        if f"{st.st_dev}:{st.st_ino}" != expected:
            raise RuntimeError("Expected disposable locks")


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self):
        if self.path == "/v1/session" and "Authorization" not in self.headers:
            self.send_response(200 if self.server.revision == "bad" else 401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path != PATH or any(self.headers.get(k) != v for k, v in HEADERS.items()):
            self.send_error(400)
            return
        item = self.headers.get("X-Test")
        self.server.received.append((self.command, item, self.server.revision))
        if item == "stream":
            self.server.started.set()
            self.server.finish.wait(timeout=15)
        body = self.server.revision.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Revision", self.server.revision)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = respond


@contextmanager
def origin(revision, received):
    with ThreadingHTTPServer(("127.0.0.1", 718), Origin) as server:
        server.revision = revision
        server.received = received
        server.started = threading.Event()
        server.finish = threading.Event()
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield server
        finally:
            server.finish.set()
            server.shutdown()
            thread.join()


def request(method, item, revision=None, port=8080):
    client = HTTPConnection("127.0.0.1", port, timeout=32)
    try:
        if item == "anonymous":
            client.request("GET", "/v1/session")
        else:
            client.request(
                method,
                PATH,
                b"{}" if method == "POST" else None,
                headers={**HEADERS, "X-Test": item},
            )
        reply = client.getresponse()
        body = reply.read()
        if item == "anonymous":
            assert reply.status == (200 if revision == "bad" else 401)
        elif method == "POST":
            assert reply.status == 503
            assert reply.getheader("X-Faraday-Request-Accepted") == "false"
            assert reply.getheader("Retry-After") == "2"
        else:
            assert reply.status == 200 and reply.getheader("X-Revision") == revision
            assert body == (b"" if method == "HEAD" else revision.encode())
    finally:
        client.close()


def resume(process):
    process.stdin.write("resume\n")
    process.stdin.flush()


def drain(unit):
    return subprocess.Popen(
        ["bash", "-euc", HOOK, "rehearse", unit],
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )


def run(unit):
    received = []
    with ThreadPoolExecutor(max_workers=20) as pool:
        with origin("old", received) as old:
            request("GET", "anonymous")
            stream = pool.submit(request, "GET", "stream", "old")
            assert old.started.wait(3)
            start = time.monotonic()
            with drain(unit) as busy:
                assert busy.stdout.readline().strip() == "busy"
                assert busy.wait(2) == 1
            assert 7.5 <= time.monotonic() - start < 14
            request("GET", "still-serving", "old")
            old.finish.set()
            stream.result()
            print("PASS busy origin kept serving, existing request finished", flush=True)
            pause = drain(unit)
            assert pause.stdout.readline().strip() == "drained"
        # No process owns the backend port during this interval.
        with pause:
            start = time.monotonic()
            reads = [("HEAD" if i % 4 == 0 else "GET", str(i), "new") for i in range(20)]
            pending = [pool.submit(request, *read) for read in reads]
            request("POST", "during-stop")
            time.sleep(16)
            with origin("new", received):
                request("GET", "anonymous", port=718)
                request("GET", "direct", "new", port=718)
                request("POST", "before-ready")
                assert not any(future.done() for future in pending)
                resume(pause)
                assert pause.wait(5) == 0
                for future in pending:
                    future.result()
                elapsed = time.monotonic() - start
                request("GET", "anonymous")
                expected = [
                    ("GET", "stream", "old"),
                    ("GET", "still-serving", "old"),
                    ("GET", "direct", "new"),
                    *reads,
                ]
                assert Counter(received) == Counter(expected)
                print(
                    f"PASS 20 reads delivered once in {elapsed:.2f}s, 2 writes refused, "
                    "anonymous access denied",
                    flush=True,
                )
                rollback = drain(unit)
                assert rollback.stdout.readline().strip() == "drained"
        with rollback:
            read = pool.submit(request, "GET", "rollback", "new")
            with origin("bad", received):
                request("GET", "anonymous", "bad", port=718)
                resume(rollback)
                assert rollback.stdout.readline().strip() == "paused"
                request("POST", "during-rollback")
                assert not read.done()
            with origin("new", received):
                resume(rollback)
                assert rollback.wait(5) == 0
                read.result()
                request("GET", "anonymous")
                expected.append(("GET", "rollback", "new"))
                assert Counter(received) == Counter(expected)
                print("PASS rejected unsafe origin and delivered queued read once after rollback")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    check_isolation(*sys.argv[1:])
    run(sys.argv[1])
