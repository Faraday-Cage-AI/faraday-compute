"""Private writable runtime caches for workers that drop root before model imports."""

import os
import tempfile
from pathlib import Path


def prepare_worker_cache():
    # Image layers can contain root-owned ~/.triton and compiler caches. Never
    # reuse or chmod those shared paths; give each worker a fresh private root.
    root = Path(tempfile.mkdtemp(prefix="faraday-worker-", dir="/tmp"))
    uid = 10000 if os.geteuid() == 0 else os.geteuid()
    gid = 10000 if os.geteuid() == 0 else os.getegid()
    os.chown(root, uid, gid)
    paths = {
        "HOME": root / "home",
        "TMPDIR": root / "tmp",
        "XDG_CACHE_HOME": root / "cache",
        "HF_HOME": root / "huggingface",
        "TORCH_HOME": root / "torch",
        "TRITON_CACHE_DIR": root / "triton",
        "TORCHINDUCTOR_CACHE_DIR": root / "inductor",
        "CUDA_CACHE_PATH": root / "cuda",
    }
    for path in paths.values():
        path.mkdir(mode=0o700)
        os.chown(path, uid, gid)
    os.environ.update({key: str(value) for key, value in paths.items()})
    tempfile.tempdir = None
    return root
