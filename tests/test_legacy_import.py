"""Record ids and the conversion of legacy YAML-shaped resumes to XML."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from resume_platform import legacy_import
from resume_platform.resume import document, ids

LEGACY = Path(__file__).parent / "fixtures" / "legacy_yaml"
FIXTURES = ["resume", "resume_tesla_ml_performance_intern"]


def legacy(*sections: dict, **metadata) -> dict:
    header = {"first_name": "Test", "last_name": "User", **metadata}
    return {"source": "x.tex", "metadata": header, "sections": list(sections)}


def job(period="2020 - 2021", **extra) -> dict:
    entry = {"title": "Engineer", "organization": "Acme", "period": period, **extra}
    return {
        "type": "experience",
        "id": "experience",
        "title": "Work",
        "entries": [entry],
    }


def converted(data: dict) -> tuple:
    result = legacy_import.convert(data, "v")
    assert result.problems == []
    document.validate(result.root)
    assert legacy_import.missing_text(data, result.root) == []
    return result.root, result.notes


def problems(data: dict) -> str:
    result = legacy_import.convert(data, "v")
    assert result.root is None
    assert result.problems
    return "\n".join(result.problems)


def inner(element) -> str:
    """Content of one element, markup included."""
    text = document.serialize(element)
    return text[text.index(">") + 1 : text.rindex("<")]


def test_derive_is_stable_and_avoids_collisions() -> None:
    first = ids.derive("experience", "Engineer\0Acme", set())
    assert re.fullmatch(r"[a-z][a-z0-9]", first)
    assert ids.derive("experience", "Engineer\0Acme", set()) == first
    second = ids.derive("experience", "Engineer\0Acme", {first})
    assert second != first and re.fullmatch(r"[a-z][a-z0-9]", second)

    taken: set[str] = set()
    for _ in range(936):
        taken.add(ids.derive("projects", "same", taken))
    assert len(taken) == 936
    with pytest.raises(ValueError, match="936"):
        ids.derive("projects", "same", taken)


def test_assign_missing() -> None:
    (section,) = document.parse_fragment(
        '<experience id="experience" title="W">'
        '<entry id="k7"><position>A</position><company>B</company></entry>'
        "<entry><position><b>A</b></position><company>B</company></entry>"
        "</experience>"
    )
    root = document.parse_fragment("<resume/>")[0]
    root.append(section)
    (path,) = ids.assign_missing(root)
    new_id = section[1].get("id")
    assert path == f"experience/entry[@id='{new_id}']"
    assert new_id == ids.derive("experience", "A\0B", {"k7"})
    assert section[0].get("id") == "k7"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2020 - Present", ("2020", "present")),
        ("Jan 2020 - Mar 2021", ("2020-01", "2021-03")),
        ("Sep. 2024 - Dec. 2025", ("2024-09", "2025-12")),
        ("2016 - 2018", ("2016", "2018")),
        ("2016-2018", ("2016", "2018")),
        ("2023", ("2023", None)),
        ("2023-04", ("2023-04", None)),
        ("Jun 2019 – Dec 2021", ("2019-06", "2021-12")),
        ("June 2019 to now", ("2019-06", "present")),
        ("2020-03 - 2021-04", ("2020-03", "2021-04")),
        ("2020.03 - 至今", ("2020-03", "present")),
        ("2020年3月至今", ("2020-03", "present")),
        ("03/2020 - 06/2021", ("2020-03", "2021-06")),
        ("2020年3月 - 2021年6月", ("2020-03", "2021-06")),
        ("March 5, 2020", ("2020-03-05", None)),
    ],
)
def test_parse_period(text, expected) -> None:
    assert legacy_import.parse_period(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Summer 2021",
        "Start Date - End Date",
        "Present",
        "2020 - 2021 - 2022",
        "13/2020",
        "Jun - Aug 2024",
        "",
    ],
)
def test_parse_period_refuses_what_it_cannot_read(text) -> None:
    with pytest.raises(ValueError):
        legacy_import.parse_period(text)


@pytest.mark.parametrize(
    "markdown,xml",
    [
        (
            "Cut **40%** and *p99* [repo](https://x/a_b)",
            'Cut <b>40%</b> and <i>p99</i> <a href="https://x/a_b">repo</a>',
        ),
        ("a ** b", "a ** b"),
        ("2 * 3", "2 * 3"),
        ("2*3*4 = 24", "2<i>3</i>4 = 24"),
        ("**see [x](u) now**", '<b>see <a href="u">x</a> now</b>'),
        ("*a **b** c*", "<i>a <b>b</b> c</i>"),
        ("[**b** x](u)", '<a href="u"><b>b</b> x</a>'),
        ("**a** and ** b", "<b>a</b> and ** b"),
        ("**** `code`", "**** `code`"),
    ],
)
def test_markdown_inline(markdown, xml) -> None:
    root, _ = converted(
        legacy(
            {"type": "summary", "id": "summary", "title": "S", "bullets": [markdown]}
        )
    )
    assert inner(root.find("summary/bullet")) == xml


@pytest.mark.parametrize("name", FIXTURES)
def test_converts_fixtures(name) -> None:
    path = LEGACY / f"{name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["style"] = {"section_order": ["skills"], "section_disabled": {"summary": True}}
    result = legacy_import.convert(data, name)
    assert result.problems == []
    root = result.root
    assert legacy_import.missing_text(data, root) == []

    assert root.findtext("header/label") == data["metadata"]["position"]
    assert root.findtext("header/phone") == data["metadata"]["mobile"]
    assert root.findtext("header/location/address") == "Anytown, USA"
    github, linkedin = root.findall("header/profile")
    assert github.get("network") == "github"
    assert github.get("username") == "github-user"
    assert github.get("url") == "https://github.com/github-user"
    assert linkedin.get("url") == "https://linkedin.com/in/linkedin-user"
    assert root.find("summary").get("hidden") == "true"
    assert root.find("skills").get("hidden") is None
    order = [ref.get("id") for ref in root.iterfind("layout/order/ref")]
    assert order == ["skills", "summary", "education", "experience"]
    assert [s.tag for s in document.sections(root)] == order
    assert root.find("layout").get("template") == "awesome-cv"
    assert root.find("meta") is None
    records = list(root.iter("entry"))
    assert records and all(r.get("id") for r in records)
    assert any("source" in note for note in result.notes)


def test_profile_urls_are_kept() -> None:
    root, _ = converted(
        legacy(job(), github="https://github.com/x/", linkedin="linkedin.com/in/y")
    )
    github, linkedin = root.findall("header/profile")
    assert (github.get("username"), github.get("url")) == ("x", "https://github.com/x/")
    assert linkedin.get("username") == "y"
    assert linkedin.get("url") == "https://linkedin.com/in/y"


def skills(*categories: str) -> dict:
    return {
        "type": "skills",
        "id": "skills",
        "title": "Skills",
        "groups": [{"category": c, "items": ["x"]} for c in categories],
    }


def test_skill_categories_map_to_kinds() -> None:
    root, _ = converted(
        legacy(
            skills(
                "Programming Languages",
                "DevOps & Cloud",
                "Soft Skills",
                "Frameworks",
                "ML Frameworks",
                "Spoken Languages",
                "Databases",
                "Tooling",
            )
        )
    )
    groups = [(g.tag, g.get("label"), g.get("category")) for g in root.find("skills")]
    assert groups == [
        ("programming_languages", None, None),
        ("cloud", "DevOps & Cloud", None),
        ("group", None, "Soft Skills"),
        ("frameworks", "Frameworks", None),
        ("group", None, "ML Frameworks"),
        ("group", None, "Spoken Languages"),
        ("databases", None, None),
        ("tools", "Tooling", None),
    ]


def test_raw_becomes_list() -> None:
    root, notes = converted(
        legacy(
            {
                "type": "raw",
                "id": "extra",
                "title": "Extra",
                "content": "**Languages**: English\n- Hiking\n\n• Chess\n2. Go\n",
            }
        )
    )
    bullets = [inner(b) for b in root.find("list").findall("bullet")]
    assert bullets == ["<b>Languages</b>: English", "Hiking", "Chess", "Go"]
    assert any("extra" in note for note in notes)


def test_messy_legacy_values() -> None:
    data = legacy(job(location=None, bullets=[None, "x"]), mobile=5551234, quote=None)
    data["sections"].append(
        {"type": "projects", "id": "projects", "title": "P", "entries": []}
    )
    data["sections"].append(
        {"type": "entries", "id": "More-Things", "title": "M", "entries": []}
    )
    root, notes = converted(data)
    assert root.findtext("header/phone") == "5551234"
    assert root.find("header/quote") is None
    assert root.find("experience/entry/location") is None
    assert len(root.findall("experience/entry/bullet")) == 1
    assert len(root.find("projects")) == 0
    assert root.find("entries").get("id") == "more_things"
    assert any("more_things" in note for note in notes)

    summary = {"type": "summary", "title": "S", "bullets": ["x"]}
    assert "no id" in problems(legacy(summary))
    twice = {"type": "entries", "id": "more", "title": "M", "entries": []}
    assert "duplicate" in problems(legacy(twice, twice))
    assert "only one" in problems(legacy(job(), {**job(), "id": "other"}))
    assert "shoe_size" in problems(legacy(job(), shoe_size=44))
    assert "Summer 2021" in problems(legacy(job("Summer 2021")))
    assert "period" in problems(legacy(job(None)))
    assert "mystery" in problems(legacy({"type": "mystery", "id": "m", "title": "M"}))
    assert "url" in problems(legacy(job(url="https://x")))
    # An unquoted "- Coursework: x" is read by YAML as a mapping.
    assert "Coursework" in problems(legacy(job(bullets=[{"Coursework": "x"}])))
    assert "no content" in problems(legacy({**summary, "id": "summary", "bullets": []}))
    assert problems(legacy(job(bullets=["bell \x07"])))
    assert "reserved" in problems(legacy({**job(), "type": "entries", "id": "header"}))
    for broken in ({}, {"sections": "x"}, {"metadata": [], "sections": [3]}, None):
        assert problems(broken)


def test_projects_fields() -> None:
    entry = {"title": "T", "organization": "O", "period": "2020"}
    sections = [
        {"type": kind, "id": kind, "title": kind, "entries": [dict(entry)]}
        for kind in ("projects", "experience", "education")
    ]
    sections.append(
        {
            "type": "projects",
            "id": "projects2",
            "title": "x",
            "entries": [{"title": "Solo", "organization": ""}],
        }
    )
    assert "only one" in problems(legacy(*sections))
    root, _ = converted(legacy(*sections[:3]))
    assert root.findtext("projects/entry/name") == "T"
    assert root.findtext("projects/entry/organization") == "O"
    assert root.findtext("experience/entry/position") == "T"
    assert root.findtext("experience/entry/company") == "O"
    assert root.findtext("education/entry/degree") == "T"
    assert root.findtext("education/entry/institution") == "O"
    solo, _ = converted(legacy(sections[3] | {"id": "projects"}))
    assert solo.find("projects/entry/organization") is None
    assert solo.find("projects/entry/start") is None


def test_renamed_semantic_section_keeps_its_layout() -> None:
    data = legacy({**job(), "id": "work"}, skills("Tools"))
    data["style"] = {
        "section_order": ["skills", "work", "gone"],
        "section_disabled": {"work": True, "gone": True},
    }
    root, notes = converted(data)
    assert [s.get("id") for s in document.sections(root)] == ["skills", "experience"]
    assert root.find("experience").get("hidden") == "true"
    assert any("work" in note for note in notes)
    assert any("gone" in note for note in notes)


@pytest.mark.parametrize(
    "title,lang", [("工作经历", "zh"), ("Experience", "en"), ("Work 经历", "zh")]
)
def test_lang_detection(title, lang) -> None:
    root, _ = converted(legacy({**job(), "title": title}))
    assert root.get("lang") == lang


def test_missing_text_reports_losses() -> None:
    data = legacy(job(bullets=["kept **bold**", "[docs](https://x)"]))
    root, _ = converted(data)
    entry = root.find("experience/entry")
    entry.remove(entry.findall("bullet")[1])
    lost = legacy_import.missing_text(data, root)
    assert any("docs" in item for item in lost)
    assert any("https://x" in item for item in lost)
    assert not any("bold" in item for item in lost)


@pytest.mark.parametrize(
    "markdown,xml",
    [
        ("**Led *Project X* launch**", "<b>Led <i>Project X</i> launch</b>"),
        ("***both*** ways", "<b><i>both</i></b> ways"),
        ("**bold *it***", "<b>bold <i>it</i></b>"),
        ("***a* b**", "<b><i>a</i> b</b>"),
    ],
)
def test_italic_inside_bold(markdown, xml) -> None:
    root, _ = converted(
        legacy(
            {"type": "summary", "id": "summary", "title": "S", "bullets": [markdown]}
        )
    )
    assert inner(root.find("summary/bullet")) == xml


def marked_up() -> dict:
    """Markup in every kind of field the old templates treated differently."""
    entry = job(bullets=["**b**"])
    entry["entries"][0].update(
        title="Engineer *contract* [team](http://t)", organization="**Acme**"
    )
    groups = [{"category": "Tools", "items": ["C* and D*", "**x**"]}]
    return legacy(
        entry, {"type": "skills", "id": "skills", "title": "S", "groups": groups}
    )


def test_markdown_applies_only_where_the_old_pdf_applied_it() -> None:
    root, notes = converted(marked_up())
    entry = root.find("experience/entry")
    assert inner(entry.find("position")) == "Engineer *contract* [team](http://t)"
    assert inner(entry.find("company")) == "<b>Acme</b>"
    assert inner(entry.find("bullet")) == "<b>b</b>"
    assert [inner(i) for i in root.find("skills/tools")] == ["C* and D*", "**x**"]
    assert sum("kept literally" in note for note in notes) == 3


def test_markdown_everywhere_for_importers_that_produce_it() -> None:
    result = legacy_import.convert(marked_up(), "v", markdown_everywhere=True)
    assert result.problems == []
    # The small-caps position takes no formatting, so its Markdown stays literal.
    position = result.root.find("experience/entry/position")
    assert "<" not in inner(position) and "contract" in inner(position)
    assert any("kept literally" in note for note in result.notes)
    assert inner(result.root.findall("skills/tools/item")[1]) == "<b>x</b>"


def test_literal_markers_in_bullets_are_noted() -> None:
    _, notes = converted(legacy(job(bullets=["2 * 3"])))
    assert any("'*' kept literally" in note and "2 * 3" in note for note in notes)


def test_other_profiles_are_kept() -> None:
    root, notes = converted(
        legacy(
            job(),
            stackoverflow="stackoverflow.com/users/502648",
            twitter="someone",
            blog="https://example.com/blog",
            github="octo",
        )
    )
    profiles = [
        (p.get("network"), p.get("username"), p.get("url"))
        for p in root.findall("header/profile")
    ]
    assert profiles == [
        ("github", "octo", "https://github.com/octo"),
        ("stackoverflow", None, "https://stackoverflow.com/users/502648"),
        ("twitter", "someone", None),
        ("blog", None, "https://example.com/blog"),
    ]
    assert any("stackoverflow" in note for note in notes)
    assert "shoe_size" in problems(legacy(job(), shoe_size="44.5"))


def test_unquoted_decimal_period_is_refused() -> None:
    # YAML reads 2020.10 as the number 2020.1, which would become January.
    assert "quote" in problems(legacy(job(yaml.safe_load("2020.10"))))


@pytest.mark.parametrize(
    "style",
    [{"section_order": [["a"]]}, {"section_disabled": 5}, {"section_order": [{}]}],
)
def test_malformed_values_never_crash(style) -> None:
    assert problems({**legacy(job()), "style": style})
    assert problems(legacy({**job(), "type": ["x"]}))


def test_spoken_languages_are_not_programming_languages() -> None:
    spoken = {"category": "Languages", "items": ["English (fluent)", "中文"]}
    code = {"category": "Programming Languages", "items": ["Go"]}
    root, _ = converted(
        legacy(
            {"type": "skills", "id": "skills", "title": "S", "groups": [spoken, code]}
        )
    )
    assert [(g.tag, g.get("category")) for g in root.find("skills")] == [
        ("group", "Languages"),
        ("programming_languages", None),
    ]
