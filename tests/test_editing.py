"""Editing a version by path, with compact results."""

from __future__ import annotations

import contextlib
import re
import threading

import pytest

from resume_platform.infrastructure.filesystem import get_resume_fs
from resume_platform.paths import EXAMPLE_RESUME_PATH
from resume_platform.resume import editing, repository, versions, views

ENTRY = "experience/entry[@id='ci']"
FIRST = "Built modular resume tooling with configurable data directories."


def stored(version: str = "resume") -> bytes:
    return repository.read_bytes(version)


def now(version: str = "resume") -> str:
    return repository.load_snapshot(version)[1]


def read(path: str = "", version: str = "resume", **kwargs) -> str:
    text = editing.read(version, path, **kwargs)
    comment, body = text.split("\n", 1)
    assert re.fullmatch(r"<!-- revision: [0-9a-f]{12} -->", comment)
    return body


def edit(op: str, path: str, xml: str | None = None, **kwargs) -> dict:
    return editing.edit("resume", op, path, xml, **kwargs)


@pytest.fixture
def example():
    """The example resume stored as a version; it has a meta with a JD."""
    get_resume_fs().writebytes("example.xml", EXAMPLE_RESUME_PATH.read_bytes())
    return "example"


# --- reading ------------------------------------------------------------------


def test_read_element_and_whole_resume() -> None:
    assert read(f"{ENTRY}/bullet[1]") == f"<bullet>{FIRST}</bullet>"
    assert read().startswith('<resume lang="en">')
    assert editing.read("resume").startswith(f"<!-- revision: {now()} -->")


@pytest.mark.parametrize("path", ["", "meta", "meta/jd"])
def test_read_hides_jd_and_shows_revision(example, path) -> None:
    hidden = read(path, example)
    assert '<jd omitted="true" chars="26"/>' in hidden
    assert "Full job description" not in hidden
    shown = read(path, example, include_jd=True)
    assert "<jd>Full job description text.</jd>" in shown


def test_read_bad_path() -> None:
    with pytest.raises(ValueError, match="matched 0"):
        editing.read("resume", "experience/entry[9]")
    with pytest.raises(repository.ResumeNotFoundError):
        editing.read("nope")


# --- results ------------------------------------------------------------------


def test_insert_bullet_returns_compact_result() -> None:
    result = edit("insert_after", f"{ENTRY}/bullet[1]", "<bullet>Added.</bullet>")

    assert result == {
        "ok": True,
        "version": "resume",
        "op": "insert_after",
        "revision": now(),
        "warnings": [],
        "change": "insert",
        "section": "experience",
        "location": f"{ENTRY}/bullet[2]",
        "after": "<bullet>Added.</bullet>",
        "context_before": f"<bullet>{FIRST}</bullet>",
        "context_after": "<bullet>Automated JD analysis and section tailoring "
        "using DeepSeek APIs.</bullet>",
    }
    assert b"<bullet>Added.</bullet>" in stored()


def test_insert_before_several_elements() -> None:
    result = edit(
        "insert_before", f"{ENTRY}/bullet[1]", "<bullet>A</bullet><bullet>B</bullet>"
    )
    assert [c["location"] for c in result["changes"]] == [
        f"{ENTRY}/bullet[1]",
        f"{ENTRY}/bullet[2]",
    ]


def test_replace_element() -> None:
    result = edit("replace", "header/email", "<!-- revision: 0 --><email>a@b.c</email>")
    assert (result["change"], result["after"]) == ("replace", "<email>a@b.c</email>")
    assert "before" not in result


def test_replace_text_inside_bullet() -> None:
    result = editing.replace_text(
        "resume",
        "configurable data directories",
        "<b>configurable</b> data directories",
    )
    assert result["op"] == "replace_text"
    assert result["location"] == f"{ENTRY}/bullet[1]"
    assert "<b>configurable</b> data" in result["after"]
    assert "<b>configurable</b> data" in read(f"{ENTRY}/bullet[1]")


def test_empty_replacement_deletes_the_snippet() -> None:
    editing.replace_text("resume", " with configurable data directories", "", ENTRY)
    assert (
        read(f"{ENTRY}/bullet[1]") == "<bullet>Built modular resume tooling.</bullet>"
    )


