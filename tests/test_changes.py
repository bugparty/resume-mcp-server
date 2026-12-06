"""What differs between two states of a resume, at the smallest element."""

from __future__ import annotations

import copy

import pytest

from resume_platform.paths import EXAMPLE_RESUME_PATH
from resume_platform.resume import document
from resume_platform.resume.changes import Change, diff
from resume_platform.resume.locate import resolve

ENTRY = "experience/entry[@id='k7']"


@pytest.fixture
def before():
    return document.parse(EXAMPLE_RESUME_PATH.read_bytes())


@pytest.fixture
def after(before):
    return copy.deepcopy(before)


def element(text: str):
    return document.parse_fragment(text)[0]


def only(changes: list[Change]) -> Change:
    assert len(changes) == 1, changes
    return changes[0]


def test_diff_no_change(before, after) -> None:
    assert diff(before, after) == []


def test_diff_bullet_insert(before, after) -> None:
    resolve(after, f"{ENTRY}/bullet[1]").addnext(element("<bullet>New one</bullet>"))
    change = only(diff(before, after))
    assert change.kind == "insert"
    assert change.section == "experience"
    assert change.location == f"{ENTRY}/bullet[2]"
    assert change.before is None
    assert change.after == "<bullet>New one</bullet>"
    assert change.context_before.startswith("<bullet>Cut p99")
    assert change.context_after.startswith("<bullet>Wrote the")


def test_diff_bullet_text_change(before, after) -> None:
    resolve(after, f"{ENTRY}/bullet[2]").text = "Rewrote the "
    change = only(diff(before, after))
    assert change.kind == "replace"
    assert change.location == f"{ENTRY}/bullet[2]"
    assert change.before.startswith("<bullet>Wrote the <i>on-call</i>")
    assert change.after.startswith("<bullet>Rewrote the <i>on-call</i>")
    assert change.context_after is None


def test_diff_markup_only_change(before, after) -> None:
    bold = resolve(after, f"{ENTRY}/bullet[1]/b")
    bold.tag = "i"
    change = only(diff(before, after))
    assert change.location == f"{ENTRY}/bullet[1]"
    assert "<i>40%</i>" in change.after


def test_diff_field_and_header(before, after) -> None:
    resolve(after, "header/email").text = "new@example.com"
    change = only(diff(before, after))
    assert (change.section, change.location) == ("header", "header/email")
    assert change.after == "<email>new@example.com</email>"


def test_diff_entry_delete(before, after) -> None:
    entry = resolve(after, ENTRY)
    entry.getparent().remove(entry)
    change = only(diff(before, after))
    assert (change.kind, change.location) == ("delete", ENTRY)
    assert change.before == document.serialize(resolve(before, ENTRY))
    assert change.after is None
    assert change.context_before is None and change.context_after is None


def test_diff_delete_shows_surviving_neighbours(before, after) -> None:
    for path in ("header/phone", "header/url"):
        gone = resolve(after, path)
        gone.getparent().remove(gone)
    first, second = diff(before, after)
    assert [first.location, second.location] == ["header/phone", "header/url"]
    assert first.context_before == "<email>test@example.com</email>"
    assert first.context_after == "<image>profile.png</image>"


def test_diff_section_reorder_in_order(before, after) -> None:
    order = resolve(after, "layout/order")
    order.insert(0, resolve(after, "layout/order/ref[@id='skills']"))
    document.arrange(after)
    change = only(diff(before, after))
    assert (change.kind, change.location) == ("replace", "layout/order")
    assert change.after == document.serialize(order)


def test_diff_new_section(before, after) -> None:
    after.append(element('<list id="x" title="X"><bullet>y</bullet></list>'))
    document.sync_order(after)
    changes = diff(before, after)
    assert [(c.kind, c.location) for c in changes] == [
        ("insert", "layout/order/ref[@id='x']"),
        ("insert", "x"),
    ]
    assert changes[1].section == "x"
    assert len(changes[1].context_before) <= 201


def test_diff_multiple_sections(before, after) -> None:
    resolve(after, f"{ENTRY}/bullet[1]").text = "Changed "
    resolve(after, "interests/item[2]").text = "Film"
    changes = diff(before, after)
    assert [c.section for c in changes] == ["experience", "interests"]


def test_diff_two_bullets_changed(before, after) -> None:
    resolve(after, f"{ENTRY}/bullet[1]").text = "One "
    resolve(after, f"{ENTRY}/bullet[2]").text = "Two "
    assert [c.location for c in diff(before, after)] == [
        f"{ENTRY}/bullet[1]",
        f"{ENTRY}/bullet[2]",
    ]


def test_attribute_change_reports_only_the_start_tag(before, after) -> None:
    resolve(after, "experience").set("hidden", "true")
    resolve(after, f"{ENTRY}/bullet[1]").text = "Changed "
    tag, bullet = diff(before, after)
    assert (tag.kind, tag.location) == ("replace", "experience")
    assert tag.before == '<experience id="experience" title="Work Experience">'
    assert tag.after == (
        '<experience id="experience" title="Work Experience" hidden="true">'
    )
    assert bullet.location == f"{ENTRY}/bullet[1]"


def test_first_record_in_an_empty_section_is_an_insert(before) -> None:
    section = resolve(before, "awards")
    after = copy.deepcopy(before)
    for award in resolve(before, "awards").findall("award"):
        section.remove(award)
    change = only(diff(before, after))
    assert (change.kind, change.location) == ("insert", "awards/award[@id='w4']")


def test_long_context_is_truncated(before, after) -> None:
    resolve(before, f"{ENTRY}/bullet[1]").text = "x" * 500
    resolve(after, f"{ENTRY}/bullet[1]").text = "x" * 500
    resolve(after, f"{ENTRY}/bullet[2]").text = "Changed "
    change = only(diff(before, after))
    assert len(change.context_before) == 201
    assert change.context_before.endswith("…")
