"""Render the resume data model to a LaTeX document.

Python turns the model into escaped LaTeX values; the template package under
``templates/<name>/`` only lays them out. Content the template's manifest does
not print is reported as a warning, never dropped silently.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from jinja2 import Environment, FileSystemLoader

from . import template_manifest
from .paths import template_dir
from .resume.model import (
    Inline,
    Link,
    PartialDate,
    Present,
    Record,
    Resume,
    Section,
    Styled,
    Text,
    plain,
    profile_handle,
)
from .template_manifest import Manifest

_ESCAPES = str.maketrans(
    {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "$": r"\$",
        "#": r"\#",
        "%": r"\%",
        "&": r"\&",
        "_": r"\_",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
        "\r": " ",
        "\n": " ",
        "×": r"$\times$",
        "•": r"\textbullet{}",
        "…": r"\ldots{}",
        "·": r"\textperiodcentered{}",
        "–": "--",
        "—": "---",
        "−": "-",
        "‑": "-",  # non-breaking hyphen
        "“": "``",
        "”": "''",
        "‘": "`",
        "’": "'",
    }
)
# Characters hyperref accepts in an address when escaped like this; the others
# that TeX would read are percent-encoded.
_URL_ESCAPES = str.maketrans(
    {"%": r"\%", "#": r"\#", "&": r"\&", "_": r"\_"}
    | {char: rf"\%{ord(char):02X}" for char in ' \\{}^$"\n\r\t'}
)
_STYLES = {"b": r"\textbf", "i": r"\textit", "code": r"\texttt"}
_MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]
_LOCATION_PARTS = ("address", "postal_code", "city", "region", "country_code")


@dataclass
class RenderResult:
    latex: str
    warnings: list[str] = field(default_factory=list)


def escape_tex(text: str) -> str:
    return str(text).translate(_ESCAPES)


def _escape_url(url: str) -> str:
    return url.translate(_URL_ESCAPES)


def inline_latex(value: Inline | str) -> str:
    if isinstance(value, str):
        return escape_tex(value)
    parts = []
    for run in value:
        if isinstance(run, Text):
            parts.append(escape_tex(run.text))
        elif isinstance(run, Styled):
            parts.append(f"{_STYLES[run.kind]}{{{inline_latex(run.children)}}}")
        elif isinstance(run, Link):
            label = inline_latex(run.children)
            parts.append(rf"\href{{{_escape_url(run.href)}}}{{{label}}}")
    return "".join(parts)


def _section_title(title: str) -> str:
    """awesome-cv colours a title's first three tokens by taking them as three
    arguments: a shorter title would not compile and a space would be skipped.
    Each of the three is therefore passed as its own group."""
    head = [*title[:3], "", "", ""][:3]
    return "".join(f"{{{escape_tex(c)}}}" for c in head) + escape_tex(title[3:])


def _format_date(value: PartialDate | Present, lang: str, present: str) -> str:
    if isinstance(value, Present):
        return present
    if lang.split("-")[0] == "zh":
        parts = [value.year, value.month, value.day]
        return ".".join(
            str(part) if index == 0 else f"{part:02d}"
            for index, part in enumerate(parts)
            if part is not None
        )
    if value.month is None:
        return str(value.year)
    month = _MONTHS[value.month - 1]
    if value.day is None:
        return f"{month} {value.year}"
    return f"{month} {value.day}, {value.year}"


def format_dates(
    start: PartialDate | Present | None,
    end: PartialDate | Present | None,
    lang: str,
) -> str:
    """``Mar 2020 – Present`` / ``2020.03 – 至今``; either side may be absent."""
    present = "至今" if lang.split("-")[0] == "zh" else "Present"
    shown = [
        _format_date(value, lang, present)
        for value in (start, end)
        if value is not None
    ]
    return " – ".join(dict.fromkeys(shown))


def _has_content(value: object) -> bool:
    return bool(plain(value)) if isinstance(value, (str, tuple)) else value is not None


class _Renderer:
    def __init__(self, resume: Resume, manifest: Manifest) -> None:
        self.resume = resume
        self.manifest = manifest
        self.headings = manifest.headings_for(resume.lang)
        options = {**manifest.options, **resume.layout.options}
        self.show_stack = options.get("show_stack") == "true"
        self.warnings: dict[str, None] = {}  # ordered and without repeats

    def warn(self, message: str) -> None:
        self.warnings[f"{self.manifest.name} {message}"] = None

    def check_printed(self, section_type: str, names: Iterable[str]) -> None:
        printed = self.manifest.printed.get(section_type)
        for name in names:
            if printed is not None and name not in printed:
                self.warn(f"does not print {section_type}/{name}")

    # --- header --------------------------------------------------------------

    def header(self) -> dict:
        header = self.resume.header
        allowed = self.manifest.header_fields
        for name, value in header.fields.items():
            if value and name not in allowed:
                self.warn(f"does not print header/{name}")
        values = {k: v for k, v in header.fields.items() if v and k in allowed}
        location = ", ".join(
            header.location[part]
            for part in _LOCATION_PARTS
            if header.location.get(part)
        )
        homepage = values.get("url", "")
        homepage = homepage.split("://", 1)[-1].rstrip("/")
        commands = [
            ("position", values.get("label", "")),
            ("address", location),
            ("mobile", values.get("phone", "")),
            ("email", values.get("email", "")),
            ("homepage", homepage),
        ]
        for profile in header.profiles:
            network = profile.network.lower()
            if f"profile/{network}" not in allowed:
                self.warn(f"does not print header/profile/{profile.network}")
                continue
            handle = profile.username or profile_handle(network, profile.url or "")
            commands.append((network, handle))
        commands = [(name, escape_tex(value)) for name, value in commands if value]
        full_name = " ".join(n for n in (header.first_name, header.last_name) if n)
        return {
            "first_name": escape_tex(header.first_name),
            "last_name": escape_tex(header.last_name),
            "full_name": escape_tex(full_name),
            "commands": commands,
            "quote": escape_tex(values.get("quote", "")),
            "visible": bool(full_name or commands),
        }

    # --- sections ------------------------------------------------------------

    def entry(self, section: Section, record: Record) -> dict:
        fields = record.fields

        def value(name: str) -> str:
            return inline_latex(fields.get(name, ""))

        if section.type == "experience":
            position, title = value("position"), value("company")
        elif section.type == "volunteering":
            position, title = value("position"), value("organization")
        elif section.type == "projects":
            position, title = value("organization"), value("name")
        elif section.type == "education":
            position = ", ".join(p for p in (value("degree"), value("area")) if p)
            title = value("institution")
        else:
            position, title = value("title"), value("organization")

        items = []
        if value("score"):
            items.append(value("score"))
        courses = record.lists.get("course")
        if courses:
            listed = ", ".join(map(inline_latex, courses))
            items.append(f"{escape_tex(self.headings['courses'])}: {listed}")
        items.extend(map(inline_latex, record.bullets))
        stack = record.lists.get("stack")
        if stack and self.show_stack:
            listed = ", ".join(map(inline_latex, stack))
            items.append(f"{escape_tex(self.headings['stack'])}: {listed}")
        dates = format_dates(fields.get("start"), fields.get("end"), self.resume.lang)
        return {
            "position": position,
            "title": title,
            "location": value("location"),
            "dates": escape_tex(dates),
            "items": items,
        }

    def honor(self, record: Record) -> tuple[str, str, str, str]:
        fields = record.fields
        name = fields.get("name") or fields.get("title", "")
        issuer = fields.get("issuer") or fields.get("awarder", "")
        date = format_dates(fields.get("date"), None, self.resume.lang)
        return (
            inline_latex(name),
            inline_latex(issuer),
            inline_latex(fields.get("location", "")),
            escape_tex(date),
        )

    def publication(self, record: Record) -> str:
        fields = record.fields
        name = inline_latex(fields.get("name", ""))
        url = fields.get("url")
        if url:
            name = rf"\href{{{_escape_url(url)}}}{{{name}}}"
        date = format_dates(fields.get("date"), None, self.resume.lang)
        published = ", ".join(
            part
            for part in (inline_latex(fields.get("publisher", "")), escape_tex(date))
            if part
        )
        authors = ", ".join(map(inline_latex, record.lists.get("author", ())))
        sentences = [part.rstrip(".") for part in (authors, name, published) if part]
        return " ".join(f"{sentence}." for sentence in sentences)

    def rows(self, layout: str, section: Section) -> list:
        if layout == "bullets":
            rows = [*section.bullets, *section.items]
            return [inline_latex(row) for row in rows]
        if layout == "interests":
            return [inline_latex(item) for item in section.items]
        if layout == "skills":
            return [
                (
                    escape_tex(
                        group.category or group.label or self.headings[group.kind]
                    ),
                    ", ".join(map(inline_latex, group.items)),
                )
                for group in section.groups
            ]
        if layout == "languages":
            return [
                (
                    inline_latex(record.fields["name"]),
                    escape_tex(self.headings.get(record.attrs.get("fluency"), "")),
                )
                for record in section.records
            ]
        build = {
            "honors": self.honor,
            "publications": self.publication,
            "entries": lambda record: self.entry(section, record),
        }[layout]
        return [build(record) for record in section.records]

    def section(self, env: Environment, section: Section) -> str | None:
        layout = self.manifest.layouts.get(section.type)
        if layout is None:
            layout = "entries" if section.records else "bullets"
            self.warn(f"has no layout for {section.type}; using {layout}")
        for record in section.records:
            used = [
                *(name for name, value in record.fields.items() if _has_content(value)),
                *record.lists,
                *record.attrs,
            ]
            if record.bullets:
                used.append("bullet")
            self.check_printed(section.type, used)
        rows = self.rows(layout, section)
        if not rows:
            return None  # an empty LaTeX list environment does not compile
        return env.get_template(f"sections/{layout}.tex.j2").render(
            title=_section_title(section.title), rows=rows, entries=rows
        )


def _environment(template: str) -> Environment:
    """Jinja with delimiters that cannot be confused with LaTeX."""
    return Environment(
        loader=FileSystemLoader(template_dir(template)),
        autoescape=False,
        variable_start_string="(((",
        variable_end_string=")))",
        block_start_string="((*",
        block_end_string="*))",
        comment_start_string="((#",
        comment_end_string="#))",
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def render(resume: Resume) -> RenderResult:
    manifest = template_manifest.load(resume.layout.template)
    renderer = _Renderer(resume, manifest)
    env = _environment(manifest.name)
    header = renderer.header()
    sections = [
        renderer.section(env, section)
        for section in resume.sections
        if not section.hidden
    ]
    latex = env.get_template("main.tex.j2").render(
        header=header, sections=[s for s in sections if s]
    )
    return RenderResult(latex, list(renderer.warnings))
