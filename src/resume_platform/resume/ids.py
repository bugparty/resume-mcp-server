"""Two-character ids for records.

An id is derived once from a record's type and key fields, so the same job has
the same id in every version, and is never recomputed afterwards.
"""

from __future__ import annotations

import hashlib
import string

from lxml import etree

from .document import sections

RECORD_TAGS = frozenset({"entry", "cert", "award", "publication"})
#: section type -> the record fields its id is derived from
KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "experience": ("position", "company"),
    "volunteering": ("position", "organization"),
    "projects": ("name",),
    "education": ("degree", "institution"),
    "certifications": ("name", "issuer"),
    "awards": ("title", "awarder"),
    "publications": ("name",),
    "entries": ("title", "organization"),
}
_FIRST = string.ascii_lowercase
_SECOND = string.ascii_lowercase + string.digits
ID_SPACE = len(_FIRST) * len(_SECOND)


def derive(section_type: str, key: str, taken: set[str]) -> str:
    """The id for a record with ``key``, skipping ids already ``taken``."""
    digest = hashlib.sha256(f"{section_type}\0{key}".encode()).hexdigest()
    start = int(digest, 16) % ID_SPACE
    for step in range(ID_SPACE):
        first, second = divmod((start + step) % ID_SPACE, len(_SECOND))
        candidate = _FIRST[first] + _SECOND[second]
        if candidate not in taken:
            return candidate
    raise ValueError(f"All {ID_SPACE} record ids of this section are taken")


def _key(section_type: str, record: etree._Element) -> str:
    parts = []
    for name in KEY_FIELDS.get(section_type, ()):
        element = record.find(name)
        text = "" if element is None else "".join(element.itertext())
        parts.append(" ".join(text.split()))
    return "\0".join(parts)


def assign_missing(root: etree._Element) -> list[str]:
    """Give every record without an id one; return the paths of those records."""
    assigned = []
    for section in sections(root):
        records = [child for child in section if child.tag in RECORD_TAGS]
        taken = {record.get("id") for record in records if record.get("id")}
        for record in records:
            if record.get("id") is not None:
                continue
            new_id = derive(section.tag, _key(section.tag, record), taken)
            taken.add(new_id)
            record.set("id", new_id)
            assigned.append(f"{section.get('id')}/{record.tag}[@id='{new_id}']")
    return assigned
