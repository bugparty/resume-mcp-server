"""Reading and changing a version by path.

An edit works on a copy of the stored document. The result is validated as a
whole and saved only if it is valid; what comes back describes just the change.

The job description in ``meta/jd`` is large, so reads and results show a
placeholder for it, and writing the placeholder (or a meta without it) keeps
the stored text.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from lxml import etree

from resume_platform import template_manifest

from . import changes, document, ids, repository
from .locate import path_of, resolve

EditOp = Literal["replace", "insert_before", "insert_after", "append", "delete", "move"]
LONG_BULLET = 220
SERVER_META = ("created", "modified")

#: What may precede the elements in text copied from a read or an export.
_PREAMBLE = re.compile(r"\A(?:\s|<\?xml\s[^>]*\?>|<!--\s*revision:[^>]*-->)*")


def _without_jd(element: etree._Element) -> etree._Element:
    clone = copy.deepcopy(element)
    for jd in list(clone.iter("jd")):
        length = len(jd.text or "")
        jd.text = None
        jd.set("omitted", "true")
        jd.set("chars", str(length))
    return clone


def _show(element: etree._Element) -> str:
    """The XML of an element as clients see it."""
    return document.serialize(_without_jd(element))


def redacted(data: bytes) -> str:
    """A stored document as clients see it: without the job description."""
    return document.serialize(_without_jd(document.parse(data)), declaration=True)


def read(version_name: str, path: str = "", include_jd: bool = False) -> str:
    """The XML of one element, preceded by the revision it was read at."""
    root, revision = repository.load_snapshot(version_name)
    element = resolve(root, path)
    text = document.serialize(element) if include_jd else _show(element)
    return f"<!-- revision: {revision} -->\n{text}"


# --- changing the tree ---------------------------------------------------------


def _fragments(xml: str) -> list[etree._Element]:
    return document.parse_fragment(_PREAMBLE.sub("", xml))


def _single(elements: list[etree._Element], tag: str) -> etree._Element:
    if len(elements) != 1:
        raise ValueError(f"A replacement is one element; got {len(elements)}.")
    if elements[0].tag != tag:
        raise ValueError(
            f"The replacement must be a <{tag}> element, not <{elements[0].tag}>."
        )
    return elements[0]


def _detach(element: etree._Element) -> None:
    """Remove an element, leaving any text around it where it was."""
    parent = element.getparent()
    if element.tag in document.INLINE_TAGS and element.tail:
        previous = element.getprevious()
        if previous is None:
            parent.text = (parent.text or "") + element.tail
        else:
            previous.tail = (previous.tail or "") + element.tail
    element.tail = None
    parent.remove(element)
    if len(parent) == 0 and not (parent.text or "").strip():
        parent.text = None


def _replace(
    root: etree._Element, target: etree._Element, new: etree._Element
) -> etree._Element:
    """Put ``new`` where ``target`` is; return the root of the result."""
    if target is root:
        return new
    parent = target.getparent()
    is_section = parent is root and target.tag not in document.RESERVED_IDS
    if is_section and new.get("id") != target.get("id"):
        raise ValueError(
            f"A section id cannot change ('{target.get('id')}' to "
            f"'{new.get('id')}'). Delete the section and add a new one."
        )
    if target.tag in ids.RECORD_TAGS and new.get("id") is None and target.get("id"):
        new.set("id", target.get("id"))
    new.tail = target.tail
    parent.replace(target, new)
    return root


def _insert(target: etree._Element, new: list[etree._Element], *, after: bool) -> None:
    parent = target.getparent()
    position = parent.index(target) + (1 if after else 0)
    if after and target.tag in document.INLINE_TAGS:
        # The text that followed the target now follows what was inserted.
        new[-1].tail, target.tail = target.tail, None
    for offset, element in enumerate(new):
        parent.insert(position + offset, element)


def _move(root: etree._Element, target: etree._Element, to: str | None) -> None:
    parent = target.getparent()
    if parent is root:
        raise ValueError(
            "Top-level parts cannot be moved. To reorder sections, move "
            "layout/order/ref[@id='...']."
        )
    sibling = resolve(root, to) if to else None
    if sibling is target:
        return
    if sibling is not None and sibling.getparent() is not parent:
        raise ValueError("`to` must name a sibling of the element being moved.")
    _detach(target)
    if sibling is None:
        parent.append(target)
    else:
        parent.insert(parent.index(sibling), target)


# --- rules the server applies to every edit ------------------------------------


def _keep_server_meta(
    stored: etree._Element, work: etree._Element, keep_jd: bool
) -> None:
    """Timestamps belong to the server; an unmentioned JD stays."""

    def meta() -> etree._Element:
        found = work.find("meta")
        if found is None:
            found = etree.Element("meta")
            work.insert(0, found)
        return found

    for tag in SERVER_META:
        old = stored.findtext(f"meta/{tag}")
        given = work.find(f"meta/{tag}")
        if given is not None:
            if (given.text or "").strip() != old:
                raise ValueError(
                    f"meta/{tag} is kept by the server; leave it out or repeat "
                    "the stored value."
                )
        elif old:
            etree.SubElement(meta(), tag).text = old

    old_jd = stored.find("meta/jd")
    for placeholder in work.findall("meta/jd[@omitted]"):
        if old_jd is None:
            raise ValueError(
                "There is no stored job description for <jd omitted> to keep."
            )
        placeholder.getparent().replace(placeholder, copy.deepcopy(old_jd))
    if keep_jd and old_jd is not None and work.find("meta/jd") is None:
        meta().append(copy.deepcopy(old_jd))


def _sync_sections(stored: etree._Element, work: etree._Element) -> list[str]:
    """List added sections in ``layout/order`` and unlist deleted ones."""
    order = work.find("layout/order")
    if order is None:
        return []  # validation reports it
    old = set(repository.section_ids(stored))
    new = repository.section_ids(work)
    for ref in order.findall("ref"):
        if ref.get("id") in old.difference(new):
            order.remove(ref)
    listed = {ref.get("id") for ref in order.findall("ref")}
    warnings = []
    for section_id in new:
        if section_id and section_id not in old and section_id not in listed:
            etree.SubElement(order, "ref", id=section_id)
            warnings.append(f"section {section_id} appended to layout/order")
    return warnings


def _check_template(work: etree._Element) -> None:
    layout = work.find("layout")
    if layout is None or layout.get("template") is None:
        return  # validation reports it
    manifest = template_manifest.load(layout.get("template"))
    for option in layout.findall("option"):
        if option.get("name") not in manifest.options:
            raise ValueError(
                f"Template '{manifest.name}' has no option '{option.get('name')}'. "
                f"Options: {', '.join(sorted(manifest.options))}"
            )


def _long_bullets(stored: etree._Element, saved: etree._Element) -> list[str]:
    """Bullets this edit wrote that are too long to read comfortably."""
    old = {"".join(bullet.itertext()) for bullet in stored.iter("bullet")}
    warnings = []
    for bullet in saved.iter("bullet"):
        text = "".join(bullet.itertext())
        if len(text) > LONG_BULLET and text not in old:
            warnings.append(
                f"{path_of(bullet)} is {len(text)} characters (over {LONG_BULLET})"
            )
    return warnings


def _validated(work: etree._Element) -> etree._Element:
    """The document as it would be stored, or an error naming the element."""
    text = document.serialize(work)
    try:
        return document.parse(text)
    except document.DocumentError as exc:
        # The line is one of the whole document, which the client never sent.
        at_line = (
            element
            for element in etree.fromstring(text).iter()
            if element.sourceline == exc.line
        )
        element = next(at_line, None) if exc.line else None
        if element is None:
            raise
        raise ValueError(f"{exc} (in {path_of(element) or 'the resume'})") from exc


# --- the write pipeline --------------------------------------------------------


def _described(change: changes.Change) -> dict[str, Any]:
    shown = "before" if change.kind == "delete" else "after"
    return {
        "change": change.kind,
        "section": change.section,
        "location": change.location,
        shown: getattr(change, shown),
        "context_before": change.context_before,
        "context_after": change.context_after,
    }


def _moved(element: etree._Element, origin: str) -> dict[str, Any]:
    location = path_of(element)
    return {
        "change": "move",
        "section": location.split("/")[0],
        "location": location,
        "from": origin,
        "context_before": changes.context(element.getprevious(), _show),
        "context_after": changes.context(element.getnext(), _show),
    }


@dataclass
class _Applied:
    root: etree._Element
    moved: etree._Element | None = None
    origin: str = ""
    keep_jd: bool = True


def _commit(
    version_name: str,
    op: str,
    revision: str | None,
    apply: Callable[[etree._Element], _Applied],
) -> dict[str, Any]:
    version_name = repository.validate_version_name(version_name)
    with repository.version_lock(version_name):
        stored, current = repository.load_snapshot(version_name)
        if revision and revision != current:  # "" is how some clients omit it
            raise ValueError(
                f"The resume changed since revision {revision}; it is now at "
                f"{current}. Read it again before editing."
            )
        applied = apply(copy.deepcopy(stored))
        work = applied.root
        _keep_server_meta(stored, work, applied.keep_jd)
        warnings = _sync_sections(stored, work)
        for path in ids.assign_missing(work):
            warnings.append(f"assigned id {path.split(chr(39))[-2]} to {path}")
        _check_template(work)
        document.arrange(work)
        location = "" if applied.moved is None else path_of(applied.moved)
        # Reparsing validates exactly what would be stored.
        work = _validated(work)

        result: dict[str, Any] = {"ok": True, "version": version_name, "op": op}
        found = changes.diff(stored, work, _show)
        if not found:
            return {**result, "revision": current, "warnings": ["no effective change"]}
        result["revision"] = repository.save_document(version_name, work)
        result["warnings"] = [*warnings, *_long_bullets(stored, work)]
        if applied.moved is not None:
            return {**result, **_moved(resolve(work, location), applied.origin)}
        if len(found) == 1:
            return {**result, **_described(found[0])}
        return {**result, "changes": [_described(change) for change in found]}


def edit(
    version_name: str,
    op: EditOp,
    path: str,
    xml: str | None = None,
    to: str | None = None,
    revision: str | None = None,
) -> dict[str, Any]:
    """Apply one operation to the element at ``path``."""
    if op not in get_args(EditOp):
        raise ValueError(
            f"Unknown op '{op}'. Use one of: {', '.join(get_args(EditOp))}"
        )
    takes_xml = op not in ("delete", "move")
    if takes_xml and not xml:
        raise ValueError(f"'{op}' needs `xml`.")
    if not takes_xml and xml:
        raise ValueError(f"'{op}' takes no `xml`.")
    if to and op != "move":
        raise ValueError("`to` is only used by 'move'.")

    def apply(root: etree._Element) -> _Applied:
        target = resolve(root, path)
        if target is root and op not in ("replace", "append"):
            raise ValueError(f"Cannot {op} the whole resume; name an element.")
        if op == "replace":
            blocks = any(child.tag not in document.INLINE_TAGS for child in target)
            if blocks and not revision:
                raise ValueError(
                    f"Replacing all of '{path or 'the resume'}' needs `revision` "
                    "from your last read, so that newer changes are not lost."
                )
            return _Applied(
                _replace(root, target, _single(_fragments(xml), target.tag))
            )
        if op == "append":
            target.extend(_fragments(xml))
        elif op in ("insert_before", "insert_after"):
            _insert(target, _fragments(xml), after=op == "insert_after")
        elif op == "delete":
            keep_jd = target.tag != "jd"
            _detach(target)
            return _Applied(root, keep_jd=keep_jd)
        else:
            origin = path_of(target)
            _move(root, target, to)
            return _Applied(root, target, origin)
        return _Applied(root)

    return _commit(version_name, op, revision, apply)


def replace_text(
    version_name: str,
    old_text: str,
    new_text: str,
    path: str = "",
    revision: str | None = None,
) -> dict[str, Any]:
    """Replace one exact snippet within the XML of the element at ``path``."""
    if not old_text:
        raise ValueError("`old_text` must not be empty.")

    def apply(root: etree._Element) -> _Applied:
        target = resolve(root, path)
        text = _show(target)
        count = text.count(old_text)
        if count == 0:
            message = f"`old_text` was not found in '{path or 'the resume'}'."
            if any(char in old_text for char in "&<>"):
                message += (
                    " It must match the XML, where & is &amp;, < is &lt; and > is &gt;."
                )
            raise ValueError(message)
        if count > 1:
            raise ValueError(
                f"`old_text` matches {count} times; make it longer or narrow `path`."
            )
        edited = _fragments(text.replace(old_text, new_text))
        return _Applied(_replace(root, target, _single(edited, target.tag)))

    return _commit(version_name, "replace_text", revision, apply)
