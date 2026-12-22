"""Install a checksum-pinned Kubernetes client at image build time, never at runtime."""

import hashlib
import platform
import time
import urllib.request
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError

# Official release checksums: https://dl.k8s.io/release/v1.35.9/bin/linux/{arch}/kubectl.sha256
# Matches the existing AWS cluster's 1.35 minor; doctor checks the actual server skew.
VERSION = "v1.35.9"
CHECKSUMS = {
    "amd64": "3cfeaf80be482b435b0aa214aff6e0b2c312ee23c0ff20810c75517b6004c6eb",
    "arm64": "39c98bca82875d9a9ddfb6f3c5ab17c3f78ea0801230683e538a67d5c053308d",
}


def _download(arch, target):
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


def install(target=Path("/usr/local/bin/kubectl")):
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    for attempt in range(3):
        try:
            return _download(arch, target)
        except (URLError, ConnectionError, TimeoutError, IncompleteRead) as exc:
            # The official host can reset a connection during a build. Retry
            # the same release from byte zero. Never retry a failed checksum.
            if isinstance(exc, HTTPError):
                exc.close()
                if exc.code not in (408, 429, 500, 502, 503, 504):
                    raise
            elif isinstance(exc, URLError) and not isinstance(
                exc.reason, (ConnectionError, TimeoutError)
            ):
                raise
            if attempt == 2:
                raise
            time.sleep(2**attempt)


if __name__ == "__main__":
    install()
