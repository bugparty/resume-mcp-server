# MCP Tool Surface Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Take the MCP server from 22 tools to 20 with clearer names and no old aliases.

**Architecture:** Tools in `interfaces/mcp/tools.py` stay thin and are listed in `TOOLS`. Layout merging lives in `resume/layout.py`; export dispatch lives in `publishing.py`.

**Tech Stack:** Python 3.12, FastMCP, pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-mcp-tool-surface-design.md`

## Global Constraints

- No aliases for removed tool names.
- Failures raise; tool bodies have at most 4 statements.
- Every task updates `EXPECTED_TOOLS` in `tests/test_mcp_server.py`, `SECTIONS` in `scripts/generate_mcp_docs.py`, `interfaces/mcp/prompts.py` and `README.md` for the names it changes, then runs `uv run python scripts/generate_mcp_docs.py`.
- Every task ends with `./run_tests.sh`, `uv run ruff check .` and `uv run ruff format --check .` all passing.
- Leave the historical `docs/mcp_tools_refactor_plan.md` unchanged.
- Commit only if the user has asked for commits; branch off `main` first.

## Review Focus

- Valid `order` plus an unknown id in `hidden`: raises, and neither part is saved (Task 2).
- `set_resume_layout` with only `version_name`: raises instead of silently doing nothing (Task 2).
- `replace_resume_section` on `header` with one key: other header keys survive (Task 1).
- Passing only `order` while a section is hidden: it stays hidden (Task 2).
- `export_resume` with `format="docx"`: tool error, nothing built or uploaded (Task 3).

---

### Task 1: Rename to `replace_resume_section`

**Files:** `interfaces/mcp/tools.py`, `tests/test_mcp_server.py`, plus the files in Global Constraints.

**Interfaces:** Produces tool `replace_resume_section(version_name, section_id, new_content) -> str`. The domain function `editing.update_section` keeps its name.

- [ ] **Step 1: Write the failing tests.** In `tests/test_mcp_server.py` rename the `EXPECTED_TOOLS` key and `test_update_resume_section` (to `test_replace_resume_section`), and add:

```python
def test_replace_header_section_keeps_omitted_keys() -> None:
    call(
        "replace_resume_section",
        version_name="resume",
        section_id="header",
        new_content="## Header\nposition: Staff Engineer",
    )
    header = call("read_resume_text", version_name="resume", section_id="header")
    assert "position: Staff Engineer" in header
    assert "first_name:" in header
```

- [ ] **Step 2:** `uv run pytest tests/test_mcp_server.py -q` fails: unknown tool `replace_resume_section`.
- [ ] **Step 3:** Rename the function and its `TOOLS` entry. Docstring: "Replace one whole section with new Markdown; anything left out is removed. Exception: for 'header', keys are merged and omitted keys are kept. Prefer the text tools for small edits. Only one section per call."
- [ ] **Step 4:** Update references, regenerate docs, run the checks.

### Task 2: Merge into `set_resume_layout`

**Files:** `resume/layout.py`, `interfaces/mcp/tools.py`, `tests/test_versions_and_layout.py`, `tests/test_mcp_server.py`, `tests/test_resume_operations.py`, plus the files in Global Constraints.

**Interfaces:** Produces `layout.set_layout(version_name: str, order: list[str] | None = None, hidden: list[str] | None = None) -> dict[str, Any]`, returning `{"section_order", "section_disabled"}`; and tool `set_resume_layout` with the same parameters, adding `version_name` to the result. Removes `set_section_visibility` and `set_section_order` from both layers.

- [ ] **Step 1: Write the failing tests.** Replace the hide/show, unknown-id and skipped-ids tests in `tests/test_versions_and_layout.py` with:

```python
def test_hide_and_show_sections() -> None:
    hidden = layout.set_layout("resume", hidden=["summary"])
    assert hidden["section_disabled"] == {"summary": True}
    assert "## Summary" not in views.render_resume_markdown("resume")

    shown = layout.set_layout("resume", hidden=[])
    assert shown["section_disabled"] == {}
    assert "## Summary" in views.render_resume_markdown("resume")


