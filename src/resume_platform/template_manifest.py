"""What each template prints: layouts, fields, options and default headings."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from .paths import TEMPLATES_DIR

MANIFEST_NAME = "manifest.json"


@dataclass(frozen=True)
class Manifest:
    name: str
    #: section type -> layout name
    layouts: Mapping[str, str]
    #: section type -> record fields (or child elements) the template prints
    printed: Mapping[str, frozenset[str]]
    header_fields: frozenset[str]
    #: option name -> default value
    options: Mapping[str, str]
    #: "en" / "zh" -> heading key -> text
    headings: Mapping[str, Mapping[str, str]]

    def headings_for(self, lang: str) -> Mapping[str, str]:
        return self.headings.get(lang.split("-")[0], self.headings["en"])


def names() -> list[str]:
    return sorted(path.parent.name for path in TEMPLATES_DIR.glob(f"*/{MANIFEST_NAME}"))


def load(name: str) -> Manifest:
    known = names()
    if name not in known:
        raise ValueError(f"Unknown template '{name}'. Available: {', '.join(known)}")
    data = json.loads((TEMPLATES_DIR / name / MANIFEST_NAME).read_text("utf-8"))
    return Manifest(
        name=name,
        layouts=data["layouts"],
        printed={key: frozenset(value) for key, value in data["printed"].items()},
        header_fields=frozenset(data["header_fields"]),
        options=data["options"],
        headings=data["headings"],
    )
