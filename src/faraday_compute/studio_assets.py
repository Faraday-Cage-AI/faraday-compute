"""Version bundled assets by content so upgrades cannot retain old browser code."""

import hashlib
import re
from pathlib import Path

from starlette.responses import HTMLResponse
from starlette.staticfiles import StaticFiles


class StudioFiles(StaticFiles):
    def __init__(self, directory: Path):
        super().__init__(directory=directory, html=True)
        versions = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            for path in directory.iterdir()
            if path.is_file() and path.suffix in {".js", ".css", ".svg"}
        }

        def versioned(match):
            attribute, name = match.groups()
            if name not in versions:
                return match.group(0)
            return f'{attribute}="./{name}?v={versions[name]}"'

        self.pages = {
            name: re.sub(
                r'(src|href)="\./([a-zA-Z0-9_.-]+)(?:\?v=[^"\s]*)?"',
                versioned,
                (directory / name).read_text(),
            )
            for name in ("index.html", "chat.html")
            if (directory / name).is_file() and not (directory / name).is_symlink()
        }

    async def get_response(self, path, scope):
        page = "index.html" if path in {".", ""} else path
        if scope["method"] in {"GET", "HEAD"} and page in self.pages:
            # An unchanged index file can point to changed assets. Do not use its
            # file timestamp/size ETag to decide whether the generated HTML changed.
            return HTMLResponse(self.pages[page], headers={"Cache-Control": "no-cache"})
        return await super().get_response(path, scope)
