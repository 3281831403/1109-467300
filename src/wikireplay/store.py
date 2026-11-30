"""Local copy of the archived wiki: pages, template versions, renames."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TemplateSource:
    title: str
    version: str
    text: str


class WikiStore:
    def __init__(self, root):
        self.root = Path(root)
        self.renames = json.loads(
            (self.root / "renames.json").read_text(encoding="utf-8")
        )
        data = json.loads(
            (self.root / "publications.json").read_text(encoding="utf-8")
        )
        self.publications = data["publications"]

    def resolve(self, name):
        name = str(name).strip()
        seen = set()
        while name in self.renames and name not in seen:
            seen.add(name)
            name = self.renames[name]
        return name

    def has_template(self, title):
        return (self.root / "templates" / title).is_dir()

    def has_page(self, title):
        return (self.root / "pages" / f"{title}.wiki").is_file()

    def versions(self, title):
        tdir = self.root / "templates" / title
        found = [p.stem for p in tdir.glob("v*.wiki")]
        return sorted(found, key=lambda v: int(v[1:]))

    def latest_version(self, title):
        return self.versions(title)[-1]

    def get_template(self, title, version=None):
        version = version or self.latest_version(title)
        path = self.root / "templates" / title / f"{version}.wiki"
        return TemplateSource(title, version, path.read_text(encoding="utf-8"))

    def get_page(self, title):
        path = self.root / "pages" / f"{title}.wiki"
        return path.read_text(encoding="utf-8")
