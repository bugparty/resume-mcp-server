# Architecture

```
src/resume_platform/
├── interfaces/mcp/        # MCP adapter — thin
│   ├── server.py          # builds the FastMCP app, HTTP/stdio entry points
│   ├── tools.py           # one function per tool + the TOOLS registry
│   ├── telemetry.py       # call logging, failure log, /error-logs
│   ├── auth.py            # password OAuth for the HTTP transport
│   └── prompts.py         # agent prompt, XML format documentation
├── resume/                # the domain
│   ├── document.py        # safe XML parsing, XSD validation, canonical form
│   ├── model.py           # the resume as template-neutral data
│   ├── ids.py             # stable record ids
│   ├── locate.py          # paths naming one element
│   ├── changes.py         # what differs between two states, compactly
│   ├── editing.py         # read / edit by path, validated before saving
│   ├── repository.py      # <version>.xml persistence, name validation
│   ├── versions.py        # create / copy / describe / delete versions
│   └── views.py           # Markdown preview and section list
├── latex_renderer.py      # model -> LaTeX through a template package
├── template_manifest.py   # what a template package prints, and its headings
├── latex_compile.py       # the remote LaTeX compile service
├── publishing.py          # PDF / Overleaf / XML export to output storage + S3
├── page_preview.py        # PDF pages -> PNGs with page boundaries marked
├── vector_search.py       # Chroma index over experience-like entries
├── legacy_import.py       # one-way conversion of the former YAML versions
├── paths.py               # repo locations (templates, schemas)
└── infrastructure/        # settings, filesystems, bootstrap, S3, embeddings
```

Dependencies point inward: `interfaces` → `publishing` / `vector_search` →
`resume` → `infrastructure`. Nothing in `resume/` knows about MCP. This and
the other house rules are listed in [golden-principles.md](golden-principles.md)
and enforced by `tests/test_structure.py`.

## Runtime lifecycle

Importing modules has no side effects. Each entry point calls
`infrastructure.bootstrap.bootstrap()` once, which resolves settings and opens
the resume / JD / output filesystems (local directories or S3 via
PyFilesystem2). The MCP server does this in `server.start_runtime()`; tests
do it per test in `tests/conftest.py`. See
[ADR-0001](adr/0001-composition-root-and-runtime-lifecycle.md).

## Data model

One XML document per version (`resumes/<version_name>.xml`), validated by
`schemas/resume.xsd` plus the few rules XSD cannot say (`resume/document.py`).
`schemas/example_resume.xml` shows every section type. A document holds `meta`
(what the version is for; never printed or exported), `header`, `layout`
(template, section order, template options) and the sections: semantic ones
(`summary`, `experience`, `education`, ...) and the generic `list` and
`entries`. Records have a short stable `id`, so a path such as
`experience/entry[@id='k7']` keeps working when entries move. New versions
start from `templates/resume_template.xml`.

Storage is canonical: `save_document` validates and serialises one way, and a
failed save writes nothing. The server refuses to start while unmigrated YAML
versions remain in storage.

Editing (`resume/editing.py`) works on a copy: apply one operation, keep the
server's meta timestamps and an unmentioned job description, keep
`layout/order` in step with the sections, validate the whole document, and
only then save. A per-version lock and the optional `revision` (a hash of the
stored file) keep edits from overwriting each other. The result lists only the
changed elements.

Templates, the Markdown preview and vector search read the data model
(`resume/model.py`), not the XML. A template is a package directory such as
`templates/awesome-cv/`: Jinja templates, class, fonts and a manifest saying
which layouts it uses and which fields it prints; anything it leaves out is
reported as a warning on export and preview.

## MCP tool conventions

- Address resumes by `version_name`.
- Raise on failure with an actionable message; FastMCP returns it as a tool
  error. Do not return `"[Error] ..."` strings or `{"error": ...}` payloads.
- Reads return dicts, XML or Markdown; writes return a short result.
- Keep tool functions thin; put logic in the domain modules.

### Adding a tool

1. Implement the behaviour in the domain (`resume/`, `publishing.py`, …) with
   unit tests.
2. Add a function to `interfaces/mcp/tools.py` using the `VersionName`
   annotated type, with a docstring written for the LLM.
3. Register it in `TOOLS` (`_read`, `_write`, or a `ToolSpec` for special
   annotations). `_write` tools automatically mark the vector index stale.
4. Add it to `EXPECTED_TOOLS` and a round-trip test in
   `tests/test_mcp_server.py`.
5. Add it to a section in `scripts/generate_mcp_docs.py` and regenerate
   `docs/mcp_tools.md` (a test fails if you forget).
