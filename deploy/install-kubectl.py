"""Install a checksum-pinned Kubernetes client at image build time, never at runtime."""

import hashlib
import platform
import urllib.request
from pathlib import Path

# Official release checksums: https://dl.k8s.io/release/v1.35.9/bin/linux/{arch}/kubectl.sha256
# Matches the existing AWS cluster's 1.35 minor; doctor checks the actual server skew.
VERSION = "v1.35.9"
CHECKSUMS = {
    "amd64": "3cfeaf80be482b435b0aa214aff6e0b2c312ee23c0ff20810c75517b6004c6eb",
    "arm64": "39c98bca82875d9a9ddfb6f3c5ab17c3f78ea0801230683e538a67d5c053308d",
}


def install():
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    target = Path("/usr/local/bin/kubectl")
    temporary = target.with_suffix(".download")
    try:
        digest = hashlib.sha256()
        with (
            urllib.request.urlopen(
                f"https://dl.k8s.io/release/{VERSION}/bin/linux/{arch}/kubectl", timeout=60
            ) as response,
            temporary.open("xb") as file,
        ):
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                file.write(chunk)
        if digest.hexdigest() != CHECKSUMS[arch]:
            raise ValueError("Kubernetes client release checksum did not match")
        temporary.chmod(0o755)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    install()
