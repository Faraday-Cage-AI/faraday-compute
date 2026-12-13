"""Require the built Studio before packaging a release.

The SvelteKit build in ``src/faraday_compute/studio`` is gitignored, so standard
sdist and wheel builds must find it on disk. Editable installs serve from the
source tree and skip the check.
"""

from __future__ import annotations

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

STUDIO_ENTRY = Path("src/faraday_compute/studio/200.html")


class StudioBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        if self.target_name == "wheel" and version == "editable":
            return
        if not (Path(self.root) / STUDIO_ENTRY).is_file():
            raise RuntimeError(
                f"{STUDIO_ENTRY} is missing, so this package would ship without Faraday "
                "Studio. Run `make studio` (or `npm ci --prefix packages/studio "
                "--ignore-scripts && npm run build --prefix packages/studio`) and build again."
            )
