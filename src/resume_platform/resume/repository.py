"""Persistence for resume versions.

A *version* is one ``<version_name>.xml`` document in the resume filesystem.
This module is the only place that knows about that file layout; everything
else works with version names, XML trees and the data model.
"""

from __future__ import annotations

import copy
import datetime
import logging
import re
from pathlib import PurePosixPath

import rapidfuzz
from fs.errors import FSError
from lxml import etree

from resume_platform.infrastructure.filesystem import get_resume_fs
from resume_platform.paths import RESUME_TEMPLATE_PATH

from . import document
from .model import Resume, from_xml

logger = logging.getLogger(__name__)

BASE_VERSION = "resume"
SUFFIX = ".xml"
LEGACY_SUFFIX = ".yaml"
ARCHIVE_DIR = "archive"
MIGRATION_SCRIPT = "scripts/migrate_yaml_to_xml.py"
_VERSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")


class ResumeNotFoundError(FileNotFoundError):
    """The requested resume version does not exist."""


class SectionNotFoundError(KeyError):
    """The requested section id does not exist in a resume version."""

    def __str__(self) -> str:  # KeyError would repr() the message
        return str(self.args[0]) if self.args else ""


def validate_version_name(version_name: str) -> str:
    """Return the normalised version name or raise ``ValueError``.

    Names are file stems: no path separators and no file extension.
    """
    name = (version_name or "").strip()
    if not name:
        raise ValueError("Version name cannot be empty.")
    for suffix in (SUFFIX, LEGACY_SUFFIX):
        if name.endswith(suffix):
            raise ValueError(
                f"Version name '{name}' must not include the {suffix} extension; "
                f"use '{name.removesuffix(suffix)}'."
            )
    if not _VERSION_NAME_RE.match(name):
        raise ValueError(
            f"Invalid version name '{name}'. Use letters, digits, '_', '-' or '.'."
        )
    return name


def _filename(version_name: str) -> str:
    return f"{validate_version_name(version_name)}{SUFFIX}"


def version_exists(version_name: str) -> bool:
    return get_resume_fs().exists(_filename(version_name))


def _top_level(suffix: str) -> list[str]:
    return [name for name in get_resume_fs().listdir(".") if name.endswith(suffix)]


def _nested(suffix: str) -> list[str]:
    """File names below the top level, leaving out the migration archive."""
    return [
        PurePosixPath(path).name
        for path in get_resume_fs().walk.files(filter=[f"*{suffix}"])
        if ARCHIVE_DIR not in PurePosixPath(path).parts
    ]


def list_versions() -> list[str]:
    """Return the sorted names of all stored resume versions."""
    try:
        try:
            names = _top_level(SUFFIX)
        except FSError:
            names = []
        # Some S3 layouts expose objects only under nested prefixes.
        if not names:
            names = _nested(SUFFIX)
    except FSError as exc:
        logger.warning("Could not list resume versions: %s", exc)
        return []
    return sorted({name.removesuffix(SUFFIX) for name in names})


def pending_yaml() -> list[str]:
    """Legacy YAML versions that have not been migrated."""
    names = _top_level(LEGACY_SUFFIX)
    if not names and not _top_level(SUFFIX):
        names = _nested(LEGACY_SUFFIX)
    return sorted(set(names))


def require_migrated() -> None:
    """Refuse to work with storage that still holds legacy versions."""
    names = pending_yaml()
    if names:
        raise RuntimeError(
            f"Resume storage still holds unmigrated YAML versions: "
            f"{', '.join(names)}. Run {MIGRATION_SCRIPT} first."
        )


def legacy_files() -> dict[str, bytes]:
    """The unmigrated YAML versions at the top level: name -> file content."""
    resume_fs = get_resume_fs()
    return {
        filename.removesuffix(LEGACY_SUFFIX): resume_fs.readbytes(filename)
        for filename in sorted(_top_level(LEGACY_SUFFIX))
    }


