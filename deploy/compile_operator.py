"""Build checked bytecode for Studio's startup imports, without starting a server."""

from __future__ import annotations

import importlib
import importlib.util
import py_compile
import sys
import sysconfig
from collections.abc import Iterable
from pathlib import Path


def compile_imports(site: Path, release: Path, cache: Path, sources: Iterable[Path]) -> None:
    """Keep application code in the release and library caches in a reusable layer."""
    overlay = release / site.relative_to("/")
    for path in sorted(set(sources)):
        if path.suffix != ".py" or not path.is_file() or path.resolve() != path:
            continue
        if path.is_relative_to(overlay / "faraday_compute"):
            runtime = site / path.relative_to(overlay)
            root = release
        elif path.is_relative_to(site):
            runtime = path
            root = cache
        else:
            continue  # Leave the interpreter, build tools and standard library alone.
        target = Path(importlib.util.cache_from_source(str(runtime)))
        py_compile.compile(
            str(path),
            cfile=str(root / target.relative_to("/")),
            dfile=str(runtime),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
        )


def build(release: Path, cache: Path) -> None:
    site = Path(sysconfig.get_path("purelib")).resolve()
    overlay = release / site.relative_to("/")
    sys.path.insert(0, str(overlay))
    # Only import modules. No Settings, app factory, database or workspace needed.
    for name in ("cli", "api", "health_probe"):
        module = importlib.import_module(f"faraday_compute.{name}")
        if not Path(module.__file__).is_relative_to(overlay):
            raise RuntimeError(f"{name} did not load from the staged wheel")
    sources = [
        Path(m.__file__) for m in tuple(sys.modules.values()) if getattr(m, "__file__", None)
    ]
    compile_imports(site, release, cache, sources)


if __name__ == "__main__":
    # Catch accidental connection attempts during discovery, including libraries
    # that swallow network errors. Only the standalone build process gets the hook.
    attempts = []

    def block_network(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            attempts.append(event)
            raise RuntimeError("Unexpected network access during operator compilation")

    sys.addaudithook(block_network)
    build(Path("/release"), Path("/bytecode"))
    if attempts:
        raise RuntimeError("Operator startup imports attempted network access")
