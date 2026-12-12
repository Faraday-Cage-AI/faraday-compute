"""Linux x86_64 serving fence: allow incoming TCP, deny initiating network traffic."""

import ctypes
import errno
import os
import platform
import resource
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
        # socket: only ordinary IPv4/IPv6 TCP sockets may be created.
        (JEQ, 0, 8, 41),
        (LD, 0, 0, 16),
        (JEQ, 1, 0, 2),
        (JEQ, 0, 4, 10),
        (LD, 0, 0, 24),
        (AND, 0, 0, 0xF),
        (JEQ, 0, 1, 1),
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
        # setuid resets dumpability, leaving /proc/self/task/*/comm owned by
        # root. CUDA writes its own thread names during initialization. Restore
        # ordinary same-UID procfs ownership after the irreversible UID drop.
        # This is not a filesystem sandbox: isolate each worker in its container.
        # Keep ordinary core files disabled; host piped-core handlers need their
        # own policy. The socket/ptrace/pidfd filters remain unchanged.
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if libc.prctl(4, 1, 0, 0, 0) != 0:  # PR_SET_DUMPABLE / SUID_DUMP_USER
            raise RuntimeError("Cannot restore worker-owned process metadata")
    if os.geteuid() == 0:
        raise RuntimeError("Model worker must not remain root")
    capabilities = [
        line.split()[1]
        for line in Path("/proc/self/status").read_text().splitlines()
        if line.startswith("CapEff:")
    ]
    if len(capabilities) != 1 or int(capabilities[0], 16):
        raise RuntimeError("Model worker must not retain Linux capabilities")
    # Fail before model loading if the host still prevents CUDA thread naming.
    thread_name = Path(f"/proc/self/task/{os.getpid()}/comm")
    try:
        name = thread_name.read_bytes()
        thread_name.write_bytes(name)
    except OSError:
        raise RuntimeError("Worker cannot update its own CUDA thread metadata") from None
    return {
        "policy_version": "linux-x86_64-v1",
        "seccomp_installed": True,
        "outbound_connect_denied": True,
        "uid": os.geteuid(),
        "effective_capabilities": 0,
        "own_thread_metadata_writable": True,
    }
