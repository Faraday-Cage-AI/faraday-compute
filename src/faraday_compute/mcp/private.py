"""Connect a trusted stdio client to a running standalone Studio on this computer."""

import argparse
import asyncio
import errno
import logging
import os
import select
import socket
import stat
import sys
import tempfile
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path

SOCKET_NAME = "mcp.sock"
MAX_CLIENTS = 8
# A one-MiB CSV can expand in JSON, including escaped characters.
MAX_LINE = 8 * 1024 * 1024


def desktop_launcher_available(folder: Path) -> bool:
    """Check the desktop launcher's fixed location without accepting a command override."""
    if folder.name != "workspace":
        return False
    launcher = folder.parent / "faraday-private-mcp"
    try:
        parent = folder.parent.lstat()
        info = launcher.lstat()
        return (
            stat.S_ISDIR(parent.st_mode)
            and stat.S_ISREG(info.st_mode)
            and parent.st_uid == info.st_uid == os.getuid()
            and not (parent.st_mode | info.st_mode) & 0o022
            and bool(info.st_mode & stat.S_IXUSR)
            and os.access(launcher, os.X_OK)
        )
    except OSError:
        return False


def address(folder: Path) -> Path:
    """Require a private directory. Never follow a substituted link or remove a normal file."""
    info = folder.lstat()
    if (
        folder.resolve(strict=True) != folder
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("Use the owner's absolute, mode-0700 Private Studio data directory.")
    path = folder / SOCKET_NAME
    try:
        item = path.lstat()
    except FileNotFoundError:
        return path
    if not stat.S_ISSOCK(item.st_mode) or item.st_uid != os.getuid() or item.st_mode & 0o077:
        raise ValueError("Expected an owner-only Studio socket.")
    return path


@contextmanager
def _socket_name(path: Path):
    """Shorten only the OS call. Ownership checks and cleanup use the real path."""
    # The macOS Unix socket address has 104 bytes including the terminator.
    if len(os.fsencode(path)) < 104:
        yield str(path)
        return

    # Never change the process working directory in the threaded operator.
    # A private, short-lived directory alias keeps the socket in the workspace
    # and works even if the user's default temporary directory is very long.
    parent = Path("/tmp").stat()
    if parent.st_uid not in (0, os.getuid()) or (
        parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX
    ):
        raise ValueError("A trusted temporary directory is required for a long socket path.")
    with tempfile.TemporaryDirectory(prefix="fc-", dir="/tmp") as short:
        alias = Path(short) / "w"
        alias.symlink_to(path.parent, target_is_directory=True)
        yield str(alias / path.name)


def bind(folder):
    path = address(folder)
    if path.exists():
        # Studio already holds the exclusive dataset controller lock. A crash
        # can leave its socket behind. Never unlink a live or unknown listener.
        with closing(socket.socket(socket.AF_UNIX)) as probe, _socket_name(path) as name:
            probe.settimeout(1)
            if probe.connect_ex(name) != errno.ECONNREFUSED:
                raise ValueError("The Studio socket is in use.")
        path.unlink()
    sock = socket.socket(socket.AF_UNIX)
    try:
        with _socket_name(path) as name:
            sock.bind(name)
        path.chmod(0o600)
        return sock, path, path.lstat()
    except BaseException:
        sock.close()
        raise


class Output:
    """The MCP SDK owns JSON-RPC framing. Adapt its text output to the socket."""

    def __init__(self, writer):
        self.writer = writer

    async def write(self, text):
        self.writer.write(text.encode())

    async def flush(self):
        await self.writer.drain()


async def session(app, settings, reader, writer):
    import httpx
    from mcp import stdio_server

    from .operator import Operator
    from .server import create_server

    # Each client gets independent previews, approvals and cancellation. No HTTP listener
    # or credential handoff. Even an inherited targets file cannot add a destination.
    op = Operator(
        "http://127.0.0.1",
        settings.token,
        "home",
        "0.00",
        private_studio=True,
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
    )
    op.tenant = settings.tenant
    server = create_server(op)
    async with op.http, stdio_server(stdin=reader, stdout=Output(writer)) as (rx, tx):
        await server.run(rx, tx, server.create_initialization_options())


@asynccontextmanager
async def listen(app, settings):
    # Check optional dependencies before opening any socket.
    from . import server as _server  # noqa: F401

    clients = set()
    closing_link = False

    async def accept(reader, writer):
        task = asyncio.current_task()
        if closing_link or len(clients) >= MAX_CLIENTS:
            writer.close()
            return
        clients.add(task)
        try:
            await session(app, settings, reader, writer)
        except Exception:
            # Malformed requests and broken pipes can contain private inputs.
            # Close this session only. Never log transport or validation payloads.
            logging.getLogger(__name__).warning("Closed a failed Private Studio MCP session.")
        finally:
            writer.close()
            clients.discard(task)

    sock, path, owner = bind(settings.data_dir)
    try:
        listener = await asyncio.start_unix_server(accept, sock=sock, limit=MAX_LINE)
        try:
            yield
        finally:
            closing_link = True
            # Python 3.12+ waits for active streams in wait_closed. Disconnect
            # idle clients first so Studio's dataset lease is always released.
            listener.close()
            for task in tuple(clients):
                task.cancel()
            await asyncio.gather(*clients, return_exceptions=True)
            await listener.wait_closed()
    finally:
        sock.close()
        try:
            if os.path.samestat(owner, path.lstat()):
                path.unlink()
        except FileNotFoundError:
            pass


def relay(conn):
    """One connection per stdio process. Never reconnect or replay a lost write."""
    while True:
        ready, _, _ = select.select([conn, sys.stdin.buffer], [], [])
        if conn in ready:
            reply = conn.recv(65536)
            if not reply:
                return
            sys.stdout.buffer.write(reply)
            sys.stdout.buffer.flush()
        if sys.stdin.buffer in ready:
            chunk = os.read(sys.stdin.fileno(), 65536)
            if not chunk:
                return
            conn.sendall(chunk)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Absolute path to the private data directory")
    args = parser.parse_args()
    try:
        with closing(socket.socket(socket.AF_UNIX)) as conn:
            with _socket_name(address(args.directory)) as name:
                conn.connect(name)
            relay(conn)
    except (OSError, ValueError):
        raise SystemExit(
            "Open Private Studio with MCP enabled and check the private directory."
        ) from None


if __name__ == "__main__":
    main()
