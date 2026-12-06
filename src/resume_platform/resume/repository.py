"""Persistence for resume versions.

A *version* is one ``<version_name>.xml`` document in the resume filesystem.
This module is the only place that knows about that file layout; everything
else works with version names, XML trees and the data model.
"""

from __future__ import annotations

import contextlib
import copy
import datetime
import logging
import re
import threading

from fs.errors import DirectoryExpected, FSError, ResourceNotFound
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
OUTPUT_DIR = "output"  # exports; the default output filesystem lives here
MIGRATION_SCRIPT = "scripts/migrate_yaml_to_xml.py"
_VERSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class ResumeNotFoundError(FileNotFoundError):
    """The requested resume version does not exist."""


def version_lock(version_name: str) -> threading.Lock:
    """Held while a version is read and then changed, so changes take turns."""
    with _locks_guard:
        return _locks.setdefault(version_name, threading.Lock())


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
    """Names of matching files anywhere in the storage, leaving out the
    migration archive and the exports.

    Directories are listed one by one: S3 has no entry for a prefix without a
    marker object, which makes ``walk`` fail on it.
    """
    found: list[str] = []

    def visit(directory: str) -> None:
        for name in get_resume_fs().listdir(directory):
            path = name if directory == "." else f"{directory}/{name}"
            if name.endswith(suffix):
                found.append(name)
            elif name == ARCHIVE_DIR or (directory == "." and name == OUTPUT_DIR):
                continue
            elif "." in name:
                continue  # has a file extension; each probe is a request on S3
            else:
                # Not a directory: a file of another kind.
                with contextlib.suppress(DirectoryExpected, ResourceNotFound):
                    visit(path)

    visit(".")
    return found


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
    return sorted({*_top_level(LEGACY_SUFFIX), *_nested(LEGACY_SUFFIX)})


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


def _parse(data: bytes, source: str) -> etree._Element:
    try:
        return document.parse(data, repair=document.sync_order)
    except document.DocumentError as exc:
        raise ValueError(f"{source} is not a valid resume: {exc}") from exc


def load_document(version_name: str) -> etree._Element:
    """The validated XML of a version, with ``layout/order`` made complete."""
    return _parse(read_bytes(version_name), _filename(version_name))


def load_snapshot(version_name: str) -> tuple[etree._Element, str]:
    """A version and the revision of exactly the bytes it was read from."""
    data = read_bytes(version_name)
    return _parse(data, _filename(version_name)), document.revision(data)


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
