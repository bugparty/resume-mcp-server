"""scripts/migrate_yaml_to_xml.py: report first, convert only what is safe."""

from __future__ import annotations

import datetime
import importlib.util
import os
from pathlib import Path

import pytest

from resume_platform import vector_search
from resume_platform.infrastructure.filesystem import get_resume_fs
from resume_platform.paths import PROJECT_ROOT
from resume_platform.resume import repository

LEGACY = Path(__file__).parent / "fixtures" / "legacy_yaml"
NAMES = ("resume", "resume_tesla_ml_performance_intern")
SUMMER = """metadata: {first_name: A, last_name: B}
sections:
- type: experience
  id: experience
  title: Work
  entries:
  - {title: Intern, organization: Acme, period: Summer 2021}
"""


@pytest.fixture(scope="module")
def migrate():
    path = PROJECT_ROOT / "scripts" / "migrate_yaml_to_xml.py"
    spec = importlib.util.spec_from_file_location("migrate_yaml_to_xml", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def legacy_storage():
    """Storage as the old server left it: YAML versions only."""
    resume_fs = get_resume_fs()
    for name in NAMES:
        resume_fs.remove(f"{name}.xml")
        resume_fs.writebytes(f"{name}.yaml", (LEGACY / f"{name}.yaml").read_bytes())
    return resume_fs


def today() -> str:
    return datetime.datetime.now(datetime.UTC).date().isoformat()


def test_dry_run_writes_nothing(migrate, legacy_storage, capsys) -> None:
    before = sorted(legacy_storage.walk.files())

    assert migrate.main([]) == 0

    report = capsys.readouterr().out
    for name in NAMES:
        assert f"{name}: ok" in report
    assert "--apply" in report
    assert sorted(legacy_storage.walk.files()) == before


def test_apply_converts_and_archives(migrate, legacy_storage, capsys) -> None:
    originals = {n: legacy_storage.readbytes(f"{n}.yaml") for n in NAMES}

    assert migrate.main(["--apply"]) == 0

    assert repository.list_versions() == sorted(NAMES)
    assert repository.pending_yaml() == []
    for name in NAMES:
        assert repository.load_model(name).header.first_name
        archived = f"archive/yaml-{today()}/{name}.yaml"
        assert legacy_storage.readbytes(archived) == originals[name]
    assert vector_search.get_index_status()["stale"] is True

    capsys.readouterr()
    assert migrate.main(["--apply"]) == 0
    assert "already migrated" in capsys.readouterr().out


def test_existing_xml_is_never_overwritten(migrate, legacy_storage, capsys) -> None:
    legacy_storage.writetext("resume.xml", "<hand-written/>")

    assert migrate.main(["--apply", "--only", "resume"]) == 1

    report = capsys.readouterr().out
    assert "resume: skipped" in report and "already migrated" in report
    assert legacy_storage.readtext("resume.xml") == "<hand-written/>"
    assert legacy_storage.exists("resume.yaml")


def test_only_limits_the_run(migrate, legacy_storage) -> None:
    assert migrate.main(["--apply", "--only", "resume"]) == 0
    assert repository.list_versions() == ["resume"]
    assert repository.pending_yaml() == [f"{NAMES[1]}.yaml"]


def test_only_unknown_version_fails(migrate, capsys) -> None:
    assert migrate.main(["--only", "nope"]) == 1
    assert "nope" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name,content,reason",
    [
        ("summer", SUMMER.encode(), "Summer 2021"),
        ("garbled", b"metadata: [", "YAML"),
        ("binary", b"metadata: \x80", "YAML"),
        ("my resume", SUMMER.encode(), "Invalid version name"),
    ],
)
def test_blocked_version_is_left_alone(
    migrate, legacy_storage, capsys, name, content, reason
) -> None:
    legacy_storage.writebytes(f"{name}.yaml", content)

    assert migrate.main(["--apply"]) == 1

    report = capsys.readouterr().out
    assert f"{name}: blocked" in report
    assert reason in report
    assert legacy_storage.readbytes(f"{name}.yaml") == content
    assert not legacy_storage.exists(f"{name}.xml")
    assert repository.list_versions() == sorted(NAMES), "the others are applied"


def test_text_loss_blocks(migrate, legacy_storage, capsys, monkeypatch) -> None:
    real = migrate.legacy_import.convert

    def lossy(legacy, version_name):
        result = real(legacy, version_name)
        bullet = result.root.find(".//bullet")
        bullet.getparent().remove(bullet)
        return result

    monkeypatch.setattr(migrate.legacy_import, "convert", lossy)

    assert migrate.main(["--apply"]) == 1

    report = capsys.readouterr().out
    assert "resume: blocked" in report and "text would be lost" in report
    assert repository.list_versions() == []
    assert len(repository.pending_yaml()) == 2


def test_nested_yaml_is_reported(migrate, legacy_storage, capsys) -> None:
    for name in NAMES:
        legacy_storage.remove(f"{name}.yaml")
    legacy_storage.makedirs("old", recreate=True)
    legacy_storage.writetext("old/deep.yaml", SUMMER)

    assert migrate.main([]) == 1
    assert "deep.yaml: blocked" in capsys.readouterr().out


def test_storage_address_hides_credentials(migrate) -> None:
    assert migrate.redact("s3://key:sec/ret@bucket/prefix") == "s3://***@bucket/prefix"
    assert migrate.redact("/data/resumes") == "/data/resumes"


def test_names_that_are_not_canonical_are_blocked(
    migrate, legacy_storage, capsys
) -> None:
    # The name would be trimmed to "padded", so the XML and the archived YAML
    # would no longer belong together.
    content = (LEGACY / "resume.yaml").read_bytes()
    legacy_storage.writebytes(" padded.yaml", content)

    assert migrate.main(["--apply"]) == 1

    assert "not a canonical version name" in capsys.readouterr().out
    assert legacy_storage.readbytes(" padded.yaml") == content
    assert not legacy_storage.exists("padded.xml")
    assert not legacy_storage.exists("padded.yaml")


def test_the_servers_env_file_is_read(migrate, tmp_path, monkeypatch) -> None:
    (tmp_path / ".env").write_text("MIGRATE_ENV_PROBE=from-env-file\n")
    monkeypatch.setattr(migrate, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("MIGRATE_ENV_PROBE", "unset")
    monkeypatch.delenv("MIGRATE_ENV_PROBE")

    migrate.main([])

    assert os.environ.get("MIGRATE_ENV_PROBE") == "from-env-file"
    monkeypatch.delenv("MIGRATE_ENV_PROBE")


def test_exported_variables_win_over_the_env_file(
    migrate, tmp_path, monkeypatch
) -> None:
    (tmp_path / ".env").write_text("MIGRATE_ENV_PROBE=from-env-file\n")
    monkeypatch.setattr(migrate, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("MIGRATE_ENV_PROBE", "exported")

    migrate.main([])

    assert os.environ["MIGRATE_ENV_PROBE"] == "exported"