def archive_legacy(version_name: str, date: str) -> None:
    """Move a migrated YAML version aside. It is never deleted or replaced."""
    filename = f"{validate_version_name(version_name)}{LEGACY_SUFFIX}"
    directory = f"{ARCHIVE_DIR}/yaml-{date}"
    resume_fs = get_resume_fs()
    resume_fs.makedirs(directory, recreate=True)
    resume_fs.move(filename, f"{directory}/{filename}")


def read_bytes(version_name: str) -> bytes:
    filename = _filename(version_name)
    resume_fs = get_resume_fs()
    if not resume_fs.exists(filename):
        raise ResumeNotFoundError(f"Resume version not found: {version_name}")
    return resume_fs.readbytes(filename)


def revision_of(version_name: str) -> str:
    return document.revision(read_bytes(version_name))


def _parse(data: bytes, source: str) -> etree._Element:
    try:
        return document.parse(data, repair=document.sync_order)
    except document.DocumentError as exc:
        raise ValueError(f"{source} is not a valid resume: {exc}") from exc


def load_document(version_name: str) -> etree._Element:
    """The validated XML of a version, with ``layout/order`` made complete."""
    return _parse(read_bytes(version_name), _filename(version_name))


def load_model(version_name: str) -> Resume:
    return from_xml(load_document(version_name))


def load_template() -> etree._Element:
    """The standard template new versions are created from."""
    return _parse(RESUME_TEMPLATE_PATH.read_bytes(), RESUME_TEMPLATE_PATH.name)


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _set_meta(meta: etree._Element, tag: str, value: str, index: int) -> None:
    element = meta.find(tag)
    if element is None:
        element = etree.Element(tag)
        meta.insert(index, element)
    element.text = value


def _write(version_name: str, root: etree._Element, now: str) -> str:
    clone = copy.deepcopy(root)
    meta = clone.find("meta")
    if meta is None:
        meta = etree.Element("meta")
        clone.insert(0, meta)
    _set_meta(meta, "modified", now, 0 if meta.find("created") is None else 1)
    document.arrange(clone)
    data = document.serialize(clone, declaration=True).encode("utf-8")
    document.parse(data)  # what is stored is exactly what was validated
    get_resume_fs().writebytes(_filename(version_name), data)
    return document.revision(data)


def save_document(version_name: str, root: etree._Element) -> str:
    """Validate and store a version, stamping ``meta/modified``.

    Returns the new revision. ``root`` itself is not changed.
    """
    return _write(version_name, root, _now())


def save_new(version_name: str, root: etree._Element) -> str:
    """Store ``root`` as a new version: its meta starts over."""
    now = _now()
    clone = copy.deepcopy(root)
    for meta in clone.findall("meta"):
        clone.remove(meta)
    meta = etree.Element("meta")
    etree.SubElement(meta, "created").text = now
    clone.insert(0, meta)
    return _write(version_name, clone, now)


def delete_resume(version_name: str) -> None:
    filename = _filename(version_name)
    resume_fs = get_resume_fs()
    if not resume_fs.exists(filename):
        raise ResumeNotFoundError(f"Resume version not found: {version_name}")
    resume_fs.remove(filename)


def section_ids(root: etree._Element) -> list[str]:
    return [section.get("id") for section in document.sections(root)]


def find_section(
    root: etree._Element, section_id: str, *, version_name: str = ""
) -> etree._Element:
    """Return the section element (by reference) or raise with a suggestion."""
    for section in document.sections(root):
        if section.get("id") == section_id:
            return section

    available = section_ids(root)
    where = f" in version '{version_name}'" if version_name else ""
    message = f"Section '{section_id}' not found{where}."
    match = rapidfuzz.process.extractOne(section_id, available) if available else None
    if match:
        message += f" Did you mean '{match[0]}'?"
    message += f" Available section ids: header, {', '.join(available)}"
    raise SectionNotFoundError(message)
