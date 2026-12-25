"""Exercise operator packaging without changing the test runner's own environment."""

import importlib.util
import py_compile
import shutil
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

import pytest

from deploy.compile_operator import compile_imports


def cache_path(source):
    return Path(importlib.util.cache_from_source(str(source)))


def test_staged_wheel_and_dependencies_use_separate_reproducible_layers(tmp_path):
    site = tmp_path.resolve() / "venv" / "site-packages"
    dependency = site / "example" / "__init__.py"
    dependency.parent.mkdir(parents=True)
    dependency.write_text("version = 1\n")
    target = site / "faraday_compute" / "health_probe.py"
    builds = []
    for name in ("one", "two"):
        root = tmp_path.resolve() / name
        release, cache = root / "release", root / "bytecode"
        staged = release / target.relative_to("/")
        staged.parent.mkdir(parents=True)
        staged.write_text("def check(): return 1\n")
        compile_imports(site, release, cache, [dependency, staged, dependency])
        app_file = cache_path(staged)
        lib_file = cache / cache_path(dependency).relative_to("/")
        assert set(root.rglob("*.pyc")) == {app_file, lib_file}
        assert not cache_path(dependency).exists()
        builds.append((app_file.read_bytes(), lib_file.read_bytes()))
    assert builds[0] == builds[1]

    # Install the overlay, then change only the source without changing its size.
    # The loader must see the change even though the build supplied bytecode.
    shutil.copytree(staged.parent, target.parent)
    loader = SourceFileLoader("health_probe", str(target))
    probe = ModuleType("health_probe")
    loader.exec_module(probe)
    assert probe.check.__code__.co_filename == str(target)
    assert probe.check() == 1
    assert builds[0][0][4:8] == (3).to_bytes(4, "little")
    target.write_text("def check(): return 2\n")
    loader.exec_module(probe)
    assert probe.check() == 2


def test_ignore_build_files_symlinks_and_non_python_modules(tmp_path):
    root = tmp_path.resolve()
    site, release, cache = root / "site", root / "release", root / "cache"
    site.mkdir()
    outside = root / "elsewhere.py"
    outside.write_text("invalid syntax")
    link = site / "link.py"
    link.symlink_to(outside)
    other = site / "extension.so"
    other.write_bytes(b"not Python")
    compile_imports(site, release, cache, [outside, link, other, site / "missing.py"])
    assert not list(root.rglob("*.pyc"))


def test_invalid_startup_source_stops_build(tmp_path):
    root = tmp_path.resolve()
    site = root / "site"
    site.mkdir()
    broken = site / "broken.py"
    broken.write_text("invalid syntax")
    with pytest.raises(py_compile.PyCompileError, match="SyntaxError"):
        compile_imports(site, root / "release", root / "cache", [broken])
