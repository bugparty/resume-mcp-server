"""Resume XML: safe parsing, validation and the canonical written form.

``schemas/resume.xsd`` describes the format; the few rules XSD 1.0 cannot
express are checked here. Anything outside the format is an error with its
line number; nothing is dropped or guessed.
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import re
import threading
from collections.abc import Callable
from functools import lru_cache

from lxml import etree

from ..paths import RESUME_XSD_PATH

MAX_BYTES = 1_048_576
SEMANTIC_TYPES = frozenset(
    {
        "summary",
        "experience",
        "volunteering",
        "projects",
        "education",
        "skills",
        "certifications",
        "awards",
        "publications",
        "languages",
        "interests",
    }
)
RESERVED_IDS = frozenset({"meta", "header", "layout"})
NAMED_SKILLS = ("programming_languages", "frameworks", "cloud", "databases", "tools")
#: Elements whose line breaks are content. ``summary`` is also a section, but a
#: section holds only elements, so there is nothing to collapse there.
MULTILINE_TAGS = frozenset({"notes", "jd", "description", "summary"})
INLINE_TAGS = frozenset({"b", "i", "code", "a"})
#: The written order of meta; the schema allows any.
META_ORDER = (
    "created",
    "modified",
    "company",
    "role",
    "job_url",
    "status",
    "applied_date",
    "contact",
    "notes",
    "jd",
)
DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>\n'
INDENT = "  "

_SPACE = re.compile(r"[ \t\r\n]+")
# An XMLSchema keeps its error log on itself, so validations take turns.
_SCHEMA_LOCK = threading.Lock()


class DocumentError(ValueError):
    """A resume document that is not well formed or not valid."""

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(f"line {line}: {message}" if line else message)
        self.line = line


@lru_cache(maxsize=1)
def _schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(RESUME_XSD_PATH)))


def _read(data: bytes) -> etree._Element:
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
    )
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        raise DocumentError(f"Not well-formed XML: {exc.msg}", exc.lineno) from exc
    if root.getroottree().docinfo.doctype:
        raise DocumentError("DOCTYPE and entity declarations are not allowed")
    outside = [*root.itersiblings(preceding=True), *root.itersiblings()]
    for node in [*outside, *root.iter()]:
        # Comments, processing instructions and entities have a non-string tag.
        if not isinstance(node.tag, str):
            raise DocumentError(
                "Comments, processing instructions and entities are not allowed",
                node.sourceline,
            )
    return root


def _encode(text: str | bytes) -> bytes:
    data = text.encode("utf-8") if isinstance(text, str) else text
    if len(data) > MAX_BYTES:
        raise DocumentError(f"Input is larger than 1 MB ({len(data)} bytes)")
    return data


def _is_text_element(element: etree._Element) -> bool:
    """Whether the element holds text (possibly with inline markup)."""
    if len(element) == 0:
        return True
    return all(child.tag in INLINE_TAGS for child in element)


def _collapse(root: etree._Element) -> None:
    """Fold line breaks in single-line values into one space, and trim them."""
    for element in root.iter():
        parent = element.getparent()
        if element.tag in INLINE_TAGS and parent is not None:
            continue  # handled with the element that holds the whole value
        if element.tag in MULTILINE_TAGS or not _is_text_element(element):
            continue
        # (node, attribute) pairs for every piece of text, in reading order.
        pieces: list[tuple[etree._Element, str]] = []
        for event, node in etree.iterwalk(element, events=("start", "end")):
            if event == "start":
                pieces.append((node, "text"))
            elif node is not element:
                pieces.append((node, "tail"))
        pieces = [(node, name) for node, name in pieces if getattr(node, name)]
        for node, name in pieces:
            setattr(node, name, _SPACE.sub(" ", getattr(node, name)))
        if not pieces:
            continue
        first, last = pieces[0], pieces[-1]
        # Only trim text that really is at the edge of the value, not text that
        # merely follows or precedes an inline element.
        if first == (element, "text"):
            element.text = element.text.lstrip(" ")
        if len(element) == 0 or last == (element[-1], "tail"):
            node, name = last
            setattr(node, name, getattr(node, name).rstrip(" "))


def _check_dates(root: etree._Element) -> None:
    for element in root.iter("start", "end", "date", "expires"):
        value = element.text or ""
        if len(value) != 10:
            continue
        try:
            datetime.date.fromisoformat(value)
        except ValueError as exc:
            raise DocumentError(
                f"<{element.tag}> is not a real date: {value}", element.sourceline
            ) from exc


def sections(root: etree._Element) -> list[etree._Element]:
    """Every section element, in document order."""
    return [child for child in root if child.tag not in RESERVED_IDS]


def _check_sections(root: etree._Element) -> None:
    listed = {ref.get("id") for ref in root.iterfind("layout/order/ref")}
    seen: set[str] = set()
    for section in sections(root):
        section_id = section.get("id")
        line = section.sourceline
        if section_id in RESERVED_IDS:
            raise DocumentError(f"Section id '{section_id}' is reserved", line)
        if section.tag in SEMANTIC_TYPES:
            if section_id != section.tag:
                raise DocumentError(
                    f"<{section.tag}> must have id='{section.tag}', not '{section_id}'",
                    line,
                )
            if section.tag in seen:
                raise DocumentError(f"Only one <{section.tag}> is allowed", line)
            seen.add(section.tag)
        if section_id not in listed:
            raise DocumentError(
                f"Section '{section_id}' is missing from layout/order", line
            )
        if section.tag == "skills":
            for kind in NAMED_SKILLS:
                if len(section.findall(kind)) > 1:
                    raise DocumentError(f"Only one <{kind}> is allowed", line)


_PLAIN_ONLY = re.compile(
    r"Element '(\w+)': Element content is not allowed, "
    r"because the type definition is simple\."
)


def _explain(message: str) -> str:
    plain_only = _PLAIN_ONLY.fullmatch(message)
    if plain_only:
        return (
            f"<{plain_only[1]}> holds plain text only; remove the inline "
            "formatting (<b>, <i>, <code>, <a>) from it."
        )
    return message


def validate(root: etree._Element) -> None:
    """Raise :class:`DocumentError` unless ``root`` is a valid resume."""
    schema = _schema()
    with _SCHEMA_LOCK:
        if not schema.validate(root):
            error = schema.error_log[0]
            raise DocumentError(_explain(error.message), error.line or None)
    _check_sections(root)
    _check_dates(root)


def parse(
    text: str | bytes, repair: Callable[[etree._Element], object] | None = None
) -> etree._Element:
    """Parse and validate a whole resume document, after ``repair`` if given."""
    root = _read(_encode(text))
    _collapse(root)
    if repair:
        repair(root)
    validate(root)
    return root


def arrange(root: etree._Element) -> None:
    """Put ``meta`` first with its fields in order, and move the section
    elements into the sequence ``layout/order`` gives."""
    meta = root.find("meta")
    if meta is not None:
        root.insert(0, meta)
        rank = {tag: index for index, tag in enumerate(META_ORDER)}
        for child in sorted(meta, key=lambda c: rank.get(c.tag, len(rank))):
            meta.append(child)
    by_id = {section.get("id"): section for section in sections(root)}
    for ref in root.iterfind("layout/order/ref"):
        section = by_id.pop(ref.get("id"), None)
        if section is not None:
            root.append(section)


def sync_order(root: etree._Element) -> tuple[list[str], list[str]]:
    """Make ``layout/order`` name exactly the sections present, and arrange them.

    Refs to sections that do not exist are dropped and unlisted sections are
    appended; both lists of ids are returned.
    """
    order = root.find("layout/order")
    if order is None:
        return [], []  # validation reports the missing element
    present = [section.get("id") for section in sections(root)]
    dropped = []
    for ref in order.findall("ref"):
        if ref.get("id") not in present:
            dropped.append(ref.get("id"))
            order.remove(ref)
    listed = {ref.get("id") for ref in order.findall("ref")}
    appended = [name for name in present if name and name not in listed]
    for name in appended:
        etree.SubElement(order, "ref", id=name)
    arrange(root)
    return appended, dropped


def revision(data: bytes) -> str:
    """Identifies one stored state of a document."""
    return hashlib.sha256(data).hexdigest()[:12]


def parse_fragment(text: str) -> list[etree._Element]:
    """Parse one or more elements, to be validated once placed in a document."""
    wrapper = _read(b"<fragment>" + _encode(text) + b"</fragment>")
    loose = [wrapper.text, *(child.tail for child in wrapper)]
    if any(piece and piece.strip() for piece in loose):
        raise DocumentError("Text outside of an element is not allowed")
    if len(wrapper) == 0:
        raise DocumentError("Expected at least one XML element")
    elements = list(wrapper)
    for element in elements:
        # Detached first, so a lone inline element is collapsed as its own value.
        wrapper.remove(element)
        element.tail = None
        _collapse(element)
    return elements


def _indent(element: etree._Element, level: int) -> None:
    if len(element) == 0 or _is_text_element(element):
        return
    inner = "\n" + INDENT * (level + 1)
    element.text = inner
    for child in element:
        _indent(child, level + 1)
        child.tail = inner
    element[-1].tail = "\n" + INDENT * level


def serialize(element: etree._Element, *, declaration: bool = False) -> str:
    """The canonical text of ``element``: indented, inline content untouched."""
    clone = copy.deepcopy(element)
    clone.tail = None
    _indent(clone, 0)
    body = etree.tostring(clone, encoding="unicode")
    return f"{DECLARATION}{body}\n" if declaration else body
