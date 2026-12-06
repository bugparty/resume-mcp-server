"""Storage of resume versions as validated, canonical XML."""

from __future__ import annotations

import re

import pytest
from fs import errors
from fs.errors import FSError

from resume_platform.infrastructure.filesystem import get_resume_fs
from resume_platform.resume import document, repository


class _FakeWalk:
    """S3 cannot be walked: a prefix without a marker object has no info."""

    def files(self, filter=None):
        raise errors.ResourceNotFound("/output")


class _FakeFS:
    """A storage given as its top-level names plus every nested file path."""

    walk = _FakeWalk()

    def __init__(self, top_level: list[str], recursive: list[str]) -> None:
        self._top_level = top_level
        self._paths = [path.strip("/") for path in recursive]

    def listdir(self, path: str):
        if path == ".":
            first = {p.split("/")[0] for p in self._paths if "/" in p}
            return sorted({*self._top_level, *first})
        prefix = path.strip("/") + "/"
        children = {
            p[len(prefix) :].split("/")[0] for p in self._paths if p.startswith(prefix)
        }
        if not children:
            raise errors.DirectoryExpected(path)  # a file, as S3 reports it
        return sorted(children)


class _FakeFSErrorFS(_FakeFS):
    def listdir(self, path: str):
        raise FSError("simulated listdir failure")


def test_list_versions_from_top_level(monkeypatch) -> None:
    fs = _FakeFS(top_level=["resume.xml", "foo.txt", "backend.xml"], recursive=[])
    monkeypatch.setattr(repository, "get_resume_fs", lambda: fs)
    assert repository.list_versions() == ["backend", "resume"]


def test_list_versions_falls_back_to_recursive_scan(monkeypatch) -> None:
    fs = _FakeFS(
        top_level=[],
        recursive=[
            "resumes/resume.xml",
            "/nested/platform.xml",
            "resumes/ignore.txt",
            "resumes/resume.xml",
        ],
    )
    monkeypatch.setattr(repository, "get_resume_fs", lambda: fs)
    assert repository.list_versions() == ["platform", "resume"]


def test_list_versions_survives_a_failing_listing(monkeypatch) -> None:
    fs = _FakeFSErrorFS(top_level=[], recursive=[])
    monkeypatch.setattr(repository, "get_resume_fs", lambda: fs)
    assert repository.list_versions() == []


def test_archived_yaml_does_not_count_as_pending(monkeypatch) -> None:
    archived = ["/archive/yaml-2026-12-05/resume.yaml"]
    for top, walked, pending in [
        (["archive"], archived, []),
        (["resume.xml", "archive"], archived, []),
        (["resume.xml", "b.yaml", "a.yaml"], [], ["a.yaml", "b.yaml"]),
        ([], ["/nested/old.yaml", *archived], ["old.yaml"]),
        (["resume.xml"], ["/nested/old.yaml", *archived], ["old.yaml"]),
        (["resume.xml", "a.yaml"], ["/a.yaml", "/x/b.yaml"], ["a.yaml", "b.yaml"]),
        (["resume.xml", "output"], ["/output/old.yaml", "/x/y/z.yaml"], ["z.yaml"]),
    ]:
        fs = _FakeFS(top_level=top, recursive=walked)
        monkeypatch.setattr(repository, "get_resume_fs", lambda fs=fs: fs)
        assert repository.pending_yaml() == pending, top


def test_nested_yaml_blocks_startup_beside_xml() -> None:
    get_resume_fs().makedirs("old", recreate=True)
    get_resume_fs().writetext("old/x.yaml", "metadata: {}\n")
    assert repository.list_versions(), "there are XML versions at the top level"
    assert repository.pending_yaml() == ["x.yaml"]
    with pytest.raises(RuntimeError, match="x.yaml"):
        repository.require_migrated()