@pytest.mark.parametrize(
    "old,new,path,message",
    [
        ("nothing like this", "x", "", "not found"),
        ("DeepSeek", "x", "", "matches 4"),
        ("<b>R&D</b>", "x", "", "&amp;"),
        ("", "x", "", "empty"),
        (f"<bullet>{FIRST}</bullet>", "", f"{ENTRY}/bullet[1]", "element"),
        (
            f"<bullet>{FIRST}</bullet>",
            "<item>x</item>",
            f"{ENTRY}/bullet[1]",
            "<bullet>",
        ),
    ],
)
def test_replace_text_errors(old, new, path, message) -> None:
    before = stored()
    with pytest.raises(ValueError, match=message):
        editing.replace_text("resume", old, new, path)
    assert stored() == before


def test_delete_returns_removed_xml() -> None:
    result = edit("delete", f"{ENTRY}/bullet[1]")
    assert result["change"] == "delete"
    assert result["before"] == f"<bullet>{FIRST}</bullet>"
    assert "after" not in result
    assert result["context_before"] == "<end>present</end>"
    assert FIRST.encode() not in stored()


def test_inline_elements_keep_the_surrounding_text() -> None:
    bold = "summary/bullet[1]/b"
    edit("insert_after", bold, "<i> (so far)</i>")
    assert read("summary/bullet[1]").startswith(
        "<bullet><b>8+ years of experience</b><i>(so far)</i> tailoring"
    )
    edit("delete", "summary/bullet[1]/i")
    edit("replace", bold, "<b>Years</b>")
    edit("delete", bold)
    assert read("summary/bullet[1]").startswith("<bullet>tailoring Markdown")


def test_move_section_ref_reorders_rendering() -> None:
    result = edit(
        "move", "layout/order/ref[@id='skills']", to="layout/order/ref[@id='summary']"
    )
    assert result["change"] == "move"
    assert result["section"] == "layout"
    assert result["location"] == "layout/order/ref[@id='skills']"
    assert result["from"] == "layout/order/ref[@id='skills']"
    assert result["context_before"] is None
    assert result["context_after"] == '<ref id="summary"/>'
    markdown = views.render_resume_markdown("resume")
    assert markdown.index("## Skills") < markdown.index("## Summary")


def test_move_bullet_to_the_end() -> None:
    result = edit("move", f"{ENTRY}/bullet[1]")
    assert result["from"] == f"{ENTRY}/bullet[1]"
    assert result["location"] == f"{ENTRY}/bullet[2]"
    assert read(ENTRY).index("Automated") < read(ENTRY).index(FIRST)


@pytest.mark.parametrize(
    "path,to,message",
    [
        ("skills", None, "layout/order"),
        (f"{ENTRY}/bullet[1]", "summary/bullet[1]", "sibling"),
        ("", None, "whole resume"),
    ],
)
def test_move_errors(path, to, message) -> None:
    with pytest.raises(ValueError, match=message):
        edit("move", path, to=to)


def test_append_entry_assigns_id() -> None:
    result = edit(
        "append",
        "experience",
        "<entry><position>SRE</position><company>Acme</company>"
        "<start>2020</start></entry>",
    )
    new_id = repository.load_document("resume").findall("experience/entry")[1].get("id")
    path = f"experience/entry[@id='{new_id}']"
    assert result["warnings"] == [f"assigned id {new_id} to {path}"]
    assert result["location"] == path
    assert f'<entry id="{new_id}">' in result["after"]


def test_replacing_a_record_without_id_keeps_its_id() -> None:
    result = edit(
        "replace",
        ENTRY,
        "<entry><position>New title</position><company>Open Source Project</company>"
        "<start>2023</start></entry>",
        revision=now(),
    )
    assert result["warnings"] == []
    assert "<position>New title</position>" in read(ENTRY)


def test_add_section_appends_to_order() -> None:
    result = edit(
        "insert_before",
        "summary",
        '<interests id="interests" title="Interests"><item>Chess</item></interests>',
    )
    assert result["warnings"] == ["section interests appended to layout/order"]
    assert {c["section"] for c in result["changes"]} == {"layout", "interests"}
    order = repository.load_model("resume").layout.order
    assert order[-1] == "interests"


def test_delete_section_removes_ref() -> None:
    result = edit("delete", "education")
    assert result["warnings"] == []
    assert "education" not in repository.load_model("resume").layout.order
    assert [c["change"] for c in result["changes"]] == ["delete", "delete"]


