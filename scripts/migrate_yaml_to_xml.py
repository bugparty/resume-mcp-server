"""Convert the stored YAML resume versions to XML.

    uv run python scripts/migrate_yaml_to_xml.py              # report only
    uv run python scripts/migrate_yaml_to_xml.py --apply      # convert
    uv run python scripts/migrate_yaml_to_xml.py --only NAME  # one version

The storage is the one the server uses (RESUME_DATA_DIR / RESUME_FS_URL). A
version is converted only if nothing in it would be lost; --apply writes the
XML and moves the YAML to archive/yaml-<date>/. Nothing is deleted and an
existing XML version is never overwritten. Exits 1 if any YAML version is
blocked or left beside its XML, since the server would refuse to start.
"""

from __future__ import annotations

import argparse
import datetime

import yaml
from dotenv import load_dotenv
from lxml import etree

from resume_platform import legacy_import, vector_search
from resume_platform.infrastructure.bootstrap import bootstrap
from resume_platform.paths import PROJECT_ROOT
from resume_platform.resume import repository


def redact(url: str) -> str:
    """A storage URL without its credentials."""
    scheme, separator, rest = url.partition("://")
    _, at, location = rest.rpartition("@")
    return f"{scheme}{separator}***@{location}" if at else url


def _check(name: str, data: bytes) -> tuple[etree._Element | None, list[str]]:
    """The converted document and notes, or ``None`` and what stands in the way."""
    try:
        repository.validate_version_name(name)
        legacy = yaml.safe_load(data)
    except yaml.YAMLError as exc:
        return None, [f"not readable as YAML: {exc}"]
    except ValueError as exc:  # a bad name, or bytes that are not text
        return None, [f"not readable as a YAML version: {exc}"]
    result = legacy_import.convert(legacy, name)
    if result.root is None:
        return None, [*result.problems, *result.notes]
    missing = legacy_import.missing_text(legacy, result.root)
    if missing:
        return None, [f"text would be lost: {text!r}" for text in missing]
    return result.root, result.notes


def _report(name: str, status: str, details: list[str]) -> None:
    print(f"{name}: {status}")
    for detail in details:
        print(f"    {detail}")


def _migrate(
    name: str, data: bytes, apply: bool, date: str, existing: set[str]
) -> bool:
    """Report on one version, converting it if asked. False if its YAML stays
    in the way of the server."""
    try:
        canonical = repository.validate_version_name(name)
    except ValueError:
        canonical = name  # _check reports why it is not valid
    if canonical != name:
        reason = f"{name!r} is not a canonical version name; rename it {canonical!r}"
        _report(name, "blocked", [reason])
        return False
    if name in existing:
        note = f"{name}.xml already migrated; {name}.yaml was left where it is"
        _report(name, "skipped", [note, "compare them and move one away by hand"])
        return False
    root, details = _check(name, data)
    if root is None:
        _report(name, "blocked", details)
        return False
    _report(name, "ok", details)
    if apply:
        repository.save_document(name, root)
        repository.archive_legacy(name, date)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--apply", action="store_true", help="write the XML")
    parser.add_argument("--only", metavar="NAME", help="migrate a single version")
    args = parser.parse_args(argv)

    # The same configuration the server starts with.
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    settings = bootstrap()
    print(f"Resume storage: {redact(settings.resume_fs_url)}")
    legacy = repository.legacy_files()
    # Anything else the server would still refuse to start on.
    nested = [
        filename
        for filename in repository.pending_yaml()
        if filename.removesuffix(repository.LEGACY_SUFFIX) not in legacy
    ]
    if args.only:
        if args.only not in legacy:
            print(f"No YAML version named '{args.only}' in this storage.")
            return 1
        legacy, nested = {args.only: legacy[args.only]}, []
    if not legacy and not nested:
        print("No YAML versions left; everything is already migrated.")
        return 0

    date = datetime.datetime.now(datetime.UTC).date().isoformat()
    existing = set(repository.list_versions())  # one listing, not one per version
    results = [
        _migrate(name, data, args.apply, date, existing)
        for name, data in legacy.items()
    ]
    for filename in nested:
        reason = "not at the top level of the storage; move it there first"
        _report(filename, "blocked", [reason])
    if args.apply:
        vector_search.mark_index_stale("migrated_to_xml")
    else:
        print("Report only; nothing was written. Use --apply to convert.")
    return 0 if all(results) and not nested else 1


if __name__ == "__main__":
    raise SystemExit(main())
