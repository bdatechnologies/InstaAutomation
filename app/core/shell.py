"""The app's page with its loading shapes already in it: a slow connection shows them at once.

The build writes one page per look (frontend/shell.ts) and a list of which address has which.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from app.core.guards import own_scripts


@dataclass(frozen=True)
class Shell:
    page: Path
    scripts: str = ""  # what app_csp needs to let the page's own script run


class Shells:
    def __init__(self, static_root: Path) -> None:
        self.plain = Shell(static_root / "index.html")
        folder = static_root / "shell"
        looks = folder / "looks.json"
        self.places: dict[str, Shell] = {}
        if looks.is_file():
            for place, look in json.loads(looks.read_text("utf-8")).items():
                page = folder / f"{look}.html"
                self.places[place] = Shell(page, own_scripts(page.read_text("utf-8")))

    def at(self, path: str) -> Shell:
        """The page for this address. As lookOf in frontend/src/shapes.ts."""
        first, _, rest = path.strip("/").partition("/")
        # Signing in looks nothing like the loading shapes: it gets the plain page.
        if first in ("", "set-password"):
            return self.plain
        second = rest.partition("/")[0]
        for place in (f"{first}/{second}", f"{first}/*" if second else first, first, "*"):
            if place in self.places:
                return self.places[place]
        return self.plain
