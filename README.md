# Resume MCP Server

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant
(Claude, ChatGPT, any MCP client) manage your resume: keep several tailored
versions, edit them section by section, search your past experience
semantically, and export polished PDFs (LaTeX, awesome-cv) or Overleaf
projects.

Resumes are stored as XML (one file per version), validated against
[schemas/resume.xsd](schemas/resume.xsd). The content is separate from the
template that prints it. The assistant reads and edits any element by a path
such as `experience/entry[@id='k7']/bullet[2]`; every edit is validated as a
whole before it is saved, and returns only what changed.

## Quick start

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp sample.env .env          # optional: storage, PDF upload, embedding keys
uv run resume-mcp           # stdio transport, for Claude Desktop / Claude Code
uv run resume-mcp --transport http --port 8000   # HTTP: /mcp and /sse
```

Storage that still holds YAML resumes from an earlier version must be migrated
first, or the server refuses to start. Review the report, then convert:

```bash
uv run python scripts/migrate_yaml_to_xml.py            # report only
uv run python scripts/migrate_yaml_to_xml.py --apply    # convert; YAML is archived
```

See [docs/deployment.md](docs/deployment.md#migrating-yaml-resumes-to-xml)
before migrating live storage.

### Connect a client

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "resume": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/resume-mcp-server", "resume-mcp"]
    }
  }
}
```

Claude Code: `claude mcp add resume -- uv run --directory /path/to/resume-mcp-server resume-mcp`

ChatGPT / remote clients: run the HTTP transport and expose it, e.g.
`cloudflared tunnel --url http://localhost:8000`, then use
`https://<tunnel>/mcp` as the server URL. See [docs/deployment.md](docs/deployment.md)
for Docker and Kubernetes.

Before exposing the HTTP transport, set up
[password authentication](docs/deployment.md#authentication); without it
anyone with the URL can read and change your resumes.

## Tools

All tools address a resume by `version_name` (e.g. `resume`, without
`.xml`).

| Area | Tools |
|---|---|
| Versions | `list_resume_versions`, `create_resume_version`, `copy_resume_version`, `delete_resume_version` |
| Reading | `load_complete_resume`, `list_resume_sections`, `read_resume` |
| Editing | `edit_resume`, `replace_resume_text` |
| Search | `search_resume_entries`, `build_vector_index`, `get_vector_index_status` |
| Export | `export_resume`, `preview_resume` |
| Help | `get_resume_format`, `diagnose_filesystems` |

Full parameter reference: [docs/mcp_tools.md](docs/mcp_tools.md) (generated
from the code).

## Configuration

Everything is optional and set via environment variables (or `.env`); see
the commented [sample.env](sample.env). The main knobs:

- **Storage** — `RESUME_DATA_DIR` / `RESUME_JD_DIR` (default `data/resumes`,
  `data/jd`), or `RESUME_FS_URL` / `JD_FS_URL` for any PyFilesystem2 URL such
  as `s3://bucket/prefix`.
- **PDF export** — `LATEX_COMPILE_API_URL` (the external
  [LaTeX compile service](docs/latex_compile_api.md)) and `RESUME_S3_*` for
  uploading the result.
- **Semantic search** — `EMBEDDING_PROVIDER` plus `GOOGLE_API_KEY` or
  `OPENAI_API_KEY`.

In HTTP mode, `GET /health` is a liveness probe and `GET /error-logs`
(`?tool_name=&failure_kind=&limit=&offset=`) lists recent failed tool calls.

## Development

```bash
./run_tests.sh                       # full suite + coverage (what CI runs)
./run_tests.sh -k layout             # extra args go to pytest
uv run ruff check --fix . && uv run ruff format .   # lint + format (CI checks both)
uv run python scripts/generate_mcp_docs.py   # after changing any tool
```

Tests run every tool through a real in-memory MCP client against a private
copy of `tests/fixtures/test_data`, so they never touch your data. See
[docs/architecture.md](docs/architecture.md) for the code layout and how to
add a tool.

Other scripts in `scripts/`: `render_resume_cli.py` (render/compile from the
command line), `convert_latex_resumes.py` (import old LaTeX resumes) and
`migrate_yaml_to_xml.py` (convert the former YAML storage, see
[docs/deployment.md](docs/deployment.md#migrating-yaml-resumes-to-xml)).
