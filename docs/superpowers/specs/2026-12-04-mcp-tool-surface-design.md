# Design: tighten the MCP tool surface (22 -> 20 tools)

Status: approved 2026-12-04.

## Intent

Make tool names say what they do and remove pairs that a client has to
choose between. No old aliases are kept.

## Changes

1. `update_resume_section` becomes `replace_resume_section`. Same parameters
   and behaviour. The docstring says that `header` is the exception: its keys
   are merged, and omitted keys are kept.
2. `set_section_visibility` and `set_section_order` become
   `set_resume_layout(version_name, order=None, hidden=None)`.
   - An omitted argument leaves that part of the layout unchanged.
   - `hidden` is the complete list of hidden sections; `[]` shows everything.
   - `order=[]` restores document order.
   - An unknown section id in either list raises, and nothing is saved.
     `skipped_ids` goes away.
   - Passing neither argument raises.
   - Returns the updated layout in the same shape as `get_resume_layout`.
3. `render_resume_pdf` and `render_resume_to_overleaf` become
   `export_resume(version_name, format)`, `format` being `pdf` or `overleaf`
   and required.
   - Returns `public_url`, `filename`, `output_path`, `latex_assets_dir`;
     `overleaf` adds `overleaf_url`. `output_path` replaces `pdf_path` and
     `zip_path`.
   - The two build functions stay separate: only PDF needs the compile
     service.

## Approaches considered

- Keep all five tools and only improve docstrings: nothing breaks, but the
  misleading name and the paired choices remain.
- Rename and merge, keeping old names as aliases: nothing breaks, but the
  tool list grows.
- Rename and merge with no aliases (chosen): smallest surface; clients that
  hard-code old names must update.

## Non-goals

No change to storage format, the other tools, authentication or CORS.

## Also to update

Agent prompt, docs generator sections, generated tool reference, README,
contract and layout tests.
