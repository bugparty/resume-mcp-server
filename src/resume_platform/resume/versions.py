"""Creating, copying, describing and deleting resume versions."""

from __future__ import annotations

from .repository import (
    BASE_VERSION,
    delete_resume,
    list_versions,
    load_document,
    load_template,
    save_new,
    validate_version_name,
    version_exists,
    version_lock,
)

DESCRIBED_FIELDS = ("company", "role", "status", "modified")


def _require_absent(version_name: str) -> None:
    if version_exists(version_name):
        raise ValueError(
            f"Resume version '{version_name}' already exists. "
            "Delete it first or choose a different name."
        )


def describe_versions() -> list[dict[str, str | None]]:
    """Every version with what it was made for and when it last changed."""
    described = []
    for name in list_versions():
        try:
            root = load_document(name)
        except (ValueError, FileNotFoundError) as exc:
            # Listing is how a broken version gets noticed; it must not fail.
            described.append({"name": name, "invalid": str(exc)})
            continue
        meta = {field: root.findtext(f"meta/{field}") for field in DESCRIBED_FIELDS}
        described.append({"name": name, **meta})
    return described


def create_version(version_name: str) -> str:
    """Create a new version from the standard template."""
    version_name = validate_version_name(version_name)
    with version_lock(version_name):
        _require_absent(version_name)
        save_new(version_name, load_template())
    return f"Created resume version '{version_name}' from the standard template."


def copy_version(source_version: str, target_version: str) -> str:
    """Copy a version's content; the copy starts with a fresh meta."""
    source_version = validate_version_name(source_version)
    target_version = validate_version_name(target_version)
    if source_version == target_version:
        raise ValueError("Source and target version names must be different.")
    root = load_document(source_version)
    with version_lock(target_version):
        _require_absent(target_version)
        save_new(target_version, root)
    return f"Copied '{source_version}' to '{target_version}'."


def delete_version(version_name: str) -> str:
    version_name = validate_version_name(version_name)
    if version_name == BASE_VERSION:
        raise ValueError(
            f"Cannot delete the base resume version '{BASE_VERSION}'; "
            "it is the main template."
        )
    with version_lock(version_name):
        delete_resume(version_name)
    return f"Resume version '{version_name}' deleted."
