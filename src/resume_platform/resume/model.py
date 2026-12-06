"""A resume as data: what the content is, independent of any template.

Templates, the Markdown preview and vector search read this model, never the
XML or each other.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlparse

from lxml import etree

from .document import sections

#: Record fields that may carry inline formatting.
INLINE_FIELDS = frozenset(
    {"position", "company", "organization", "name", "degree", "institution", "title"}
)
DATE_FIELDS = frozenset({"start", "end", "date", "expires"})
#: Child elements that repeat inside a record (``stack`` wraps its items).
LIST_FIELDS = frozenset({"stack", "course", "author"})
RECORD_ELEMENTS = frozenset({"entry", "cert", "award", "publication", "language"})


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Styled:
    kind: Literal["b", "i", "code"]
    children: tuple[Run, ...]


@dataclass(frozen=True)
class Link:
    href: str
    children: tuple[Run, ...]


Run = Text | Styled | Link
Inline = tuple[Run, ...]


@dataclass(frozen=True)
class PartialDate:
    year: int
    month: int | None = None
    day: int | None = None


@dataclass(frozen=True)
class Present:
    """The end of something that is still going on."""


PRESENT = Present()
Value = Inline | str | PartialDate | Present


@dataclass(frozen=True)
class Record:
    tag: str
    id: str | None
    fields: Mapping[str, Value]
    bullets: tuple[Inline, ...] = ()
    lists: Mapping[str, tuple[Inline | str, ...]] = field(default_factory=dict)
    attrs: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SkillGroup:
    kind: str
    label: str | None
    category: str | None
    items: tuple[Inline, ...]


@dataclass(frozen=True)
class Section:
    type: str
    id: str
    title: str
    hidden: bool = False
    bullets: tuple[Inline, ...] = ()
    groups: tuple[SkillGroup, ...] = ()
    items: tuple[Inline | str, ...] = ()
    records: tuple[Record, ...] = ()


@dataclass(frozen=True)
class Profile:
    network: str
    username: str | None
    url: str | None


@dataclass(frozen=True)
class Header:
    first_name: str
    last_name: str
    fields: Mapping[str, str]
    location: Mapping[str, str]
    profiles: tuple[Profile, ...]


@dataclass(frozen=True)
class Layout:
    template: str
    order: tuple[str, ...]
    options: Mapping[str, str]


@dataclass(frozen=True)
class Meta:
    fields: Mapping[str, str]
    contact: Mapping[str, str]


@dataclass(frozen=True)
class Resume:
    lang: str
    meta: Meta
    header: Header
    layout: Layout
    sections: tuple[Section, ...]


def plain(value: Inline | str) -> str:
    """The text of ``value`` without markup."""
    if isinstance(value, str):
        return value
    return "".join(
        run.text if isinstance(run, Text) else plain(run.children) for run in value
    )


def parse_date(text: str) -> PartialDate | Present:
    if text == "present":
        return PRESENT
    return PartialDate(*(int(part) for part in text.split("-")))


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


def _format_date(value: PartialDate | Present, chinese: bool) -> str:
    if isinstance(value, Present):
        return "至今" if chinese else "Present"
    if chinese:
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
    chinese = lang.split("-")[0] == "zh"
    shown = [_format_date(v, chinese) for v in (start, end) if v is not None]
    return " – ".join(dict.fromkeys(shown))


def record_path(section_id: str, record: Record) -> str:
    return f"{section_id}/{record.tag}[@id='{record.id}']"


def _inline(element: etree._Element) -> Inline:
    runs: list[Run] = []
    if element.text:
        runs.append(Text(element.text))
    for child in element:
        if child.tag == "a":
            runs.append(Link(child.get("href"), _inline(child)))
        else:
            runs.append(Styled(child.tag, _inline(child)))
        if child.tail:
            runs.append(Text(child.tail))
    return tuple(runs)


def _texts(elements) -> dict[str, str]:
    """Tag -> text for simple child elements."""
    return {el.tag: el.text or "" for el in elements if len(el) == 0}


def _record(element: etree._Element) -> Record:
    attrs = {k: v for k, v in element.attrib.items() if k != "id"}
    if element.tag == "language":
        return Record("language", None, {"name": element.text or ""}, attrs=attrs)
    fields: dict[str, Value] = {}
    bullets: list[Inline] = []
    lists: dict[str, tuple[Inline | str, ...]] = {}
    for child in element:
        if child.tag == "bullet":
            bullets.append(_inline(child))
        elif child.tag == "stack":
            lists["stack"] = tuple(item.text or "" for item in child)
        elif child.tag in LIST_FIELDS:
            lists[child.tag] = (*lists.get(child.tag, ()), child.text or "")
        elif child.tag in INLINE_FIELDS:
            fields[child.tag] = _inline(child)
        elif child.tag in DATE_FIELDS:
            fields[child.tag] = parse_date(child.text)
        else:
            fields[child.tag] = child.text or ""
    return Record(element.tag, element.get("id"), fields, tuple(bullets), lists, attrs)


def _section(element: etree._Element) -> Section:
    bullets: list[Inline] = []
    groups: list[SkillGroup] = []
    items: list[str] = []
    records: list[Record] = []
    for child in element:
        if element.tag == "skills":
            groups.append(
                SkillGroup(
                    child.tag,
                    child.get("label"),
                    child.get("category"),
                    tuple(_inline(item) for item in child),
                )
            )
        elif child.tag == "bullet":
            bullets.append(_inline(child))
        elif child.tag in RECORD_ELEMENTS:
            records.append(_record(child))
        else:
            items.append(child.text or "")
    return Section(
        element.tag,
        element.get("id"),
        element.get("title"),
        element.get("hidden") in ("true", "1"),
        tuple(bullets),
        tuple(groups),
        tuple(items),
        tuple(records),
    )


def from_xml(root: etree._Element) -> Resume:
    """The model of a validated resume document."""
    meta = root.find("meta")
    meta_children = [] if meta is None else list(meta)
    contact = [] if meta is None else meta.findall("contact/*")
    header = root.find("header")
    simple = _texts(el for el in header if el.tag not in ("location", "profile"))
    layout = root.find("layout")
    order = tuple(ref.get("id") for ref in layout.iterfind("order/ref"))
    by_id = {el.get("id"): el for el in sections(root)}
    return Resume(
        lang=root.get("lang"),
        meta=Meta(
            _texts(el for el in meta_children if el.tag != "contact"),
            _texts(contact),
        ),
        header=Header(
            simple.pop("first_name"),
            simple.pop("last_name"),
            simple,
            _texts(header.findall("location/*")),
            tuple(
                Profile(p.get("network"), p.get("username"), p.get("url"))
                for p in header.findall("profile")
            ),
        ),
        layout=Layout(
            layout.get("template"),
            order,
            {o.get("name"): o.get("value") for o in layout.findall("option")},
        ),
        sections=tuple(_section(by_id[section_id]) for section_id in order),
    )


#: network -> (domain, path segment that precedes the handle)
_PROFILE_SITES = {"github": ("github.com", ""), "linkedin": ("linkedin.com", "in")}


def profile_handle(network: str, value: str) -> str:
    """The account name in ``value``, which may be a handle or a profile URL."""
    raw = value.strip()
    domain, prefix = _PROFILE_SITES.get(network, ("", ""))
    if not raw or not domain:
        return raw
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    if not parsed.netloc.lower().endswith(domain):
        return raw
    segments = [part for part in parsed.path.split("/") if part]
    if not segments:
        return raw
    if not prefix:
        return segments[0]
    if segments[0].lower() == prefix and len(segments) >= 2:
        return segments[1]
    return segments[-1]


def profile_url(network: str, value: str) -> str | None:
    """A profile URL for ``value``, if the network's address form is known."""
    raw = value.strip()
    domain, prefix = _PROFILE_SITES.get(network, ("", ""))
    if "://" in raw:
        return raw
    if not domain:
        return None
    if domain in raw.lower():
        return f"https://{raw}"
    return "/".join(part for part in (f"https://{domain}", prefix, raw) if part)