def test_order_only_keeps_hidden_sections() -> None:
    layout.set_layout("resume", hidden=["education"])
    result = layout.set_layout("resume", order=["skills", "summary"])
    assert result["section_order"] == ["skills", "summary"]
    assert result["section_disabled"] == {"education": True}
    rendered = views.render_resume_markdown("resume")
    assert rendered.index("## Skills") < rendered.index("## Summary")


def test_empty_order_restores_document_order() -> None:
    layout.set_layout("resume", order=["skills", "summary"])
    assert layout.set_layout("resume", order=[])["section_order"] == []


@pytest.mark.parametrize(
    "changes",
    [{"order": ["skills", "nope"]}, {"order": ["skills"], "hidden": ["nope"]}],
)
def test_unknown_id_raises_and_saves_nothing(changes) -> None:
    before = layout.get_layout("resume")
    with pytest.raises(repository.SectionNotFoundError):
        layout.set_layout("resume", **changes)
    assert layout.get_layout("resume") == before


def test_set_layout_requires_a_change() -> None:
    with pytest.raises(ValueError, match="order.*hidden"):
        layout.set_layout("resume")
```

In `test_list_sections_includes_header_and_hints` and `tests/test_resume_operations.py`, switch the calls to `set_layout`. In `tests/test_mcp_server.py`: `EXPECTED_TOOLS["set_resume_layout"] = ({"version_name"}, {"order", "hidden"}, False)`; `test_layout_tools` makes one call with `order=["skills"], hidden=["summary"]` and asserts both in the result; the index-invalidation test expects the reason `set_resume_layout`.

- [ ] **Step 2:** `uv run pytest tests/test_versions_and_layout.py -q` fails: no attribute `set_layout`.
- [ ] **Step 3:** Implement `set_layout`: validate every id with `find_section` before changing anything, then one `save_resume`. Empty values remove the style key. Add the tool, registered with `_write`; its parameter descriptions state that `hidden` is the complete list and that an omitted argument is unchanged.
- [ ] **Step 4:** Update references, regenerate docs, run the checks.

### Task 3: Merge into `export_resume`

**Files:** `publishing.py`, `interfaces/mcp/tools.py`, `tests/test_publishing.py`, `tests/test_mcp_server.py`, plus the files in Global Constraints.

**Interfaces:** Produces `publishing.ExportFormat = Literal["pdf", "overleaf"]`, `publishing.publish(version_name: str, format: ExportFormat) -> dict[str, str]`, and tool `export_resume(version_name, format)` with `format` required. `publish_pdf` and `publish_overleaf` stay, returning `output_path` in place of `pdf_path` / `zip_path`.

- [ ] **Step 1: Write the failing tests.** In `tests/test_publishing.py` change the expected keys to `output_path`. In `tests/test_mcp_server.py`: `EXPECTED_TOOLS["export_resume"] = ({"version_name", "format"}, set(), False)`; move the `openWorldHint` assertion to `export_resume`; replace the delegation test:

```python
def test_export_resume_delegates_to_publishing(monkeypatch) -> None:
    from resume_platform import publishing

    monkeypatch.setattr(publishing, "publish_pdf", lambda v: {"public_url": f"p/{v}"})
    monkeypatch.setattr(
        publishing, "publish_overleaf", lambda v: {"overleaf_url": f"o/{v}"}
    )
    assert call("export_resume", version_name="resume", format="pdf") == {
        "public_url": "p/resume"
    }
    assert call("export_resume", version_name="resume", format="overleaf") == {
        "overleaf_url": "o/resume"
    }
    assert "format" in call_error("export_resume", version_name="resume", format="docx")
```

- [ ] **Step 2:** `uv run pytest tests/test_publishing.py tests/test_mcp_server.py -q` fails on `output_path` and unknown tool `export_resume`.
- [ ] **Step 3:** Implement `publish`, rename the two keys, replace the two tools with `export_resume`, registered as `ToolSpec(export_resume, read_only=False, open_world=True)`. Its docstring lists the returned keys from the spec.
- [ ] **Step 4:** Update references, regenerate docs, run the checks. `git grep -nE "render_resume_pdf|render_resume_to_overleaf|set_section_(order|visibility)|update_resume_section" -- . ':!docs/mcp_tools_refactor_plan.md' ':!docs/superpowers'` prints nothing, apart from the existing test name `test_update_resume_section_preserves_plain_single_and_double_quotes`, which exercises the domain function.