def test_whole_resume_replace_reports_changes_list() -> None:
    text = read().replace("Test</first_name>", "Ada</first_name>")
    text = text.replace(FIRST, "Rewritten.")

    result = edit("replace", "", text, revision=now())

    assert [c["location"] for c in result["changes"]] == [
        "header/first_name",
        f"{ENTRY}/bullet[1]",
    ]
    assert "change" not in result and "section" not in result


def test_long_bullet_and_no_change_warnings() -> None:
    long = "x" * 221
    result = edit("replace", f"{ENTRY}/bullet[1]", f"<bullet>{long}</bullet>")
    assert result["warnings"] == [f"{ENTRY}/bullet[1] is 221 characters (over 220)"]
    # An old long bullet is not reported again by an unrelated edit.
    assert edit("replace", "header/email", "<email>a@b.c</email>")["warnings"] == []

    before = stored()
    unchanged = edit("replace", "header/email", "<email>a@b.c</email>")
    assert unchanged == {
        "ok": True,
        "version": "resume",
        "op": "replace",
        "revision": now(),
        "warnings": ["no effective change"],
    }
    assert stored() == before


# --- safety -------------------------------------------------------------------


def test_stale_revision_is_refused() -> None:
    old = now()
    first = edit("replace", "header/email", "<email>a@b.c</email>", revision=old)
    before = stored()

    with pytest.raises(ValueError, match=first["revision"]):
        edit("replace", "header/email", "<email>d@e.f</email>", revision=old)
    with pytest.raises(ValueError, match="revision"):
        editing.replace_text("resume", "a@b.c", "d@e.f", revision=old)
    assert stored() == before


