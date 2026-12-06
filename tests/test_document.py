"""Parsing, validation and canonical serialisation of resume XML."""

from __future__ import annotations

import contextlib

import pytest

from resume_platform.paths import EXAMPLE_RESUME_PATH
from resume_platform.resume import document
from resume_platform.resume.document import DocumentError

HEADER = "<header><first_name>Test</first_name><last_name>User</last_name></header>"


def resume(
    sections: str = "",
    order: str | None = None,
    meta: str = "",
    header: str = HEADER,
) -> str:
    """A minimal resume around ``sections``; ``order`` lists their ids."""
    if order is None:
        order = ""
    refs = "".join(f'<ref id="{name}"/>' for name in order.split())
    return (
        f'<resume lang="en">{meta}{header}'
        f'<layout template="awesome-cv"><order>{refs}</order></layout>'
        f"{sections}</resume>"
    )


def experience(body: str, record_id: str = "k7") -> str:
    return (
        '<experience id="experience" title="Work">'
        f'<entry id="{record_id}">{body}</entry></experience>'
    )


JOB = "<position>Engineer</position><company>Acme</company><start>2020</start>"
SUMMARY = '<summary id="summary" title="Summary"><bullet>Hi</bullet></summary>'


def invalid(text: str | bytes) -> DocumentError:
    with pytest.raises(DocumentError) as caught:
        document.parse(text)
    return caught.value


def test_example_validates() -> None:
    root = document.parse(EXAMPLE_RESUME_PATH.read_bytes())
    once = document.serialize(root)
    assert document.serialize(document.parse(once)) == once
    declared = document.serialize(root, declaration=True)
    assert declared.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<resume')
    assert declared.endswith("</resume>\n")
    assert "\r" not in declared


def test_example_covers_every_section_type() -> None:
    root = document.parse(EXAMPLE_RESUME_PATH.read_bytes())
    tags = {child.tag for child in root}
    assert tags >= document.SEMANTIC_TYPES | {"list", "entries", "meta"}


def test_serialize_keeps_adjacent_inline_elements_together() -> None:
    text = resume(
        '<summary id="summary" title="S"><bullet><b>io</b><code>_uring</code>'
        "</bullet></summary>",
        "summary",
    )
    out = document.serialize(document.parse(text))
    assert "<bullet><b>io</b><code>_uring</code></bullet>" in out
    assert '\n  <summary id="summary" title="S">\n    <bullet>' in out


def test_errors_carry_line_numbers() -> None:
    text = "\n".join(
        [
            '<resume lang="en">',
            HEADER,
            '<layout template="awesome-cv">',
            '<order><ref id="summary"/></order>',
            "</layout>",
            '<summary id="summary" title="S">',
            "<bulet>x</bulet>",
            "</summary></resume>",
        ]
    )
    error = invalid(text)
    assert error.line == 7
    assert "bulet" in str(error)
    assert str(error).startswith("line 7: ")


def test_syntax_errors_carry_line_numbers() -> None:
    assert invalid('<resume lang="en">\n<header></resume>').line == 2


@pytest.mark.parametrize(
    "text",
    [
        '<!DOCTYPE resume [<!ENTITY e "x">]>' + resume(),
        resume(meta="<meta><notes>&ent;</notes></meta>"),
        resume(SUMMARY.replace("<bullet>", "<!-- x --><bullet>"), "summary"),
        "<!-- before -->" + resume(),
        resume(SUMMARY.replace("<bullet>", "<?pi x?><bullet>"), "summary"),
        resume(
            '<experience id="experience" title="W">loose</experience>', "experience"
        ),
    ],
)
def test_rejects_doctype_entities_comments_and_stray_text(text) -> None:
    invalid(text)


def test_oversized_and_deep_input() -> None:
    assert "1 MB" in str(invalid(b" " * 1_048_577))
    deep = "<b>" * 200 + "x" + "</b>" * 200
    text = resume(
        f'<summary id="summary" title="S"><bullet>{deep}</bullet></summary>', "summary"
    )
    with contextlib.suppress(DocumentError):
        document.serialize(document.parse(text))
    deeper = "<b>" * 5000 + "x" + "</b>" * 5000
    invalid(
        resume(
            f'<summary id="summary" title="S"><bullet>{deeper}</bullet></summary>',
            "summary",
        )
    )


LIST = '<list id="{0}" title="T"><bullet>x</bullet></list>'
ENTRY = f'<entry id="k7">{JOB}</entry>'


@pytest.mark.parametrize(
    "sections,order",
    [
        (LIST.format("a") + LIST.format("a"), "a"),
        (f'<experience id="experience" title="W">{ENTRY * 2}</experience>', None),
        (SUMMARY, "summary missing"),
        (SUMMARY, "summary summary"),
        (SUMMARY + LIST.format("a"), "summary"),
        (LIST.format("meta"), "meta"),
        ('<summary id="about" title="S"><bullet>x</bullet></summary>', "about"),
        ('<skills id="skills" title="S"/><skills id="more" title="S"/>', "skills more"),
        (experience(JOB, "1a"), "experience"),
        (experience(JOB, "abc"), "experience"),
        (LIST.format("Bad"), "Bad"),
        (
            '<skills id="skills" title="S"><tools><item>a</item></tools>'
            "<tools><item>b</item></tools></skills>",
            "skills",
        ),
    ],
)
def test_ids_and_order_are_checked(sections, order) -> None:
    invalid(resume(sections, "experience" if order is None else order))


