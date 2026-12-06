"""Version lifecycle (create/copy/delete/describe) and read-only views."""

from __future__ import annotations

import pytest

from resume_platform.infrastructure.filesystem import get_resume_fs
from resume_platform.resume import document, repository, versions, views
from resume_platform.resume.locate import resolve


def content(version_name: str) -> str:
    """A version without its meta."""
    root = repository.load_document(version_name)
    meta = root.find("meta")
    if meta is not None:
        root.remove(meta)
    return document.serialize(root)


def with_job_meta(version_name: str) -> None:
    root = repository.load_document(version_name)
    meta = document.parse_fragment(
        "<meta><created>2020-01-01T00:00:00Z</created><company>Acme</company>"
        "<role>SRE</role><status>applied</status><jd>Long text</jd></meta>"
    )[0]
    root.insert(0, meta)
    repository.save_document(version_name, root)


def test_create_version_from_template() -> None:
    message = versions.create_version("fresh")
    assert "fresh" in message
    assert "fresh" in repository.list_versions()
    template = document.serialize(repository.load_template())
    assert content("fresh") == template


def test_template_offers_the_usual_sections() -> None:
    tags = {s.tag for s in document.sections(repository.load_template())}
    assert tags == {"summary", "experience", "education", "skills", "projects"}


def test_create_existing_version_fails() -> None:
    with pytest.raises(ValueError, match="already exists"):
        versions.create_version("resume")


def test_create_and_copy_start_fresh_meta() -> None:
    with_job_meta("resume")
    versions.copy_version("resume", "resume_copy")
    versions.create_version("fresh")
    for name in ("resume_copy", "fresh"):
        meta = repository.load_document(name).find("meta")
        assert [child.tag for child in meta] == ["created", "modified"], name
        assert meta.findtext("created") == meta.findtext("modified")
        assert not meta.findtext("created").startswith("2020")
    assert content("resume_copy") == content("resume")
    assert repository.load_document("resume").findtext("meta/company") == "Acme"


def test_describe_versions() -> None:
    with_job_meta("resume")
    get_resume_fs().writetext("broken.xml", "<resume>")
    described = {item["name"]: item for item in versions.describe_versions()}
    assert described["resume"]["company"] == "Acme"
    assert described["resume"]["role"] == "SRE"
    assert described["resume"]["status"] == "applied"
    assert described["resume"]["modified"]
    other = described["resume_tesla_ml_performance_intern"]
    assert other == {
        "name": "resume_tesla_ml_performance_intern",
        "company": None,
        "role": None,
        "status": None,
        "modified": None,
    }
    # One unreadable version must not hide the others.
    assert "broken.xml" in described["broken"]["invalid"]


@pytest.mark.parametrize(
    "source,target,error,match",
    [
        ("resume", "resume", ValueError, "must be different"),
        ("missing", "x", repository.ResumeNotFoundError, "missing"),
        ("resume", "resume_tesla_ml_performance_intern", ValueError, "already exists"),
    ],
)
def test_copy_version_errors(source, target, error, match) -> None:
    with pytest.raises(error, match=match):
        versions.copy_version(source, target)


def test_delete_version() -> None:
    versions.copy_version("resume", "temp")
    versions.delete_version("temp")
    assert "temp" not in repository.list_versions()


def test_base_version_cannot_be_deleted() -> None:
    with pytest.raises(ValueError, match="base resume version"):
        versions.delete_version("resume")


def test_delete_missing_version_fails() -> None:
    with pytest.raises(repository.ResumeNotFoundError):
        versions.delete_version("missing")


# --- views --------------------------------------------------------------------


def set_hidden(section_id: str) -> None:
    root = repository.load_document("resume")
    resolve(root, section_id).set("hidden", "true")
    repository.save_document("resume", root)


def test_markdown_preview() -> None:
    markdown = views.render_resume_markdown("resume")
    assert markdown.startswith("# Test User\nDeepSeek Test Engineer\n")
    assert "https://github.com/github-user" in markdown
    assert "- **8+ years of experience** tailoring" in markdown
    assert "### AI Resume Agent — Open Source Project (Remote) | 2023 – Present" in (
        markdown
    )
    assert "- Languages: Python, Markdown, YAML" in markdown
    assert markdown.index("## Summary") < markdown.index("## Skills")


def test_markdown_preview_shows_every_kind_of_content() -> None:
    from resume_platform.paths import EXAMPLE_RESUME_PATH

    get_resume_fs().writebytes("example.xml", EXAMPLE_RESUME_PATH.read_bytes())
    markdown = views.render_resume_markdown("example")
    for text in (
        "with `io_uring`.",
        "*on-call* guide, [now public](https://example.com/guide)",
        "Stack: Go, Kubernetes",
        "Developer tooling company.",
        "Coursework: Operating Systems, High Performance Computing",
        "- Programming Languages: Python, **C++**",
        "- Solutions Architect — AWS (May 2024)",
        "For the latency work.",
        "T. User, J. Roe",
        "- English: Native",
        "Cycling, Film photography",
        "- Open-source maintainer.",
    ):
        assert text in markdown, text
    assert "Latency Budgets" not in markdown, "hidden section"
    assert "Full job description" not in markdown, "meta is not part of a resume"


def test_hidden_sections_leave_the_preview_but_stay_listed() -> None:
    set_hidden("education")
    assert "## Education" not in views.render_resume_markdown("resume")
    listed = {s["id"]: s for s in views.list_sections("resume")}
    assert listed["education"] == {
        "id": "education",
        "type": "education",
        "title": "Education",
        "hidden": True,
        "records": 1,
    }
    assert listed["summary"]["records"] == 2
    assert listed["skills"]["records"] == 2
    assert list(listed) == ["summary", "education", "skills", "experience"]


def test_render_resume_markdown_missing_version() -> None:
    with pytest.raises(repository.ResumeNotFoundError):
        views.render_resume_markdown("missing")
