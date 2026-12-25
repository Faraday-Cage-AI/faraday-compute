"""Evidence from the actual CUDA child of an isolated, synthetic-only replica."""

import ctypes
import errno
import hashlib
import os
import socket


def private_network():
    """A Shadeform model process must never share the bootstrap network."""
    link = "/proc/self/ns/net"
    previous = os.readlink(link)
    os.unshare(os.CLONE_NEWNET)
    if os.readlink(link) == previous or [name for _, name in socket.if_nameindex()] != ["lo"]:
        raise RuntimeError("Expected a new loopback-only network namespace")


def start(*, shade=False):
    # This is the existing Studio worker fence, bundled alongside the replica.
    from worker_egress import lock_egress

    if any(k.startswith(("AWS_", "MODAL_", "SHADEFORM_")) for k in os.environ):
        raise RuntimeError("Worker inherited provider configuration")
    if shade:
        private_network()
    proof = lock_egress()
    if shade:
        proof["network_namespace"] = "loopback-only"
    if os.geteuid() == 0 or proof.get("effective_capabilities") != 0:
        raise RuntimeError("Worker privileges are still present")
    # Test a denied syscall without sending data to any external address.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(("127.0.0.1", 1)) != errno.EPERM:
            raise RuntimeError("Outbound connection policy not enforced")
    return dict(proof, denied=True, provider_env=False)


def device(proof):
    import torch

    driver = ctypes.CDLL("libcuda.so.1")
    identifier = ctypes.create_string_buffer(16)
    if (
        torch.cuda.device_count() != 1
        or driver.cuDeviceGetUuid(ctypes.byref(identifier), torch.cuda.current_device())
        or not any(identifier.raw)
    ):
        raise RuntimeError("Cannot bind the worker to a single device")
    # No customer or job salt: detect duplicate device claims between workspaces.
    return dict(proof, device_sha256=hashlib.sha256(identifier.raw).hexdigest())