def test_two_generic_sections_validate() -> None:
    document.parse(resume(LIST.format("a") + LIST.format("b"), "b a"))


def test_inline_only_where_allowed() -> None:
    document.parse(
        resume(
            experience(
                "<position>Lead</position><company><a href='x'><b>Acme</b></a>"
                "</company><start>2020</start>"
                "<bullet><a href='x'><i>a</i></a> <b><code>c</code></b></bullet>"
            ),
            "experience",
        )
    )
    invalid(resume(experience(JOB.replace("<start>2020", "<start><b>2020</b>"))))
    # The small-caps fields are plain text, whatever the tag.
    for tag in ("b", "i", "code"):
        with pytest.raises(document.DocumentError, match="<position> holds plain"):
            document.parse(
                resume(
                    experience(
                        f"<position>Lead <{tag}>x</{tag}></position><company>A"
                        "</company><start>2020</start>"
                    ),
                    "experience",
                )
            )
    invalid(
        resume(
            header=HEADER.replace(
                "</header>", "<location><city><b>X</b></city></location></header>"
            )
        )
    )
    for nested in (
        '<a href="x"><a href="y">z</a></a>',
        '<a href="x"><b><a href="y">z</a></b></a>',
        "<a>no href</a>",
    ):
        invalid(resume(experience(JOB + f"<bullet>{nested}</bullet>"), "experience"))


def dated(start: str = "2020", end: str | None = None) -> str:
    body = f"<position>E</position><company>A</company><start>{start}</start>"
    if end:
        body += f"<end>{end}</end>"
    return resume(experience(body), "experience")


@pytest.mark.parametrize(
    "start,end",
    [("2020", None), ("2020-03", "present"), ("2020-03-05", "2021-01")],
)
def test_dates(start, end) -> None:
    document.parse(dated(start, end))


@pytest.mark.parametrize(
    "start,end",
    [
        ("present", None),
        ("Mar 2020", None),
        ("2020-13", None),
        ("2020-02-30", None),
        ("2020", "now"),
    ],
)
def test_bad_dates(start, end) -> None:
    invalid(dated(start, end))


def test_single_line_values_collapse_whitespace() -> None:
    root = document.parse(
        resume(
            experience(
                "<position>Senior\n      Engineer</position><company> Acme </company>"
                "<start>\n 2020 \n</start>"
                "<bullet>\n  Cut <b>p99</b>\n  latency\n</bullet>"
            ),
            "experience",
            meta="<meta><notes>a\nb</notes></meta>",
        )
    )
    entry = root.find("experience/entry")
    assert entry.findtext("position") == "Senior Engineer"
    assert entry.findtext("company") == "Acme"
    assert entry.findtext("start") == "2020"
    assert "<bullet>Cut <b>p99</b> latency</bullet>" in document.serialize(root)
    assert root.findtext("meta/notes") == "a\nb"
    again = document.parse(document.serialize(root))
    assert again.findtext("meta/notes") == "a\nb"


def test_enumerations() -> None:
    invalid(resume(meta="<meta><status>ghosted</status></meta>"))
    languages = '<languages id="languages" title="L">{}</languages>'
    document.parse(
        resume(
            languages.format('<language fluency="native">English</language>'),
            "languages",
        )
    )
    invalid(
        resume(
            languages.format('<language fluency="ok">English</language>'), "languages"
        )
    )


def test_parse_fragment() -> None:
    first, second = document.parse_fragment(
        "<bullet>a</bullet>\n<bullet>b\n c</bullet>"
    )
    assert (first.text, second.text) == ("a", "b c")
    assert first.tail is None
    for bad in ("", "loose text", "<a/>tail", "<!-- c --><a/>", "<a>", "</x><x>"):
        with pytest.raises(DocumentError):
            document.parse_fragment(bad)


@pytest.mark.parametrize(
    ("section", "record", "tag"),
    [
        (
            "volunteering",
            "<position>P <i>x</i></position><organization>O</organization>"
            "<start>2020</start>",
            "position",
        ),
        (
            "projects",
            "<name>N</name><organization>O <code>x</code></organization>",
            "organization",
        ),
        (
            "education",
            "<degree>B <b>x</b></degree><institution>U</institution>",
            "degree",
        ),
        ("entries", "<title>T <i>x</i></title>", "title"),
    ],
)
def test_small_caps_fields_take_no_formatting(section, record, tag) -> None:
    body = f'<{section} id="{section}" title="T"><entry id="k7">{record}</entry>'
    with pytest.raises(DocumentError, match=f"<{tag}> holds plain text"):
        document.parse(resume(body + f"</{section}>", section))
