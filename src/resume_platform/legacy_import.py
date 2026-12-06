"""Convert legacy resumes (the old YAML shape, as plain dicts) to resume XML.

Used by the migration of stored YAML versions and by the LaTeX importer.
Whatever cannot be placed in the new format is reported as a problem, and then
no document is produced: nothing is guessed and nothing is dropped silently.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

from . import template_manifest
from .resume import document, ids
from .resume.model import profile_handle, profile_url

TEMPLATE = "awesome-cv"

# Legacy header key -> where it goes. "location/address" is nested.
HEADER_KEYS = {
    "first_name": "first_name",
    "last_name": "last_name",
    "position": "label",
    "email": "email",
    "mobile": "phone",
    "homepage": "url",
    "photo": "image",
    "address": "location/address",
    "quote": "quote",
}
HEADER_ORDER = (
    "first_name",
    "last_name",
    "label",
    "email",
    "phone",
    "url",
    "image",
)
PROFILE_KEYS = ("github", "linkedin")
#: Header keys kept as further profiles, as is any value that is a web address.
OTHER_NETWORKS = frozenset(
    [
        "bitbucket",
        "gitlab",
        "googlescholar",
        "kaggle",
        "leetcode",
        "mastodon",
        "medium",
        "orcid",
        "reddit",
        "stackoverflow",
        "twitter",
        "x",
    ]
)

#: section type -> (element for the legacy ``title``, for ``organization``)
ENTRY_FIELDS = {
    "experience": ("position", "company"),
    "projects": ("name", "organization"),
    "education": ("degree", "institution"),
    "entries": ("title", "organization"),
}
#: (section kind, element) the template sets in small caps; the schema allows no
#: formatting in them, so Markdown there stays literal.
PLAIN_ENTRY_TAGS = frozenset(
    {
        ("experience", "position"),
        ("education", "degree"),
        ("entries", "title"),
        ("projects", "organization"),
    }
)
#: Entry types in which the organization element may be left out.
OPTIONAL_ORGANIZATION = frozenset({"projects", "entries"})
SECTION_KEYS = {
    "summary": ("bullets",),
    "skills": ("groups",),
    "raw": ("content",),
    **dict.fromkeys(ENTRY_FIELDS, ("entries",)),
}
# Checked in this order; a category takes the first kind that matches and is
# still free.
SKILL_KEYWORDS = (
    ("programming_languages", ("programming", "language")),
    ("frameworks", ("framework", "librar")),
    ("cloud", ("cloud", "devops", "infrastructure")),
    ("databases", ("database",)),
    ("tools", ("tool",)),
)

#: Items that show a "Languages" group lists spoken ones.
_SPOKEN = re.compile(
    r"\b(?:arabic|cantonese|chinese|english|french|german|hindi|italian|japanese|"
    r"korean|mandarin|portuguese|russian|spanish)\b|[中英日法德韩俄]文|[汉英日法德韩俄]语",
    re.IGNORECASE,
)
_CJK = re.compile(r"[㐀-䶿一-鿿぀-ヿ가-힯]")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_LIST_MARKER = re.compile(r"^(?:[-*•+]|\d+\.)\s+")
_WEB_ADDRESS = re.compile(r"https?://\S+|[\w-]+(?:\.[\w-]+)+/\S*")

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        1,
    )
    for name in names
}
_DATE_FORMS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?P<y>\d{4})",
        r"(?P<y>\d{4})[./-](?P<m>\d{1,2})(?:[./-](?P<d>\d{1,2}))?",
        r"(?P<y>\d{4})\s*年(?:\s*(?P<m>\d{1,2})\s*月(?:\s*(?P<d>\d{1,2})\s*日)?)?",
        r"(?P<m>\d{1,2})[./](?P<y>\d{4})",
        r"(?P<month>[a-z]+)\.?,?\s*(?:(?P<d>\d{1,2}),\s*)?(?P<y>\d{4})",
    )
)
_PRESENT = re.compile(r"present|now|current|ongoing|至今|现在|目前", re.IGNORECASE)
_SEPARATOR = re.compile(r"\s*(?:-|\bto\b|至(?!今))\s*|\s*(?=至今)")


@dataclass
class Conversion:
    root: etree._Element | None
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# --- dates -------------------------------------------------------------------


def _date(text: str) -> str:
    for form in _DATE_FORMS:
        match = form.fullmatch(text)
        if not match:
            continue
        parts = match.groupdict()
        month = parts.get("m")
        if parts.get("month"):
            month = _MONTHS.get(parts["month"].lower())
            if month is None:
                break
        values = [int(parts["y"])]
        if month is not None:
            values.append(int(month))
            if parts.get("d"):
                values.append(int(parts["d"]))
        # Raises ValueError for month 13 or 30 February.
        datetime.date(*(values + [1, 1])[:3])
        return "-".join(f"{v:0{4 if i == 0 else 2}d}" for i, v in enumerate(values))
    raise ValueError(f"not a date: '{text}'")


def parse_period(text: str) -> tuple[str | None, str | None]:
    """``(start, end)`` as ISO partial dates; ``end`` may be ``present``."""
    normalized = re.sub(r"[–—―~〜～]+", "-", str(text)).strip()
    try:
        return _date(normalized), None
    except ValueError:
        pass
    for separator in _SEPARATOR.finditer(normalized):
        left = normalized[: separator.start()].strip()
        right = normalized[separator.end() :].strip()
        try:
            start = _date(left)
            end = "present" if _PRESENT.fullmatch(right) else _date(right)
        except ValueError:
            continue
        return start, end
    raise ValueError(f"Cannot read the period '{text}'")


# --- inline Markdown ---------------------------------------------------------


@dataclass(frozen=True)
class _Literal:
    """A marker that stayed unmatched; later passes must not read it again."""

    text: str


def _pair(tokens: list, marker: str, tag: str) -> list:
    """Wrap what lies between pairs of ``marker`` in a ``tag`` element."""
    split: list = []
    for token in tokens:
        if not isinstance(token, str):
            split.append(token)
            continue
        for index, piece in enumerate(token.split(marker)):
            if index:
                split.append(None)  # a marker
            if piece:
                split.append(piece)
    marks = [index for index, token in enumerate(split) if token is None]
    out: list = []
    position = 0
    for opening, closing in zip(marks[::2], marks[1::2], strict=False):
        content = split[opening + 1 : closing]
        if not content:
            continue
        if marker == "**":
            # Of three stars closing bold, the first ends the italic inside it.
            after = split[closing + 1] if closing + 1 < len(split) else None
            stars = sum(t.count("*") for t in content if isinstance(t, str))
            if stars % 2 and isinstance(after, str) and after.startswith("*"):
                content = [*content, "*"]
                split[closing + 1] = after[1:]
            content = _pair(content, "*", "i")
        out.extend(split[position:opening])
        out.append(_node(tag, content))
        position = closing + 1
    out.extend(split[position:])
    return [_Literal(marker) if token is None else token for token in out]


def _node(tag: str, content: list, **attributes: str) -> etree._Element:
    element = etree.Element(tag, **attributes)
    _fill(element, content)
    return element


def _fill(element: etree._Element, tokens: list) -> None:
    for token in tokens:
        if isinstance(token, etree._Element):
            element.append(token)
            continue
        text = token.text if isinstance(token, _Literal) else token
        if len(element):
            element[-1].tail = (element[-1].tail or "") + text
        else:
            element.text = (element.text or "") + text


def _emphasis(tokens: list) -> list:
    return _pair(_pair(tokens, "**", "b"), "*", "i")


def markdown_inline(text: str) -> list:
    """``text`` as strings, markers left literal, and inline XML elements."""
    tokens: list = []
    position = 0
    for match in _LINK.finditer(text):
        tokens.append(text[position : match.start()])
        tokens.append(_node("a", _emphasis([match[1]]), href=match[2]))
        position = match.end()
    tokens.append(text[position:])
    return _emphasis([token for token in tokens if not isinstance(token, str) or token])


# --- conversion --------------------------------------------------------------


class _Converter:
    def __init__(self, lang: str, markdown_everywhere: bool) -> None:
        self.lang = lang
        self.markdown_everywhere = markdown_everywhere
        self.problems: list[str] = []
        self.notes: list[str] = []

    def text(self, value: Any, where: str) -> str | None:
        if value is None:
            return None
        if isinstance(value, (str, int, float, datetime.date)):
            return str(value) if str(value).strip() else None
        self.problems.append(f"{where}: expected text, got {value!r}")
        return None

    def items(self, value: Any, where: str) -> list:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        self.problems.append(f"{where}: expected a list, got {value!r}")
        return []

    def mapping(self, value: Any, where: str) -> dict:
        if value is None:
            return {}
        if isinstance(value, dict):
            return value
        self.problems.append(f"{where}: expected a mapping, got {value!r}")
        return {}

    def unknown(self, data: dict, allowed: tuple[str, ...], where: str) -> None:
        for key, value in data.items():
            if key not in allowed and value not in (None, "", [], {}):
                self.problems.append(f"{where}: unknown key '{key}' ({value!r})")

    def add(self, parent, tag: str, value: Any, where: str, inline: bool = False):
        text = self.text(value, where)
        if text is None:
            return None
        element = etree.SubElement(parent, tag)
        if inline:
            self.markdown(element, text, where)
        else:
            element.text = text
        return element

    def markdown(self, element, text: str, where: str) -> None:
        _fill(element, markdown_inline(text))
        if "*" in "".join(element.itertext()):
            self.notes.append(f"{where}: '*' kept literally in {text!r}")

    def title(self, parent, tag: str, value: Any, where: str, plain: bool = False):
        """A title or skill item: the old PDF printed any Markdown in these."""
        inline = self.markdown_everywhere and not plain
        element = self.add(parent, tag, value, where, inline=inline)
        if element is not None and not inline:
            text = element.text
            if "*" in text or _LINK.search(text):
                self.notes.append(
                    f"{where}: Markdown kept literally, as the old PDF printed it: "
                    f"{text!r}"
                )
        return element

    def bullets(self, parent, value: Any, where: str) -> None:
        for bullet in self.items(value, where):
            self.add(parent, "bullet", bullet, where, inline=True)

    def header(self, metadata: dict) -> etree._Element:
        header = etree.Element("header")
        values: dict[str, str] = {}
        profiles = []
        for key, value in metadata.items():
            text = self.text(value, f"metadata.{key}")
            if text is None:
                continue
            if key in HEADER_KEYS:
                values[HEADER_KEYS[key]] = text
            elif (
                key in PROFILE_KEYS
                or str(key).lower() in OTHER_NETWORKS
                or _WEB_ADDRESS.fullmatch(text.strip())
            ):
                profiles.append((str(key), text.strip()))
            else:
                self.problems.append(f"metadata: unknown key '{key}' ({text!r})")
        for name in HEADER_ORDER:
            if name in values or name in ("first_name", "last_name"):
                etree.SubElement(header, name).text = values.get(name, "")
        if "location/address" in values:
            location = etree.SubElement(header, "location")
            etree.SubElement(location, "address").text = values["location/address"]
        ranks = {network: rank for rank, network in enumerate(PROFILE_KEYS)}
        for network, value in sorted(profiles, key=lambda p: ranks.get(p[0], 2)):
            profile = etree.SubElement(header, "profile", network=network)
            if network in PROFILE_KEYS:
                profile.set("username", profile_handle(network, value))
                profile.set("url", profile_url(network, value))
                continue
            if _WEB_ADDRESS.fullmatch(value):
                url = value if "://" in value else f"https://{value}"
                profile.set("url", url)
            else:
                profile.set("username", value)
            self.notes.append(
                f"metadata.{network}: kept as a profile; {TEMPLATE} does not print it"
            )
        if "quote" in values:
            etree.SubElement(header, "quote").text = values["quote"]
        return header

    def skills(self, section, data: dict, where: str) -> None:
        headings = template_manifest.load(TEMPLATE).headings_for(self.lang)
        used: set[str] = set()
        for group in self.items(data.get("groups"), where):
            group = self.mapping(group, f"{where} group")
            self.unknown(group, ("category", "items"), f"{where} group")
            category = self.text(group.get("category"), f"{where} category") or "Skills"
            lowered = category.lower()
            spoken = "spoken" in lowered or any(
                _SPOKEN.search(str(item)) for item in group.get("items") or []
            )
            kind = next(
                (
                    kind
                    for kind, keywords in SKILL_KEYWORDS
                    if kind not in used
                    and any(word in lowered for word in keywords)
                    and not (kind == "programming_languages" and spoken)
                ),
                None,
            )
            if kind is None:
                element = etree.SubElement(section, "group", category=category)
            else:
                used.add(kind)
                element = etree.SubElement(section, kind)
                if category != headings[kind]:
                    element.set("label", category)
            for item in self.items(group.get("items"), f"{where} {category}"):
                self.title(element, "item", item, f"{where} {category}")
            if len(element) == 0:
                self.problems.append(f"{where}: group '{category}' has no items")

    def entry(self, section, kind: str, data: Any, where: str) -> None:
        data = self.mapping(data, where)
        title_tag, organization_tag = ENTRY_FIELDS[kind]
        self.unknown(
            data, ("title", "organization", "location", "period", "bullets"), where
        )
        entry = etree.SubElement(section, "entry")
        title_plain = (kind, title_tag) in PLAIN_ENTRY_TAGS
        if self.title(entry, title_tag, data.get("title"), where, title_plain) is None:
            etree.SubElement(entry, title_tag)
            self.notes.append(f"{where}: no title; <{title_tag}> is empty")
        if (kind, organization_tag) in PLAIN_ENTRY_TAGS:
            organization = self.title(
                entry, organization_tag, data.get("organization"), where, plain=True
            )
        else:
            organization = self.add(
                entry, organization_tag, data.get("organization"), where, inline=True
            )
        if organization is None and kind not in OPTIONAL_ORGANIZATION:
            etree.SubElement(entry, organization_tag)
            self.notes.append(
                f"{where}: no organization; <{organization_tag}> is empty"
            )
        self.add(entry, "location", data.get("location"), where)
        number = isinstance(data.get("period"), float)
        if number:
            # YAML has already dropped digits: 2020.10 arrives as 2020.1.
            self.problems.append(
                f"{where}: the period {data['period']} is a number; quote it"
            )
        period = None if number else self.text(data.get("period"), f"{where} period")
        if period is not None:
            try:
                start, end = parse_period(period)
            except ValueError as exc:
                self.problems.append(f"{where}: {exc}")
            else:
                etree.SubElement(entry, "start").text = start
                if end:
                    etree.SubElement(entry, "end").text = end
        elif kind == "experience" and not number:
            self.problems.append(f"{where}: an experience needs a period")
        self.bullets(entry, data.get("bullets"), f"{where} bullets")

    def raw(self, section, data: dict, where: str) -> None:
        content = self.text(data.get("content"), f"{where} content") or ""
        for line in content.splitlines():
            line = _LIST_MARKER.sub("", line.strip()).strip()
            if line:
                self.markdown(etree.SubElement(section, "bullet"), line, where)
        self.notes.append(
            f"{where}: free text became a list, one bullet per line "
            f"(section '{section.get('id')}')"
        )

    def section(
        self, data: Any, position: int, seen: set[str]
    ) -> tuple[str, etree._Element] | None:
        data = self.mapping(data, f"sections[{position}]")
        old_id = data.get("id")
        if not isinstance(old_id, str) or not old_id:
            self.problems.append(f"sections[{position}]: the section has no id")
            return None
        where = f"section '{old_id}'"
        kind = data.get("type", "raw")
        if kind not in SECTION_KEYS:
            self.problems.append(f"{where}: unknown type '{kind}'")
            return None
        self.unknown(data, ("type", "id", "title", *SECTION_KEYS[kind]), where)
        tag = "list" if kind == "raw" else kind
        if tag in document.SEMANTIC_TYPES:
            new_id = tag
        else:
            new_id = re.sub(r"[^a-z0-9_]", "_", old_id.lower())
            if not new_id[:1].isalpha():
                new_id = f"s_{new_id}"
        if new_id in document.RESERVED_IDS:
            self.problems.append(f"{where}: the id '{new_id}' is reserved")
            return None
        if new_id in seen:
            reason = (
                f"only one {tag} section is allowed"
                if tag in document.SEMANTIC_TYPES
                else f"duplicate id '{new_id}'"
            )
            self.problems.append(f"{where}: {reason}")
            return None
        seen.add(new_id)
        if new_id != old_id:
            self.notes.append(f"{where}: renamed to '{new_id}'")

        title = self.text(data.get("title"), f"{where} title")
        if title is None:
            title = old_id.replace("_", " ").title()
            self.notes.append(f"{where}: no title; using '{title}'")
        section = etree.Element(tag, id=new_id, title=title)
        if kind == "summary":
            self.bullets(section, data.get("bullets"), where)
        elif kind == "skills":
            self.skills(section, data, where)
        elif kind == "raw":
            self.raw(section, data, where)
        else:
            for index, entry in enumerate(self.items(data.get("entries"), where), 1):
                self.entry(section, kind, entry, f"{where} entry {index}")
        if tag in ("summary", "list") and len(section) == 0:
            self.problems.append(f"{where}: the section has no content")
        return old_id, section

    def document(self, legacy: dict) -> etree._Element:
        self.unknown(legacy, ("source", "metadata", "sections", "style"), "resume")
        if legacy.get("source"):
            self.notes.append(f"'source' ({legacy['source']}) is not kept")
        root = etree.Element("resume", lang=self.lang)
        root.append(self.header(self.mapping(legacy.get("metadata"), "metadata")))
        layout = etree.SubElement(root, "layout", template=TEMPLATE)
        order = etree.SubElement(layout, "order")

        seen: set[str] = set()
        by_old_id: dict[str, etree._Element] = {}
        sections = self.items(legacy.get("sections"), "sections")
        for position, data in enumerate(sections):
            built = self.section(data, position, seen)
            if built:
                by_old_id[built[0]] = built[1]

        style = self.mapping(legacy.get("style"), "style")
        self.unknown(style, ("section_order", "section_disabled"), "style")
        wanted = self.items(style.get("section_order"), "style.section_order")
        hidden = self.mapping(style.get("section_disabled"), "style.section_disabled")
        for section_id in dict.fromkeys([*wanted, *hidden]):
            if section_id not in by_old_id:
                self.notes.append(f"style names an unknown section '{section_id}'")
        for section_id, flag in hidden.items():
            if flag is True and section_id in by_old_id:
                by_old_id[section_id].set("hidden", "true")
        for section_id in dict.fromkeys([*wanted, *by_old_id]):
            if section_id in by_old_id:
                section = by_old_id[section_id]
                etree.SubElement(order, "ref", id=section.get("id"))
                root.append(section)
        ids.assign_missing(root)
        return root


def _language(legacy: dict) -> str:
    sections = legacy.get("sections")
    titles = [
        str(section.get("title", ""))
        for section in (sections if isinstance(sections, list) else [])
        if isinstance(section, dict)
    ]
    return "zh" if any(_CJK.search(title) for title in titles) else "en"


def convert(
    legacy: dict, version_name: str, *, markdown_everywhere: bool = False
) -> Conversion:
    """Convert one legacy document; ``root`` is None if there are problems.

    The old templates read Markdown in bullets and organization names only, so
    elsewhere it stays literal unless ``markdown_everywhere`` (for sources that
    write Markdown into every field).
    """
    if not isinstance(legacy, dict) or not legacy:
        return Conversion(None, [f"{version_name}: not a resume mapping"])
    converter = _Converter(_language(legacy), markdown_everywhere)
    try:
        root = converter.document(legacy)
        if not converter.problems:
            # Round trip: collapses line breaks and proves the result is valid.
            root = document.parse(document.serialize(root))
    except ValueError as exc:
        # Includes characters that XML cannot hold and a failed validation.
        converter.problems.append(str(exc))
    except (TypeError, KeyError, AttributeError) as exc:
        # A shape nothing above expected must not stop the other versions.
        converter.problems.append(f"cannot convert: {type(exc).__name__}: {exc}")
    if converter.problems:
        return Conversion(None, converter.problems, converter.notes)
    return Conversion(root, [], converter.notes)


# --- verification ------------------------------------------------------------


def _comparable(text: str) -> str:
    return " ".join(text.replace("*", "").split())


def _legacy_texts(value: Any, key: str = ""):
    if key in ("id", "type", "style", "source", "period"):
        return
    if isinstance(value, dict):
        for name, child in value.items():
            yield from _legacy_texts(child, name)
    elif isinstance(value, list):
        for child in value:
            yield from _legacy_texts(child, key)
    elif value is not None:
        if key == "content":
            for line in str(value).splitlines():
                yield _LIST_MARKER.sub("", line.strip())
        else:
            yield str(value)


def missing_text(legacy: dict, root: etree._Element) -> list[str]:
    """Legacy text values that cannot be found anywhere in the new document."""
    headings = template_manifest.load(TEMPLATE).headings_for(root.get("lang"))
    found = []
    for element in root.iter():
        found.append("".join(element.itertext()))
        found.extend(element.attrib.values())
        # A skill group without a label stands for the default heading.
        if element.tag in document.NAMED_SKILLS and element.get("label") is None:
            found.append(headings[element.tag])
    haystack = [_comparable(text) for text in found]

    missing = []
    for text in _legacy_texts(legacy):
        if any(_comparable(text) in hay for hay in haystack):
            continue
        # A link is stored as its label (in the text) and its address (href).
        links = _LINK.findall(text)
        needles = [_LINK.sub(r"\1", text), *(url for _, url in links)]
        for needle in map(_comparable, needles):
            if needle and not any(needle in hay for hay in haystack):
                missing.append(needle)
    return missing