def test_racing_edits_are_serialised() -> None:
    def add(index: int) -> None:
        edit("append", ENTRY, f"<bullet>number {index}</bullet>")

    threads = [threading.Thread(target=add, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (
        len(repository.load_document("resume").findall("experience/entry/bullet")) == 10
    )


@pytest.mark.parametrize(
    "op,path,xml,message",
    [
        ("delete", "header/first_name", None, "first_name"),
        ("delete", "", None, "whole resume"),
        ("delete", "summary/bullet[1]|summary/bullet[1]", None, "bullet"),
        (
            "append",
            "experience",
            '<entry id="ci"><position>A</position><company>B</company>'
            "<start>2020</start></entry>",
            "ci",
        ),
        (
            "replace",
            "summary",
            '<summary id="about" title="S"><bullet>x</bullet></summary>',
            "id cannot change",
        ),
        ("replace", f"{ENTRY}/start", "<start><b>2020</b></start>", "start"),
        ("append", "layout", '<option name="sparkle" value="1"/>', "sparkle"),
        (
            "replace",
            "layout",
            '<layout template="fancy"><order/></layout>',
            "Unknown template",
        ),
        ("delete", "layout/order/ref[@id='skills']", None, "skills"),
        ("replace", "header/email", "<phone>1</phone>", "<email>"),
        ("replace", "header/email", "<email>a</email><email>b</email>", "one element"),
        ("replace", "header/email", None, "needs `xml`"),
        ("delete", "header/email", "<email/>", "takes no `xml`"),
        ("append", ENTRY, "<bullet>unclosed", "well-formed"),
        ("explode", "header/email", None, "Unknown op"),
    ],
)
def test_invalid_results_are_not_saved(op, path, xml, message) -> None:
    if "|" in path:  # delete both bullets, leaving the summary empty
        path = path.split("|")[0]
        edit("delete", path)
    before = stored()
    with pytest.raises(ValueError, match=message):
        edit(op, path, xml, revision=now())
    assert stored() == before


def test_emptied_container_is_stored_canonically() -> None:
    edit("append", ENTRY, "<bullet>x</bullet>")
    for _ in range(3):
        edit("delete", f"{ENTRY}/bullet[1]")
    edit("delete", ENTRY)
    assert b'<experience id="experience" title="Work Experience"/>' in stored()


# --- meta ---------------------------------------------------------------------


def jd(version: str) -> str | None:
    return repository.load_document(version).findtext("meta/jd")


@pytest.mark.parametrize(
    "meta",
    [
        "<meta><company>Other</company></meta>",
        '<meta><company>Other</company><jd omitted="true" chars="26"/></meta>',
    ],
)
def test_replacing_meta_keeps_jd_and_timestamps(example, meta) -> None:
    result = editing.edit(example, "replace", "meta", meta, revision=now(example))

    assert jd(example) == "Full job description text."
    stored_meta = repository.load_document(example).find("meta")
    assert stored_meta.findtext("company") == "Other"
    assert stored_meta.findtext("created") == "2026-11-02T18:04:00Z"
    assert "Full job description" not in str(result)
    assert not any("jd" in c.get("before", "") for c in result.get("changes", []))


def test_jd_changes_only_when_asked(example) -> None:
    result = editing.edit(example, "replace", "meta/jd", "<jd>New JD\ntext</jd>")
    assert jd(example) == "New JD\ntext"
    assert result["after"] == '<jd omitted="true" chars="11"/>'
    editing.edit(example, "delete", "meta")
    assert jd(example) == "New JD\ntext"
    result = editing.edit(example, "delete", "meta/jd")
    assert jd(example) is None
    assert "New JD" not in str(result)


def test_whole_resume_round_trip_changes_nothing(example) -> None:
    editing.edit(example, "replace", "header/email", "<email>a@b.c</email>")
    body = read("", example)
    result = editing.edit(example, "replace", "", body, revision=now(example))
    assert result["warnings"] == ["no effective change"]
    assert jd(example) == "Full job description text."


def test_jd_placeholder_without_a_stored_jd_is_refused() -> None:
    with pytest.raises(ValueError, match="no stored job description"):
        edit("append", "", '<meta><jd omitted="true" chars="3"/></meta>')


@pytest.mark.parametrize("tag", ["created", "modified"])
def test_server_timestamps_cannot_be_written(example, tag) -> None:
    before = stored(example)
    with pytest.raises(ValueError, match=f"meta/{tag}"):
        editing.edit(
            example, "replace", f"meta/{tag}", f"<{tag}>2001-01-01T00:00:00Z</{tag}>"
        )
    assert stored(example) == before


def test_modified_advances_and_created_stays(example) -> None:
    editing.edit(example, "replace", "meta/company", "<company>New</company>")
    meta = repository.load_document(example).find("meta")
    assert meta.findtext("created") == "2026-11-02T18:04:00Z"
    assert meta.findtext("modified") != "2026-12-05T09:12:44Z"


def test_first_meta_on_a_version_without_one() -> None:
    result = edit("append", "", "<meta><company>Acme</company></meta>")
    assert repository.load_document("resume").findtext("meta/company") == "Acme"
    assert result["section"] == "meta"


def test_empty_revision_means_none() -> None:
    result = edit("replace", "header/email", "<email>a@b.c</email>", revision="")
    assert result["ok"] is True
    assert editing.replace_text("resume", "a@b.c", "d@e.f", revision="")["ok"] is True


# --- gaps found in review -----------------------------------------------------


@pytest.mark.parametrize("path", ["", "summary", ENTRY, "header"])
def test_replacing_a_container_needs_a_revision(path) -> None:
    body = read(path)
    before = stored()
    with pytest.raises(ValueError, match="revision"):
        editing.edit("resume", "replace", path, body)
    assert stored() == before
    result = editing.edit("resume", "replace", path, body, revision=now())
    assert result["ok"] is True


def test_whole_replace_accepts_an_xml_declaration() -> None:
    text = '<?xml version="1.0" encoding="UTF-8"?>\n' + read()
    result = edit("replace", "", text, revision=now())
    assert result["warnings"] == ["no effective change"]


def test_not_found_hint_covers_greater_than() -> None:
    with pytest.raises(ValueError, match="&gt;"):
        editing.replace_text("resume", "p99 > 50ms", "x")


def test_validation_errors_name_the_element() -> None:
    with pytest.raises(ValueError, match=r"line \d+.*in experience/entry.*bulet"):
        edit("append", ENTRY, "<bulet>typo</bulet>")


@pytest.mark.parametrize(
    "change",
    [
        lambda: versions.delete_version("other"),
        lambda: versions.copy_version("resume", "other"),
        lambda: versions.create_version("other"),
    ],
)
def test_version_changes_wait_for_the_version_lock(change) -> None:
    done = threading.Event()

    def run() -> None:
        with contextlib.suppress(ValueError):  # the target exists already
            change()
        done.set()

    versions.copy_version("resume", "other")
    with repository.version_lock("other"):
        thread = threading.Thread(target=run)
        thread.start()
        assert not done.wait(0.2)
    thread.join(5)
    assert done.is_set()
