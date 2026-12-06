"""awesome-cv LaTeX rendered from the data model. Nothing is compiled here."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from resume_platform import latex_renderer, page_preview, template_manifest
from resume_platform.latex_renderer import escape_tex, format_dates, inline_latex
from resume_platform.paths import EXAMPLE_RESUME_PATH
from resume_platform.resume import document, model
from resume_platform.resume.model import PRESENT, Link, PartialDate, Text

FIXTURES = Path(__file__).parent / "fixtures" / "test_data" / "resumes"


def load(path: Path = EXAMPLE_RESUME_PATH, lang: str = "en") -> model.Resume:
    resume = model.from_xml(document.parse(path.read_bytes()))
    return dataclasses.replace(resume, lang=lang)


def build(sections: str, order: str, header: str = "", lang: str = "en"):
    refs = "".join(f'<ref id="{name}"/>' for name in order.split())
    return latex_renderer.render(
        model.from_xml(
            document.parse(
                f'<resume lang="{lang}"><header><first_name>A</first_name>'
                f"<last_name>B</last_name>{header}</header>"
                f'<layout template="awesome-cv"><order>{refs}</order></layout>'
                f"{sections}</resume>"
            )
        )
    )


def section_title(title: str) -> str:
    """The class colours three arguments, so the first three characters are
    each passed as one, padded when the title is shorter."""
    head = [*title[:3], "", "", ""][:3]
    return "".join(f"{{{escape_tex(c)}}}" for c in head) + escape_tex(title[3:])


def test_every_section_type_renders() -> None:
    resume = load()
    latex = latex_renderer.render(resume).latex

    for section in resume.sections:
        heading = rf"\cvsection{{{section_title(section.title)}}}"
        assert (heading in latex) is not section.hidden, section.id
    assert "Latency Budgets" not in latex
    assert r"\cvhonor{Solutions Architect}{AWS}{}{May 2024}" in latex
    assert r"\cvhonor{Engineering Excellence}{Acme}{Remote}{2023}" in latex
    assert r"{Programming Languages}" in latex
    assert r"{DevOps \& Cloud}" in latex
    assert r"{Python, \textbf{C++}}" in latex
    assert r"\item {Stack: Go, Kubernetes}" in latex
    # The position is printed under the company, as before.
    assert (
        "{Engineer --- Infra}\n    {\\href{https://acme.example.com}{Acme (Labs)}}"
        in latex
    )
    assert "{M.S., Computer Engineering}" in latex
    assert r"\item {GPA 3.9/4.0}" in latex
    assert r"\item {Coursework: Operating Systems, High Performance Computing}" in latex
    assert r"{English}" in latex and r"{Native}" in latex
    assert "Cycling, Film photography" in latex
    assert (
        r"T. User, J. Roe. \href{https://example.com/paper}"
        "{Queues That Do Not Surprise You}. Example Conference, Nov 2022." in latex
    )

    without = dataclasses.replace(
        resume,
        layout=dataclasses.replace(resume.layout, options={"show_stack": "false"}),
    )
    assert "Stack:" not in latex_renderer.render(without).latex


def test_sections_render_in_order() -> None:
    latex = latex_renderer.render(load()).latex
    positions = [
        latex.index(rf"\cvsection{{{section_title(title)}}}")
        for title in ("Summary", "Work Experience", "Projects", "Volunteering")
    ]
    assert positions == sorted(positions)


def test_inline_and_dates() -> None:
    latex = latex_renderer.render(load()).latex
    assert r"\textbf{40\%}" in latex
    assert r"\texttt{io\_uring}" in latex
    assert r"\textit{on-call}" in latex
    assert "Mar 2020 -- Present" in latex
    assert "2020.03 -- 至今" in latex_renderer.render(load(lang="zh")).latex


@pytest.mark.parametrize(
    "start,end,lang,expected",
    [
        (PartialDate(2020, 3), PRESENT, "en", "Mar 2020 – Present"),
        (PartialDate(2020), None, "en", "2020"),
        (None, PartialDate(2020, 3, 5), "en", "Mar 5, 2020"),
        (PartialDate(2020, 3), PartialDate(2020, 3), "en", "Mar 2020"),
        (PartialDate(2020, 3), PRESENT, "zh", "2020.03 – 至今"),
        (PartialDate(2020, 3, 5), None, "zh-CN", "2020.03.05"),
        (None, None, "en", ""),
    ],
)
def test_format_dates(start, end, lang, expected) -> None:
    assert format_dates(start, end, lang) == expected


def test_special_characters_render_literally() -> None:
    title = "R&D 50% #1 ~x_y \\ {}"
    assert escape_tex(title) == (
        r"R\&D 50\% \#1 \textasciitilde{}x\_y \textbackslash{} \{\}"
    )
    assert escape_tex("$^") == r"\$\textasciicircum{}"
    assert escape_tex("2–3× · a\nb") == r"2--3$\times$ \textperiodcentered{} a b"
    assert escape_tex("中文") == "中文"
    link = Link("https://x/a_b?q=1&r=%20#f~g {x}\\", (Text("a_b"),))
    assert inline_latex((link,)) == (
        r"\href{https://x/a\_b?q=1\&r=\%20\#f~g\%20\%7Bx\%7D\%5C}{a\_b}"
    )


def test_special_characters_are_escaped_in_every_place() -> None:
    nasty = "a&amp;b_c%d#e"
    safe = r"a\&b\_c\%d\#e"
    result = build(
        f'<experience id="experience" title="{nasty}"><entry id="aa">'
        f"<position>{nasty}</position><company>{nasty}</company>"
        f"<location>{nasty}</location><start>2020</start>"
        f"<stack><item>{nasty}</item></stack><bullet>{nasty}</bullet></entry>"
        "</experience>"
        f'<skills id="skills" title="S"><group category="{nasty}">'
        f"<item>{nasty}</item></group></skills>"
        f'<interests id="interests" title="I"><item>{nasty}</item></interests>',
        "experience skills interests",
        header=f"<label>{nasty}</label><quote>{nasty}</quote>",
    )
    assert "a&b" not in result.latex
    assert result.latex.count(safe) == 10
    assert rf"\cvsection{{{section_title('a&b_c%d#e')}}}" in result.latex


def test_header() -> None:
    latex = build(
        "",
        "",
        header="<label>Engineer</label><email>a@b.c</email><phone>+1 555</phone>"
        "<url>https://me.example.com/x_y/</url>"
        "<location><address>1 Market St</address><city>SF</city></location>"
        '<profile network="github" username="octo"/>'
        '<profile network="LinkedIn" url="https://www.linkedin.com/in/slug/"/>',
    ).latex
    for line in (
        r"\name{A}{B}",
        r"\position{Engineer}",
        r"\mobile{+1 555}",
        r"\email{a@b.c}",
        r"\homepage{me.example.com/x\_y}",
        r"\address{1 Market St, SF}",
        r"\github{octo}",
        r"\linkedin{slug}",
        r"\makecvheader[C]",
    ):
        assert line in latex, line


def test_empty_sections_and_fields_leave_no_broken_environments() -> None:
    latex = build(
        '<experience id="experience" title="Work"/>'
        '<skills id="skills" title="S"/>'
        '<projects id="projects" title="P"><entry id="aa"><name>Solo</name></entry>'
        "</projects>",
        "experience skills projects",
    ).latex
    assert r"\cvsection{Work}" not in latex and r"\cvsection{S}" not in latex
    assert "{Solo}" in latex
    assert r"\begin{cvitems}" not in latex


def test_warnings_for_unprinted_content() -> None:
    for name in ("resume", "resume_tesla_ml_performance_intern"):
        assert latex_renderer.render(load(FIXTURES / f"{name}.xml")).warnings == []

    warnings = latex_renderer.render(load()).warnings
    for path in (
        "experience/url",
        "experience/description",
        "projects/role",
        "certifications/expires",
        "awards/summary",
        "header/image",
    ):
        assert f"awesome-cv does not print {path}" in warnings
    assert len(warnings) == len(set(warnings))
    # Hidden on purpose, so nothing in it is "missing".
    assert not any("entries/" in warning for warning in warnings)

    profile = build("", "", header='<profile network="mastodon" username="x"/>')
    assert profile.warnings == ["awesome-cv does not print header/profile/mastodon"]


def test_section_without_a_layout_falls_back(monkeypatch) -> None:
    manifest = template_manifest.load("awesome-cv")
    layouts = {k: v for k, v in manifest.layouts.items() if k != "interests"}
    monkeypatch.setattr(
        template_manifest,
        "load",
        lambda name: dataclasses.replace(manifest, layouts=layouts),
    )
    result = build(
        '<interests id="interests" title="I"><item>Chess</item></interests>',
        "interests",
    )
    assert r"\item {Chess}" in result.latex
    assert any("no layout for interests" in warning for warning in result.warnings)


def test_geometry_present() -> None:
    margins = page_preview.parse_margins(latex_renderer.render(load()).latex)
    assert margins == page_preview.Margins(left=1.4, top=0.8, right=1.4, bottom=1.8)


@pytest.mark.parametrize(
    "title,expected",
    [
        ("", "{}{}{}"),
        ("P", "{P}{}{}"),
        ("技能", "{技}{能}{}"),
        ("My Work", "{M}{y}{ }Work"),
        ("A×B test", r"{A}{$\times$}{B} test"),
    ],
)
def test_section_titles_survive_the_class_title_colouring(title, expected) -> None:
    """A shorter title failed to compile, and a space among the first three
    characters was swallowed."""
    latex = build(f'<list id="a" title="{title}"><bullet>x</bullet></list>', "a").latex
    assert f"\\cvsection{{{expected}}}" in latex


def test_interests_start_below_the_section_rule() -> None:
    """Without a paragraph break the line was set beside the section title."""
    latex = latex_renderer.render(load()).latex
    assert "Interests" not in latex.split(r"\begin{cvparagraph}")[1]
    assert f"{section_title('Interests')}}}\n\n\\begin{{cvparagraph}}" in latex


def test_tilde_survives_in_header_link_targets() -> None:
    header = (
        "<email>a~b@c.d</email><url>http://x.edu/~jdoe</url>"
        '<profile network="linkedin" username="j~d"/>'
    )
    latex = build("", "", header).latex
    assert r"\email{a\string~b@c.d}" in latex
    assert r"\homepage{x.edu/\string~jdoe}" in latex
    assert r"\linkedin{j\string~d}" in latex


def test_empty_sections_are_warned_about() -> None:
    resume = build('<experience id="experience" title="W"/>', "experience")
    warnings = resume.warnings
    assert any("empty section experience" in warning for warning in warnings)