def test_yaml_versions_block_startup() -> None:
    assert repository.pending_yaml() == []
    repository.require_migrated()
    get_resume_fs().writetext("x.yaml", "metadata: {}\n")
    assert repository.pending_yaml() == ["x.yaml"]
    with pytest.raises(RuntimeError) as caught:
        repository.require_migrated()
    assert "x.yaml" in str(caught.value)
    assert "scripts/migrate_yaml_to_xml.py" in str(caught.value)


def without_modified(data: bytes) -> bytes:
    return re.sub(rb"<modified>[^<]*</modified>", b"", data)


def test_round_trip_is_byte_stable() -> None:
    repository.save_document("resume", repository.load_document("resume"))
    first = repository.read_bytes("resume")
    revision = repository.save_document("resume", repository.load_document("resume"))
    second = repository.read_bytes("resume")
    assert without_modified(first) == without_modified(second)
    assert re.fullmatch(r"[0-9a-f]{12}", revision)
    assert (
        revision == repository.load_snapshot("resume")[1] == document.revision(second)
    )
    assert second.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n')


def test_save_stamps_modified_and_keeps_created() -> None:
    root = repository.load_document("resume")
    assert root.find("meta") is None
    repository.save_document("resume", root)
    meta = repository.load_document("resume").find("meta")
    assert meta.find("created") is None
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", meta.findtext("modified"))
    assert root.find("meta") is None, "the caller's tree is left alone"


def test_save_rejects_invalid_document() -> None:
    before = repository.read_bytes("resume")
    root = repository.load_document("resume")
    header = root.find("header")
    header.remove(header.find("first_name"))
    with pytest.raises(document.DocumentError, match="first_name"):
        repository.save_document("resume", root)
    assert repository.read_bytes("resume") == before


def test_order_is_normalised_on_load() -> None:
    fs = get_resume_fs()
    text = fs.readtext("resume.xml")
    text = text.replace('<ref id="education"/>', '<ref id="gone"/>')
    fs.writetext("resume.xml", text)
    root = repository.load_document("resume")
    order = [ref.get("id") for ref in root.iterfind("layout/order/ref")]
    assert order == ["summary", "skills", "experience", "education"]
    assert [s.get("id") for s in document.sections(root)] == order


def test_sections_are_written_in_order_sequence() -> None:
    root = repository.load_document("resume")
    order = root.find("layout/order")
    order.insert(0, order[-1])
    repository.save_document("resume", root)
    written = repository.load_document("resume")
    assert [s.get("id") for s in document.sections(written)][0] == "experience"


def test_load_model() -> None:
    assert repository.load_model("resume").header.first_name == "Test"


def test_load_missing_version_raises() -> None:
    with pytest.raises(repository.ResumeNotFoundError, match="nope"):
        repository.load_document("nope")


def test_load_rejects_an_invalid_stored_document() -> None:
    get_resume_fs().writetext("broken.xml", "<resume>")
    with pytest.raises(ValueError, match="broken.xml"):
        repository.load_document("broken")


@pytest.mark.parametrize(
    "name",
    ["", "  ", "resume.xml", "resume.yaml", "../etc/passwd", "a/b", ".hidden", "a b"],
)
def test_version_name_rules(name: str) -> None:
    with pytest.raises(ValueError):
        repository.validate_version_name(name)


@pytest.mark.parametrize("name", ["resume", "resume_google-swe", "v1.2"])
def test_valid_version_names(name: str) -> None:
    assert repository.validate_version_name(f" {name} ") == name


def test_section_ids() -> None:
    root = repository.load_document("resume")
    assert repository.section_ids(root)[:2] == ["summary", "education"]


def test_files_with_an_extension_are_not_probed_as_directories(monkeypatch) -> None:
    probed: list[str] = []

    class Counting(_FakeFS):
        def listdir(self, path: str):
            probed.append(path)
            return super().listdir(path)

    fs = Counting(top_level=["a.yaml", "README.md", "notes"], recursive=["/dir/b.yaml"])
    monkeypatch.setattr(repository, "get_resume_fs", lambda: fs)
    assert repository.pending_yaml() == ["a.yaml", "b.yaml"]
    assert "README.md" not in probed
