"""Paths: the address of one element of a resume.

``experience/entry[@id='k7']/bullet[3]``: the first step is ``meta``,
``header``, ``layout`` or a section id; later steps are ``name``, ``name[n]``
(counting from 1) or ``name[@attr='value']``. Nothing else of XPath is
accepted. The empty path is the whole resume.
"""

from __future__ import annotations

import re

import rapidfuzz
from lxml import etree

from .document import RESERVED_IDS, sections
from .ids import RECORD_TAGS

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_STEP = re.compile(
    rf"(?P<name>{_NAME})"
    rf"(?:\[(?:(?P<index>[1-9][0-9]*)|@(?P<attr>{_NAME})='(?P<value>[^']*)')\])?"
)
#: element -> the attribute that tells its siblings apart
_KEY_ATTRIBUTES = {
    **dict.fromkeys(RECORD_TAGS, "id"),
    "ref": "id",
    "profile": "network",
    "option": "name",
}


def _steps(path: str) -> list[re.Match[str]]:
    steps = []
    position = 0
    while True:
        match = _STEP.match(path, position)
        if not match:
            break
        steps.append(match)
        position = match.end()
        if position == len(path):
            if steps[0].group() == steps[0]["name"]:
                return steps
            break
        if path[position] != "/":
            break
        position += 1
    raise ValueError(
        f"Invalid path '{path}'. Write steps such as "
        "experience/entry[@id='k7']/bullet[2]; the first is meta, header, "
        "layout or a section id."
    )


def _top_level_hint(root: etree._Element, name: str) -> str:
    names = ["meta", "header", "layout", *(s.get("id") for s in sections(root))]
    closest = rapidfuzz.process.extractOne(name, names)
    return f" Did you mean '{closest[0]}'? Top-level names: {', '.join(names)}"


def resolve(root: etree._Element, path: str) -> etree._Element:
    """The one element ``path`` names; ``ValueError`` if none or several do."""
    if not path:
        return root
    current = root
    for depth, step in enumerate(_steps(path)):
        name = step["name"]
        if depth == 0 and name not in RESERVED_IDS:
            found = [s for s in sections(root) if s.get("id") == name]
        else:
            found = [child for child in current if child.tag == name]
        if step["index"]:
            number = int(step["index"])
            found = found[number - 1 : number]
        elif step["attr"]:
            found = [
                child for child in found if child.get(step["attr"]) == step["value"]
            ]
        if len(found) != 1:
            message = (
                f"Path '{path}': step '{step.group()}' matched {len(found)} "
                "elements; a path must name exactly one."
            )
            if depth == 0 and not found:
                message += _top_level_hint(root, name)
            raise ValueError(message)
        current = found[0]
    return current


def _step_of(element: etree._Element, parent: etree._Element) -> str:
    siblings = [child for child in parent if child.tag == element.tag]
    attr = _KEY_ATTRIBUTES.get(element.tag)
    if attr:
        value = element.get(attr)
        same = [child for child in siblings if child.get(attr) == value]
        if value is not None and "'" not in value and len(same) == 1:
            return f"{element.tag}[@{attr}='{value}']"
    if len(siblings) == 1:
        return element.tag
    return f"{element.tag}[{siblings.index(element) + 1}]"


def path_of(element: etree._Element) -> str:
    """The canonical path of an element within its resume."""
    steps: list[str] = []
    while (parent := element.getparent()) is not None:
        if parent.getparent() is None:
            reserved = element.tag in RESERVED_IDS
            steps.append(element.tag if reserved else element.get("id"))
        else:
            steps.append(_step_of(element, parent))
        element = parent
    return "/".join(reversed(steps))
