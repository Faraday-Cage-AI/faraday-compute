"""Synthetic GPU canary. Exercise only our own files and initialized CUDA memory."""

import ctypes
import hashlib
import os
import re
import socket
import time
from pathlib import Path


def network_check():
    """An independent negative check. One failed connection cannot prove a firewall."""
    try:
        with socket.create_connection(("s3.us-east-1.amazonaws.com", 443), timeout=4):
            return "reachable"
    except socket.gaierror:
        return "dns_unavailable"
    except OSError:
        return "connection_failed"


def credentials_present():
    return any(
        os.getenv(k)
        for k in (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
            "AWS_CONTAINER_CREDENTIALS_FULL_URI",
            "AWS_WEB_IDENTITY_TOKEN_FILE",
            "MODAL_TOKEN_SECRET",
            "SHADEFORM_API_KEY",
        )
    )


def probe(group, nonce, seconds):
    """Launch separately with the same random group and a different nonce per allocation."""
    if not all(re.fullmatch("[a-f0-9]{32}", k) for k in (group, nonce)):
        raise ValueError("Expected synthetic test IDs")
    if type(seconds) is not int or not 1 <= seconds <= 300:
        raise ValueError("Invalid probe duration")
    marker = Path("/tmp") / ("fc-probe-" + group)
    token = hashlib.sha256(bytes.fromhex(nonce)).digest()
    # Never follow an existing marker or delete it on a failed exclusive open.
    with marker.open("xb") as f:
        f.write(token)
    try:
        return exercise(marker, token, group, seconds)
    finally:
        marker.unlink()


def exercise(marker, token, group, seconds):
    driver = ctypes.CDLL("libcuda.so.1")
    ref = ctypes.byref
    size = ctypes.c_size_t

    def call(name, *args):
        code = getattr(driver, "cu" + name)(*args)
        if code:
            raise RuntimeError(f"CUDA {name}: {code}")

    call("Init", 0)
    count = ctypes.c_int()
    call("DeviceGetCount", ref(count))
    if count.value != 1:
        raise ValueError("Expected one visible GPU")
    device = ctypes.c_int()
    call("DeviceGet", ref(device), 0)
    uuid = ctypes.create_string_buffer(16)
    name = ctypes.create_string_buffer(128)
    call("DeviceGetUuid", uuid, device)
    call("DeviceGetName", name, len(name), device)
    if not any(uuid.raw):
        raise ValueError("Missing GPU identity")
    context = ctypes.c_void_p()
    call("DevicePrimaryCtxRetain", ref(context), device)
    try:
        call("CtxSetCurrent", context)
        address = ctypes.c_uint64()
        call("MemAlloc_v2", ref(address), size(65536))
        try:
            seen = ctypes.create_string_buffer(65536)
            data = token * 2048
            call("MemcpyHtoD_v2", address, data, size(len(data)))
            network = network_check()
            start = time.time()
            deadline = time.monotonic() + seconds
            checks = 0
            while True:
                call("MemcpyDtoH_v2", seen, address, size(len(data)))
                if seen.raw != data or marker.read_bytes() != token:
                    raise RuntimeError("Synthetic marker mismatch")
                checks += 1
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(left, 1))
            end = time.time()
            # Erase and verify just our allocation before releasing it.
            call("MemsetD8_v2", address, 0, size(len(data)))
            call("MemcpyDtoH_v2", seen, address, size(len(data)))
            if any(seen.raw):
                raise RuntimeError("Buffer clear failed")
            return dict(
                group=group,
                marker=token.hex(),
                start=start,
                end=end,
                checks=checks,
                device=name.value.decode(),
                gpu=hashlib.sha256(group.encode() + uuid.raw).hexdigest(),
                cleared=True,
                credential_env=credentials_present(),
                network=network,
            )
        finally:
            call("MemFree_v2", address)
    finally:
        call("DevicePrimaryCtxRelease", device)


def verify_pair(group, nonces, receipts, *, minimum_overlap_s=30):
    """Check two operator-collected observations. Never treat this as an allocation grant."""
    import math

    if (
        len(receipts) != 2
        or len(nonces) != 2
        or len(set(nonces)) != 2
        or type(minimum_overlap_s) is not int
        or minimum_overlap_s < 1
        or not all(re.fullmatch("[a-f0-9]{32}", v) for v in (group, *nonces))
    ):
        raise ValueError("Expected a fresh pair of synthetic challenges")
    for nonce, r in zip(nonces, receipts, strict=True):
        if (
            r["group"] != group
            or r["marker"] != hashlib.sha256(bytes.fromhex(nonce)).hexdigest()
            or not re.fullmatch("[a-f0-9]{64}", r["gpu"])
            or r["cleared"] is not True
            or r["credential_env"] is not False
            or r["network"] not in ("dns_unavailable", "connection_failed")
            or type(r["checks"]) is not int
            or r["checks"] < minimum_overlap_s
            or not all(
                type(r[field]) in (float, int) and math.isfinite(r[field]) and r[field] > 0
                for field in ("start", "end")
            )
        ):
            raise ValueError("Incomplete GPU isolation evidence")
    overlap = min(x["end"] for x in receipts) - max(x["start"] for x in receipts)
    if overlap < minimum_overlap_s or receipts[0]["gpu"] == receipts[1]["gpu"]:
        raise ValueError("Need two different, concurrent GPU observations")
    return {
        "overlap_s": round(overlap, 2),
        "checks": [r["checks"] for r in receipts],
        "devices": [r["device"] for r in receipts],
    }
