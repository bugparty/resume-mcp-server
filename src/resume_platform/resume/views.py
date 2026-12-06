"""Read-only views of a version: a Markdown preview and the section list.

Both read the data model. The preview shows all content of the visible
sections, whatever the template would print.
"""

from __future__ import annotations

from typing import Any

from resume_platform import template_manifest

from .model import (
    Inline,
    Link,
    Record,
    Resume,
    Section,
    Styled,
    Text,
    format_dates,
)
from .repository import load_model

_MARKERS = {"b": "**", "i": "*", "code": "`"}
#: section type -> the record fields that make up its heading, in order
_HEADINGS = {
    "experience": ("position", "company"),
    "volunteering": ("position", "organization"),
    "projects": ("name", "organization"),
    "education": ("degree", "institution"),
    "entries": ("title", "organization"),
    "certifications": ("name", "issuer"),
    "awards": ("title", "awarder"),
}


def _markdown(value: Inline | str) -> str:
    if isinstance(value, str):
        return value
    parts = []
    for run in value:
        if isinstance(run, Text):
            parts.append(run.text)
        elif isinstance(run, Styled):
            marker = _MARKERS[run.kind]
            parts.append(f"{marker}{_markdown(run.children)}{marker}")
        elif isinstance(run, Link):
            parts.append(f"[{_markdown(run.children)}]({run.href})")
    return "".join(parts)


def _dates(record: Record, lang: str) -> str:
    fields = record.fields
    return format_dates(
        fields.get("start", fields.get("date")), fields.get("end"), lang
    )


def _entry(section: Section, record: Record) -> list[str]:
    fields = record.fields
    heading_fields = _HEADINGS[section.type]
    names = [_markdown(fields.get(name, "")) for name in heading_fields]
    if fields.get("area"):
        names[0] = f"{names[0]}, {fields['area']}"
    heading = "### " + " — ".join(name for name in names if name)
    if fields.get("location"):
        heading += f" ({fields['location']})"
    dates = _dates(record, "en")
    if dates:
        heading += f" | {dates}"
    lines = [heading]
    shown = {*heading_fields, "area", "location", "start", "end"}
    for name, value in fields.items():
        if name not in shown and value:
            lines.append(f"{name.replace('_', ' ').capitalize()}: {_markdown(value)}")
    if record.lists.get("course"):
        lines.append("Coursework: " + ", ".join(record.lists["course"]))
    lines.extend(f"- {_markdown(bullet)}" for bullet in record.bullets)
    if record.lists.get("stack"):
        lines.append("Stack: " + ", ".join(record.lists["stack"]))
    return lines


def _listed_record(section: Section, record: Record) -> list[str]:
    """One line for a certification or an award, plus any detail below it."""
    fields = record.fields
    heading_fields = _HEADINGS[section.type]
    names = [_markdown(fields.get(name, "")) for name in heading_fields]
    line = "- " + " — ".join(name for name in names if name)
    dates = _dates(record, "en")
    if dates:
        line += f" ({dates})"
    details = [
        f"  {name.replace('_', ' ')}: {format_dates(value, None, 'en')}"
        if name == "expires"
        else f"  {_markdown(value)}"
        for name, value in fields.items()
        if name not in (*heading_fields, "date") and value
    ]
    return [line, *details]


def _publication(record: Record) -> str:
    fields = record.fields
    parts = [
        ", ".join(record.lists.get("author", ())),
        _markdown(fields.get("name", "")),
        fields.get("publisher", ""),
        _dates(record, "en"),
        fields.get("url", ""),
        fields.get("summary", ""),
    ]
    return "- " + ". ".join(part.rstrip(".") for part in parts if part)


def _section(resume: Resume, section: Section) -> str:
    headings = template_manifest.load(resume.layout.template).headings_for("en")
    lines = [f"## {section.title}"]
    lines.extend(f"- {_markdown(bullet)}" for bullet in section.bullets)
    for group in section.groups:
        name = group.category or group.label or headings[group.kind]
        lines.append(f"- {name}: " + ", ".join(map(_markdown, group.items)))
    if section.items:
        lines.append(", ".join(map(_markdown, section.items)))
    for record in section.records:
        if record.tag == "language":
            fluency = headings.get(record.attrs.get("fluency"), "")
            name = _markdown(record.fields["name"])
            lines.append(f"- {name}: {fluency}" if fluency else f"- {name}")
        elif record.tag == "publication":
            lines.append(_publication(record))
        elif record.tag in ("cert", "award"):
            lines.extend(_listed_record(section, record))
        else:
            lines.extend([*_entry(section, record), ""])
    return "\n".join(lines).strip()


def render_resume_markdown(version_name: str) -> str:
    """Markdown preview of a version: header, then visible sections in order."""
    resume = load_model(version_name)
    header = resume.header
    name = f"{header.first_name} {header.last_name}".strip()
    location = ", ".join(value for value in header.location.values() if value)
    contact = [
        f"# {name}" if name else "",
        header.fields.get("label", ""),
        location,
        *(header.fields.get(key, "") for key in ("email", "phone", "url")),
        *(profile.url or profile.username or "" for profile in header.profiles),
        header.fields.get("quote", ""),
    ]
    blocks = ["\n".join(line for line in contact if line)]
    blocks.extend(
        _section(resume, section) for section in resume.sections if not section.hidden
    )
    return "\n\n".join(filter(None, blocks))


def list_sections(version_name: str) -> list[dict[str, Any]]:
    """Every section in order, with how many records it holds."""
    return [
        {
            "id": section.id,
            "type": section.type,
            "title": section.title,
            "hidden": section.hidden,
            "records": sum(
                map(
                    len,
                    (section.records, section.bullets, section.groups, section.items),
                )
            ),
        }
        for section in load_model(version_name).sections
    ]
