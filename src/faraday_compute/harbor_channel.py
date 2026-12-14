"""Private inherited socket framing; no listener, provider credentials or URLs."""

import json
import struct

MAX_FRAME = 2 * 1024 * 1024
MAX_CHANNELS = 8


def send(channel, value):
    body = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    if not 1 <= len(body) <= MAX_FRAME:
        raise ValueError("Harbor message exceeds its limit")
    channel.sendall(struct.pack("!I", len(body)) + body)


def receive(channel, *, limit=MAX_FRAME):
    def read(size):
        chunks = bytearray()
        while len(chunks) < size:
            chunk = channel.recv(size - len(chunks))
            if not chunk:
                raise EOFError("Harbor worker channel closed")
            chunks.extend(chunk)
        return bytes(chunks)

    size = struct.unpack("!I", read(4))[0]
    if not 1 <= size <= limit:
        raise ValueError("Harbor message exceeds its limit")
    value = json.loads(read(size))
    if not isinstance(value, dict):
        raise ValueError("Harbor messages must be objects")
    return value
