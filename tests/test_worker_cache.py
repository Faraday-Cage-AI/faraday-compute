import os
import shutil
from pathlib import Path

from faraday_compute.worker_cache import prepare_worker_cache


def test_runtime_caches_do_not_reuse_inherited_locations(tmp_path, monkeypatch):
    import tempfile

    for name in (
        "HOME",
        "TMPDIR",
        "XDG_CACHE_HOME",
        "HF_HOME",
        "TORCH_HOME",
        "TRITON_CACHE_DIR",
        "TORCHINDUCTOR_CACHE_DIR",
        "CUDA_CACHE_PATH",
    ):
        monkeypatch.setenv(name, str(tmp_path / "inherited-root-cache"))
    monkeypatch.setattr(tempfile, "tempdir", None)
    root = prepare_worker_cache()
    try:
        assert root.parent == Path("/tmp")
        expected_uid = 10000 if os.geteuid() == 0 else os.geteuid()
        for path in (root, *root.iterdir()):
            assert path.stat().st_uid == expected_uid
            assert path.stat().st_mode & 0o777 == 0o700
        assert Path(os.environ["TRITON_CACHE_DIR"]).parent == root
        assert Path(os.environ["TORCHINDUCTOR_CACHE_DIR"]).parent == root
        assert Path(os.environ["HF_HOME"]).parent == root
        assert Path(tempfile.gettempdir()) == root / "tmp"
        assert not (tmp_path / "inherited-root-cache").exists()
    finally:
        shutil.rmtree(root)
