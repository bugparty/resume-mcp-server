"""The differences between two states of a resume, as small as possible.

Each change names the deepest element that differs and shows it as XML, with
one neighbour on either side, so that a client sees what an edit did without
reading the section again.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Literal
from xml.sax.saxutils import quoteattr

from lxml import etree

from .document import INLINE_TAGS, RESERVED_IDS, serialize
from .ids import RECORD_TAGS
from .locate import path_of

CONTEXT_LIMIT = 200
Show = Callable[[etree._Element], str]


@dataclass
class Change:
    kind: Literal["insert", "replace", "delete"]
    location: str
    section: str
    before: str | None
    after: str | None
    context_before: str | None
    context_after: str | None


def context(element: etree._Element | None, show: Show = serialize) -> str | None:
    """A neighbour of a change, shortened if it is long."""
    if element is None:
        return None
    text = show(element)
    if len(text) <= CONTEXT_LIMIT:
        return text
    return text[:CONTEXT_LIMIT] + "…"


def _change(kind, element, before, after, previous, following, show) -> Change:
    location = path_of(element)
    return Change(
        kind,
        location,
        location.split("/")[0],
        before,
        after,
        context(previous, show),
        context(following, show),
    )


def _replaced(new, before: str, after: str, show: Show) -> Change:
    neighbours = new.getprevious(), new.getnext()
    return _change("replace", new, before, after, *neighbours, show)


def _inserted(new: etree._Element, show: Show) -> Change:
    neighbours = new.getprevious(), new.getnext()
    return _change("insert", new, None, show(new), *neighbours, show)


def _deleted(old: etree._Element, counterparts: dict, show: Show) -> Change:
    """Neighbours come from the new state: the nearest siblings that survived."""

    def survivor(siblings) -> etree._Element | None:
        return next((counterparts[s] for s in siblings if s in counterparts), None)

    previous = survivor(old.itersiblings(preceding=True))
    following = survivor(old.itersiblings())
    return _change("delete", old, show(old), None, previous, following, show)


def _holds_text(element: etree._Element) -> bool:
    return bool((element.text or "").strip()) or any(
        child.tag in INLINE_TAGS for child in element
    )


def _is_leaf(old: etree._Element, new: etree._Element) -> bool:
    """Whether a difference is reported on this element rather than inside it."""
    if old.tag == "bullet" or _holds_text(old) or _holds_text(new):
        return True
    return len(old) == 0 and len(new) == 0


def _start_tag(element: etree._Element) -> str:
    attributes = "".join(
        f" {name}={quoteattr(value)}" for name, value in element.attrib.items()
    )
    return f"<{element.tag}{attributes}>"


def _key(element: etree._Element) -> str:
    """What identifies an element among its siblings; else its whole content."""
    parent = element.getparent()
    if parent.getparent() is None:
        if element.tag in RESERVED_IDS:
            return element.tag
        return f"section {element.get('id')}"
    if element.tag in RECORD_TAGS or element.tag == "ref":
        return f"{element.tag} {element.get('id')}"
    if element.tag == "profile":
        return f"profile {element.get('network')}"
    if parent.tag in ("meta", "header", "location", "contact"):
        return element.tag
    if element.tag == "option":
        return f"option {element.get('name')}"
    if element.tag in ("order", "location", "contact", "stack"):
        return element.tag
    return serialize(element)


def _pairs(
    old: list[etree._Element], new: list[etree._Element]
) -> Iterator[tuple[etree._Element | None, etree._Element | None]]:
    """Match up the children of two versions of an element."""
    old_keys, new_keys = list(map(_key, old)), list(map(_key, new))
    matcher = difflib.SequenceMatcher(a=old_keys, b=new_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        removed, added = old[i1:i2], new[j1:j2]
        if tag == "equal":
            yield from zip(removed, added, strict=True)
            continue
        # An edited element without a key shows up as a replacement: pair it
        # with the new element of the same name that took its place.
        while removed and added:
            first, second = removed[0], added[0]
            keyless = _key(first) == serialize(first)
            if first.tag == second.tag and keyless:
                yield removed.pop(0), added.pop(0)
            elif len(removed) >= len(added):
                yield removed.pop(0), None
            else:
                yield None, added.pop(0)
        yield from ((element, None) for element in removed)
        yield from ((None, element) for element in added)


def _root_pairs(old: etree._Element, new: etree._Element):
    """Top-level parts match by name or id; their sequence follows layout/order."""
    remaining = {_key(child): child for child in new}
    pairs = [(child, remaining.pop(_key(child), None)) for child in old]
    return [*pairs, *((None, child) for child in remaining.values())]


def _is_reordering(old: etree._Element, new: etree._Element) -> bool:
    if old.tag != "order":
        return False
    before = [ref.get("id") for ref in old]
    after = [ref.get("id") for ref in new]
    return before != after and sorted(before) == sorted(after)


def _compare(old: etree._Element, new: etree._Element, show: Show) -> Iterator[Change]:
    if serialize(old) == serialize(new):
        return
    if old.tag != new.tag or _is_leaf(old, new) or _is_reordering(old, new):
        yield _replaced(new, show(old), show(new), show)
        return
    if dict(old.attrib) != dict(new.attrib):
        # Showing the whole element would repeat everything inside it.
        yield _replaced(new, _start_tag(old), _start_tag(new), show)
    at_root = old.getparent() is None
    pairs = _root_pairs(old, new) if at_root else list(_pairs(list(old), list(new)))
    counterparts = {a: b for a, b in pairs if a is not None and b is not None}
    for first, second in pairs:
        if first is None:
            yield _inserted(second, show)
        elif second is None:
            yield _deleted(first, counterparts, show)
        else:
            yield from _compare(first, second, show)


def diff(
    before_root: etree._Element,
    after_root: etree._Element,
    show: Show = serialize,
) -> list[Change]:
    """Every change that turns ``before_root`` into ``after_root``.

    ``show`` writes the XML snippets; differences are found on the real content.
    """
    return list(_compare(before_root, after_root, show))
