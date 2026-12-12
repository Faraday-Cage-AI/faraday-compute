"""Linux x86_64 serving fence: allow incoming TCP, deny initiating network traffic."""

import ctypes
import errno
import os
import platform
import stat
from pathlib import Path


def lock_egress():
    """Restrict this fresh worker and its descendants before importing any model runtime.

    Irreversible. Only invoke in a dedicated, single-threaded Linux x86_64 worker.
    This is a socket restriction, not a complete container or filesystem boundary.
    """
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("This worker requires the reviewed Linux x86_64 syscall policy")
    if len(os.listdir("/proc/self/task")) != 1:
        raise RuntimeError("Install the worker restriction before starting threads")
    for fd in range(3):
        try:
            inherited_socket = stat.S_ISSOCK(os.fstat(fd).st_mode)
        except OSError:
            inherited_socket = False
        if inherited_socket:
            raise RuntimeError("Worker standard streams must not be inherited sockets")

    class Instruction(ctypes.Structure):
        _fields_ = [
            ("code", ctypes.c_ushort),
            ("jt", ctypes.c_ubyte),
            ("jf", ctypes.c_ubyte),
            ("k", ctypes.c_uint),
        ]

    class Program(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(Instruction))]

    # seccomp_data: syscall number at 0, architecture at 4, six u64 args at 16.
    LD, JEQ, JGE, AND, RET = 0x20, 0x15, 0x35, 0x54, 0x06
    ALLOW, DENY, KILL = 0x7FFF0000, 0x00050000 | errno.EPERM, 0x80000000
    instructions = [
        (LD, 0, 0, 4),
        (JEQ, 1, 0, 0xC000003E),
        (RET, 0, 0, KILL),
        (LD, 0, 0, 0),
        (JGE, 0, 1, 0x40000000),
        (RET, 0, 0, DENY),
    ]
    # connect/sendmsg/sendmmsg/io_uring_setup; ptrace/process_vm_readv/writev/
    # pidfd_getfd cannot borrow an unrestricted process or its connected descriptors.
    for number in (42, 46, 307, 425, 101, 310, 311, 438):
        instructions += [(JEQ, 0, 1, number), (RET, 0, 0, DENY)]
    # sendto is used by normal connected TCP responses with a null destination.
    instructions += [
        (JEQ, 0, 6, 44),
        (LD, 0, 0, 48),
        (JEQ, 0, 3, 0),
        (LD, 0, 0, 52),
        (JEQ, 0, 1, 0),
        (RET, 0, 0, ALLOW),
        (RET, 0, 0, DENY),
        # CUDA 13 creates local AF_UNIX SOCK_SEQPACKET sockets at startup.
        # Permit creation only; connect, sendmsg and addressed sendto remain
        # denied. IPv4/IPv6 retain the original TCP-only listener contract.
        (JEQ, 0, 12, 41),
        (LD, 0, 0, 16),
        (JEQ, 5, 0, 1),
        (JEQ, 1, 0, 2),
        (JEQ, 0, 7, 10),
        (LD, 0, 0, 24),
        (AND, 0, 0, 0xF),
        (JEQ, 3, 4, 1),
        (LD, 0, 0, 24),
        (AND, 0, 0, 0xF),
        (JEQ, 0, 1, 5),
        (RET, 0, 0, ALLOW),
        (RET, 0, 0, DENY),
        (RET, 0, 0, ALLOW),
    ]
    # No inherited network channel may survive the fence. Called once, before any
    # threads, model imports, listener, client or SDK is created.
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd > 2:
            try:
                os.close(fd)
            except OSError:
                pass
    array = (Instruction * len(instructions))(*(Instruction(*row) for row in instructions))
    program = Program(len(instructions), array)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:
        raise RuntimeError("Cannot disable privilege elevation")
    if libc.prctl(22, 2, ctypes.byref(program), 0, 0) != 0:
        raise RuntimeError("Cannot install outbound syscall policy")
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(10000)
        os.setuid(10000)
    if os.geteuid() == 0:
        raise RuntimeError("Model worker must not remain root")
    capabilities = [
        line.split()[1]
        for line in Path("/proc/self/status").read_text().splitlines()
        if line.startswith("CapEff:")
    ]
    if len(capabilities) != 1 or int(capabilities[0], 16):
        raise RuntimeError("Model worker must not retain Linux capabilities")
    return {
        "policy_version": "linux-x86_64-v2",
        "seccomp_installed": True,
        "outbound_connect_denied": True,
        "uid": os.geteuid(),
        "effective_capabilities": 0,
    }
