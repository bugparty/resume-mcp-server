"""Paths that name one element of a resume."""

from __future__ import annotations

import pytest

from resume_platform.paths import EXAMPLE_RESUME_PATH
from resume_platform.resume import document
from resume_platform.resume.locate import path_of, resolve


@pytest.fixture(scope="module")
def root():
    return document.parse(EXAMPLE_RESUME_PATH.read_bytes())


@pytest.mark.parametrize(
    "path,tag,text",
    [
        ("experience/entry[@id='k7']/bullet[1]", "bullet", "Cut p99"),
        ("experience/entry[1]/position", "position", "Engineer"),
        ("experience/entry", "entry", ""),
        ("experience/entry[@id='k7']/bullet[2]/a", "a", "now public"),
        ("header/email", "email", "test@example.com"),
        ("header/profile[@network='linkedin']", "profile", ""),
        ("meta", "meta", ""),
        ("meta/jd", "jd", "Full job"),
        ("layout/order/ref[@id='skills']", "ref", ""),
        ("talks/entry[@id='t6']/title", "title", "Latency"),
        ("skills/cloud/item", "item", "AWS"),
    ],
)
def test_resolve(root, path, tag, text) -> None:
    element = resolve(root, path)
    assert element.tag == tag
    assert (element.text or "").strip().startswith(text)


def test_empty_path_is_the_whole_resume(root) -> None:
    assert resolve(root, "") is root


@pytest.mark.parametrize(
    "path,message",
    [
        ("experience/entry[1]/bullet", "matched 2"),
        ("experience/entry[2]", "matched 0"),
        ("nosuch", "matched 0"),
        ("entries", "matched 0"),  # generic sections are named by id
        ("header/profile", "matched 2"),
        ("experience/entry[0]", "Invalid path"),
        ("//entry", "Invalid path"),
        ("experience//entry", "Invalid path"),
        ("experience/", "Invalid path"),
        ("experience/entry[last()]", "Invalid path"),
        ("experience[1]", "Invalid path"),
        ("experience/..", "Invalid path"),
        ("experience/*", "Invalid path"),
        ('experience/entry[@id="k7"]', "Invalid path"),
    ],
)
def test_resolve_errors(root, path, message) -> None:
    with pytest.raises(ValueError, match=message):
        resolve(root, path)


def test_unknown_section_suggests_the_closest(root) -> None:
    with pytest.raises(ValueError) as caught:
        resolve(root, "experiance/entry")
    message = str(caught.value)
    assert "Did you mean 'experience'?" in message
    assert "meta, header, layout, summary" in message


def test_path_of_round_trips(root) -> None:
    for element in root.iter():
        assert resolve(root, path_of(element)) is element, path_of(element)


def test_paths_are_canonical(root) -> None:
    paths = {path_of(element) for element in root.iter()}
    assert {
        "",
        "experience/entry[@id='k7']/bullet[2]",
        "header/profile[@network='github']",
        "layout/option[@name='show_stack']",
        "layout/order/ref[@id='talks']",
        "talks/entry[@id='t6']",
        "skills/cloud/item",
        "languages/language[1]",
    } <= paths


def test_repeated_keys_fall_back_to_position() -> None:
    root = document.parse(
        "<resume lang='en'><header><first_name>A</first_name><last_name>B</last_name>"
        "<profile network='github'/><profile network='github'/></header>"
        "<layout template='awesome-cv'><order/></layout></resume>"
    )
    profiles = root.findall("header/profile")
    assert [path_of(p) for p in profiles] == ["header/profile[1]", "header/profile[2]"]
