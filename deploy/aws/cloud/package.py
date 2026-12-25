"""Create a reproducible, credential-free release artifact on a GitHub-hosted runner."""

import sys
import zipfile
from pathlib import Path


def package(ui, output):
    root = Path(__file__).parent
    if not (ui / "200.html").is_file() or not (ui / "_app/immutable").is_dir():
        raise ValueError("Build Studio first")
    with zipfile.ZipFile(output, "x") as archive:
        for directory, paths, prefix in [
            (root, root.glob("*.py"), "cloud/"),
            (
                root.parents[1] / "qualification",
                [
                    root.parents[1] / "qualification" / name
                    for name in (
                        "gpu.py",
                        "verify.py",
                        "modal_job.py",
                        "shade_node.py",
                        "worker_proof.py",
                    )
                ],
                "deploy/qualification/",
            ),
            (
                root.parents[2] / "src/faraday_compute",
                [root.parents[2] / "src/faraday_compute/worker_egress.py"],
                "deploy/qualification/",
            ),
            (ui, ui.rglob("*"), "cloud/static/"),
        ]:
            for path in sorted(paths):
                if path.is_symlink():
                    raise ValueError("No symlinks")
                if (
                    not path.is_file()
                    or path.suffix in (".map", ".pyc")
                    or path.name == "package.py"
                ):
                    continue
                member = zipfile.ZipInfo(prefix + path.relative_to(directory).as_posix())
                member.external_attr = 0o100644 << 16
                archive.writestr(member, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


if __name__ == "__main__":
    package(Path(sys.argv[1]), Path(sys.argv[2]))
