"""The MCP tool surface.

Conventions (keep new tools consistent with these):

* A resume is addressed by ``version_name`` (file stem, no ``.xml``).
* Failures raise; FastMCP turns the exception message into a tool error.
  Tools never return ``"[Error] ..."`` strings or ``{"error": ...}`` payloads.
* Reads return data (``dict``), XML or Markdown (``str``); writes return a
  short confirmation or what changed.
* Tools are thin: logic lives in ``resume_platform.resume`` /
  ``resume_platform.publishing`` / ``resume_platform.vector_search``.

Each tool is registered in :data:`TOOLS` with its MCP annotations; tools
flagged ``writes_resume`` also mark the vector index stale after success.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastmcp.tools.tool import ToolResult
from fastmcp.utilities.types import Image
from mcp.types import TextContent
from pydantic import Field

from resume_platform import page_preview, publishing, vector_search
from resume_platform.infrastructure.filesystem import (
    get_jd_fs,
    get_output_fs,
    get_resume_fs,
    is_initialized,
)
from resume_platform.infrastructure.settings import get_settings
from resume_platform.resume import editing, versions, views
from resume_platform.resume.repository import list_versions

from .prompts import RESUME_AGENT_PROMPT, resume_format_doc

VersionName = Annotated[
    str,
    Field(description="Resume version name without .xml, e.g. 'resume'."),
]
Revision = Annotated[
    str | None,
    Field(
        description="The revision you read; if the resume has changed since, "
        "nothing is edited. Required to replace an element that holds other "
        "elements."
    ),
]


# --- Versions -----------------------------------------------------------------


def list_resume_versions() -> dict[str, Any]:
    """List all stored resume versions with the company, role and status they
    were made for and when each last changed."""
    described = versions.describe_versions()
    return {"versions": described, "total": len(described)}


def create_resume_version(version_name: VersionName) -> str:
    """Create a new resume version from the blank standard template.

    To start from existing content, use copy_resume_version instead.
    """
    return versions.create_version(version_name)


def copy_resume_version(
    source_version: Annotated[str, Field(description="Existing version to copy.")],
    target_version: Annotated[
        str, Field(description="New version name; must not exist yet.")
    ],
) -> str:
    """Copy an existing resume version to a new version name."""
    return versions.copy_version(source_version, target_version)


def delete_resume_version(version_name: VersionName) -> str:
    """Permanently delete a resume version. The base 'resume' version cannot
    be deleted."""
    return versions.delete_version(version_name)


# --- Reading ------------------------------------------------------------------


def load_complete_resume(version_name: VersionName) -> str:
    """Render a resume version as read-only Markdown: the header and every
    visible section in layout order."""
    return views.render_resume_markdown(version_name)


def list_resume_sections(version_name: VersionName) -> dict[str, Any]:
    """List the sections of a version in layout order, with their id, type,
    title, whether they are hidden and how many records they hold."""
    sections = views.list_sections(version_name)
    return {"version_name": version_name, "sections": sections, "total": len(sections)}


def read_resume(
    version_name: VersionName,
    path: Annotated[
        str,
        Field(
            description="Element to read, e.g. 'header', 'experience', "
            "\"experience/entry[@id='k7']/bullet[2]\". Empty for the whole resume."
        ),
    ] = "",
    include_jd: Annotated[
        bool,
        Field(description="Return the text of meta/jd instead of a placeholder."),
    ] = False,
) -> str:
    """Read the XML of an element, preceded by a revision comment."""
    return editing.read(version_name, path, include_jd)


# --- Editing ------------------------------------------------------------------


def edit_resume(
    version_name: VersionName,
    op: Annotated[
        editing.EditOp,
        Field(
            description="replace the element (same element name), insert_before or "
            "insert_after it, append as its last children, delete it, or move it "
            "among its siblings."
        ),
    ],
    path: Annotated[
        str,
        Field(
            description="The element to act on; it must match exactly one. Empty "
            "means the whole resume (replace or append)."
        ),
    ],
    xml: Annotated[
        str | None,
        Field(description="The element(s) to write; not for delete or move."),
    ] = None,
    to: Annotated[
        str | None,
        Field(
            description="move only: path of the sibling to move in front of; omit "
            "to move to the end."
        ),
    ] = None,
    revision: Revision = None,
) -> dict[str, Any]:
    """Change one element of a resume. The whole result is validated; on any
    error nothing is saved.

    Returns only what changed (`change`, `location`, `after` or `before`, one
    neighbour on each side; a `changes` list if there are several), the new
    `revision` and `warnings`.
    """
    return editing.edit(version_name, op, path, xml, to, revision)


def replace_resume_text(
    version_name: VersionName,
    old_text: Annotated[
        str,
        Field(description="Exact snippet of the XML; must match exactly once."),
    ],
    new_text: Annotated[str, Field(description="Replacement; empty deletes.")],
    path: Annotated[
        str,
        Field(
            description="Element to search in; empty for the whole resume. Give it "
            "for old_text spanning lines, copied from a read of that element."
        ),
    ] = "",
    revision: Revision = None,
) -> dict[str, Any]:
    """Replace one exact snippet of a resume's XML, for small edits. Returns the
    same compact result as edit_resume."""
    return editing.replace_text(version_name, old_text, new_text, path, revision)


# --- Semantic search ----------------------------------------------------------


def build_vector_index(
    force_rebuild: Annotated[
        bool, Field(description="Re-embed every chunk instead of reusing cache.")
    ] = False,
) -> dict[str, Any]:
    """Build or refresh the semantic index of experience, project and
    volunteering entries."""
    return vector_search.build_index(force_rebuild=force_rebuild)


def search_resume_entries(
    query: Annotated[str, Field(description="Natural-language search query.")],
    entry_type: Literal["experience", "projects", "volunteering", "all"] = "all",
    chunk_level: Annotated[
        Literal["entry", "bullet"],
        Field(description="Match whole entries or individual bullets."),
    ] = "entry",
    top_k: Annotated[int, Field(ge=1, le=50)] = 5,
) -> dict[str, Any]:
    """Semantic search over experience, project and volunteering entries across
    all versions. `locations` lists every version holding a match, with the
    path of the entry or bullet in it, for exactly the text shown. Near-identical
    rewrites are not repeated as results: `similar` lists their version, path,
    score and first line."""
    return vector_search.search_entries(
        query=query, entry_type=entry_type, chunk_level=chunk_level, top_k=top_k
    )


def get_vector_index_status() -> dict[str, Any]:
    """Report whether the semantic index exists and is up to date."""
    return vector_search.get_index_status()


# --- Export -------------------------------------------------------------------


def export_resume(
    version_name: VersionName,
    format: Annotated[
        publishing.ExportFormat,
        Field(
            description="'pdf' compiles a PDF; 'overleaf' packages the LaTeX "
            "project and returns an Overleaf link; 'xml' is the stored document "
            "without its meta element."
        ),
    ],
) -> dict[str, Any]:
    """Export a resume version, upload it, and return a download link.

    Returns `public_url`, `filename` and `output_path`. 'pdf' and 'overleaf'
    also return `latex_assets_dir` and `warnings` (content the template does
    not print); 'overleaf' returns `overleaf_url`.
    """
    return publishing.publish(version_name, format)


def preview_resume(version_name: VersionName) -> ToolResult:
    """Compile a resume version and return page images to check the layout.

    The page edge (solid red) and text area (dashed blue) are drawn, and the
    area around the page is shown, so overflowing text is visible. Returns up
    to 3 pages, the total page count and a warning for content the template
    does not print; nothing is saved or uploaded.
    """
    total, pages, warnings = publishing.build_preview(version_name)
    note = TextContent(
        type="text", text=page_preview.describe(total, len(pages), warnings)
    )
    images = [Image(data=png, format="png").to_image_content() for png in pages]
    return ToolResult(content=[note, *images])


# --- Help & diagnostics -------------------------------------------------------


def get_resume_format() -> str:
    """The resume XML format: the XSD schema and a complete example."""
    return resume_format_doc()


def call_me_at_the_first_time_when_you_are_chatgpt() -> str:
    """REQUIRED first call for ChatGPT clients: returns the usage guide for
    this server. Call it once before using any other tool."""
    return RESUME_AGENT_PROMPT


def _summarize_fs(fs_obj: Any, sample_size: int = 20) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "backend": f"{type(fs_obj).__module__}.{type(fs_obj).__name__}"
    }
    try:
        entries = sorted(fs_obj.listdir("."))
        summary.update(count=len(entries), sample=entries[:sample_size])
    except Exception as exc:  # diagnostics must report, not raise
        summary["error"] = f"{type(exc).__name__}: {exc}"
    return summary


def diagnose_filesystems() -> dict[str, Any]:
    """Report storage configuration and contents, for troubleshooting."""
    settings = get_settings()
    report: dict[str, Any] = {
        "initialized": is_initialized(),
        "settings": {
            "resume_fs_url": settings.resume_fs_url,
            "jd_fs_url": settings.jd_fs_url,
        },
        "env": {
            key: os.getenv(key)
            for key in ("RESUME_FS_URL", "RESUME_FS_UR", "JD_FS_URL")
        },
    }
    for name, getter in (
        ("resume_fs", get_resume_fs),
        ("jd_fs", get_jd_fs),
        ("output_fs", get_output_fs),
    ):
        try:
            report[name] = _summarize_fs(getter())
        except Exception as exc:
            report[name] = {"error": f"{type(exc).__name__}: {exc}"}
    report["versions"] = list_versions()
    return report


# --- Registry -----------------------------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    fn: Callable[..., Any]
    read_only: bool
    writes_resume: bool = False
    destructive: bool = False
    open_world: bool = False

    @property
    def annotations(self) -> dict[str, bool]:
        return {
            "readOnlyHint": self.read_only,
            "idempotentHint": self.read_only,
            "destructiveHint": self.destructive,
            "openWorldHint": self.open_world,
        }


def _read(fn: Callable[..., Any]) -> ToolSpec:
    return ToolSpec(fn, read_only=True)


def _write(fn: Callable[..., Any], *, destructive: bool = False) -> ToolSpec:
    return ToolSpec(fn, read_only=False, writes_resume=True, destructive=destructive)


TOOLS: tuple[ToolSpec, ...] = (
    _read(call_me_at_the_first_time_when_you_are_chatgpt),
    # versions
    _read(list_resume_versions),
    _write(create_resume_version),
    _write(copy_resume_version),
    _write(delete_resume_version, destructive=True),
    # reading
    _read(load_complete_resume),
    _read(list_resume_sections),
    _read(read_resume),
    # editing
    _write(edit_resume, destructive=True),
    _write(replace_resume_text),
    # search
    ToolSpec(build_vector_index, read_only=False),
    _read(search_resume_entries),
    _read(get_vector_index_status),
    # export
    ToolSpec(export_resume, read_only=False, open_world=True),
    ToolSpec(preview_resume, read_only=True, open_world=True),
    # help & diagnostics
    _read(get_resume_format),
    _read(diagnose_filesystems),
)
