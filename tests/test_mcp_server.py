"""Contract tests for the MCP server, exercised through a real MCP client.

These pin down the public tool surface (names, parameters, annotations) and
check every tool end-to-end over the protocol, the same way Claude / ChatGPT
call it. If you add, rename or change a tool, update EXPECTED_TOOLS and the
generated docs (scripts/generate_mcp_docs.py).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp import Client
from mcp.shared.exceptions import McpError
from starlette.testclient import TestClient

from resume_platform import vector_search
from resume_platform.infrastructure.filesystem import get_resume_fs
from resume_platform.interfaces.mcp import server, telemetry
from resume_platform.paths import EXAMPLE_RESUME_PATH

# name -> (required params, optional params, readOnlyHint)
EXPECTED_TOOLS: dict[str, tuple[set[str], set[str], bool]] = {
    "call_me_at_the_first_time_when_you_are_chatgpt": (set(), set(), True),
    "list_resume_versions": (set(), set(), True),
    "create_resume_version": ({"version_name"}, set(), False),
    "copy_resume_version": ({"source_version", "target_version"}, set(), False),
    "delete_resume_version": ({"version_name"}, set(), False),
    "load_complete_resume": ({"version_name"}, set(), True),
    "list_resume_sections": ({"version_name"}, set(), True),
    "read_resume": ({"version_name"}, {"path", "include_jd"}, True),
    "edit_resume": ({"version_name", "op", "path"}, {"xml", "to", "revision"}, False),
    "replace_resume_text": (
        {"version_name", "old_text", "new_text"},
        {"path", "revision"},
        False,
    ),
    "build_vector_index": (set(), {"force_rebuild"}, False),
    "search_resume_entries": (
        {"query"},
        {"entry_type", "chunk_level", "top_k"},
        True,
    ),
    "get_vector_index_status": (set(), set(), True),
    "export_resume": ({"version_name", "format"}, set(), False),
    "preview_resume": ({"version_name"}, set(), True),
    "get_resume_format": (set(), set(), True),
    "diagnose_filesystems": (set(), set(), True),
}


def run(coro):
    return asyncio.run(coro)


async def _call(name: str, args: dict[str, Any] | None = None):
    async with Client(server.mcp) as client:
        return await client.call_tool(name, args or {}, raise_on_error=False)


def call(name: str, **args: Any) -> Any:
    """Call a tool over MCP; return its data, failing the test on tool errors."""
    result = run(_call(name, args))
    assert not result.is_error, result.content[0].text
    return result.data


def call_error(name: str, **args: Any) -> str:
    """Call a tool expected to fail; return the error text."""
    result = run(_call(name, args))
    assert result.is_error, f"{name} unexpectedly succeeded: {result.data!r}"
    return result.content[0].text


@pytest.fixture(autouse=True)
def error_log(tmp_path, monkeypatch):
    log = telemetry.ErrorEventLog(tmp_path / "errors.jsonl")
    monkeypatch.setattr(telemetry, "error_log", log)
    return log


# --- surface ------------------------------------------------------------------


def test_tool_surface_matches_contract() -> None:
    async def list_tools():
        async with Client(server.mcp) as client:
            return await client.list_tools()

    tools = {tool.name: tool for tool in run(list_tools())}
    assert set(tools) == set(EXPECTED_TOOLS)

    for name, (required, optional, read_only) in EXPECTED_TOOLS.items():
        schema = tools[name].inputSchema
        assert set(schema.get("required", [])) == required, name
        assert set(schema["properties"]) == required | optional, name
        assert tools[name].annotations.readOnlyHint is read_only, name
        assert tools[name].description, f"{name} has no description"


def test_parameters_are_documented_and_enums_exposed() -> None:
    async def list_tools():
        async with Client(server.mcp) as client:
            return await client.list_tools()

    tools = {tool.name: tool for tool in run(list_tools())}
    export = tools["export_resume"].inputSchema["properties"]
    assert export["format"]["enum"] == ["pdf", "overleaf", "xml"]
    assert "description" in export["version_name"]
    assert "description" in export["format"]
    edit = tools["edit_resume"].inputSchema["properties"]
    assert edit["op"]["enum"] == [
        "replace",
        "insert_before",
        "insert_after",
        "append",
        "delete",
        "move",
    ]
    assert all("description" in prop for prop in edit.values())


def test_destructive_tools_are_flagged() -> None:
    async def list_tools():
        async with Client(server.mcp) as client:
            return await client.list_tools()

    tools = {tool.name: tool for tool in run(list_tools())}
    assert tools["delete_resume_version"].annotations.destructiveHint is True
    assert tools["export_resume"].annotations.openWorldHint is True


# --- versions -----------------------------------------------------------------


def version_names() -> list[str]:
    return [item["name"] for item in call("list_resume_versions")["versions"]]


def test_version_lifecycle() -> None:
    assert "resume" in version_names()

    call("copy_resume_version", source_version="resume", target_version="google")
    call("create_resume_version", version_name="blank")
    listed = call("list_resume_versions")
    assert listed["total"] == len(listed["versions"])
    copy = next(item for item in listed["versions"] if item["name"] == "google")
    assert set(copy) == {"name", "company", "role", "status", "modified"}
    assert copy["modified"]
    assert "blank" in version_names()

    call("delete_resume_version", version_name="google")
    assert "google" not in version_names()


def test_version_errors_are_tool_errors() -> None:
    assert "base resume version" in call_error(
        "delete_resume_version", version_name="resume"
    )
    assert "already exists" in call_error(
        "create_resume_version", version_name="resume"
    )
    assert ".xml" in call_error("load_complete_resume", version_name="resume.xml")
    assert "not found" in call_error("load_complete_resume", version_name="missing")


# --- reading ------------------------------------------------------------------


def test_reading_tools() -> None:
    markdown = call("load_complete_resume", version_name="resume")
    assert markdown.startswith("# ")
    assert "## Summary" in markdown

    sections = call("list_resume_sections", version_name="resume")
    assert sections["sections"][0] == {
        "id": "summary",
        "type": "summary",
        "title": "Summary",
        "hidden": False,
        "records": 2,
    }
    assert sections["total"] == len(sections["sections"])


def test_editing_over_mcp() -> None:
    read = call("read_resume", version_name="resume", path="header/email")
    revision = read.split()[2]
    assert read.endswith("<email>test@example.com</email>")

    edited = call(
        "edit_resume",
        version_name="resume",
        op="replace",
        path="header/email",
        xml="<email>new@example.com</email>",
        revision=revision,
    )
    assert edited["location"] == "header/email"

    replaced = call(
        "replace_resume_text",
        version_name="resume",
        old_text="new@example.com",
        new_text="other@example.com",
    )
    assert replaced["after"] == "<email>other@example.com</email>"
    whole = call("read_resume", version_name="resume")
    assert "other@example.com" in whole and "<resume" in whole


def test_editing_errors_over_mcp() -> None:
    error = call_error(
        "edit_resume", version_name="resume", op="delete", path="header/first_name"
    )
    assert "first_name" in error and "line" in error
    assert "matched 0" in call_error(
        "read_resume", version_name="resume", path="nosuch"
    )
    # Invalid enum values are rejected by schema validation before the tool runs.
    call_error("edit_resume", version_name="resume", op="explode", path="header")


def test_server_refuses_unmigrated_storage() -> None:
    from resume_platform.infrastructure.filesystem import get_resume_fs

    get_resume_fs().writetext("old.yaml", "metadata: {}\n")
    with pytest.raises(RuntimeError, match="old.yaml.*migrate_yaml_to_xml"):
        server.start_runtime()
    with pytest.raises(RuntimeError, match="old.yaml"):
        server.create_http_app()


# --- index invalidation -------------------------------------------------------


def test_write_tools_mark_vector_index_stale(monkeypatch) -> None:
    reasons: list[str] = []
    monkeypatch.setattr(server, "mark_index_stale", reasons.append)

    call("list_resume_versions")
    call("list_resume_sections", version_name="resume")
    assert reasons == []

    call("copy_resume_version", source_version="resume", target_version="x")
    call("edit_resume", version_name="x", op="delete", path="header/email")
    assert reasons == ["copy_resume_version", "edit_resume"]

    call_error("delete_resume_version", version_name="resume")
    assert reasons == ["copy_resume_version", "edit_resume"]


def test_search_tools_delegate_to_vector_search(monkeypatch) -> None:
    seen = {}

    def fake_search(**kwargs):
        seen.update(kwargs)
        return {"results": [], "result_count": 0}

    monkeypatch.setattr(vector_search, "search_entries", fake_search)
    monkeypatch.setattr(vector_search, "get_index_status", lambda: {"stale": True})
    monkeypatch.setattr(
        vector_search, "build_index", lambda force_rebuild: {"built": force_rebuild}
    )

    assert call("search_resume_entries", query="kafka", entry_type="projects") == {
        "results": [],
        "result_count": 0,
    }
    assert seen == {
        "query": "kafka",
        "entry_type": "projects",
        "chunk_level": "entry",
        "top_k": 5,
    }
    assert call("get_vector_index_status") == {"stale": True}
    assert call("build_vector_index", force_rebuild=True) == {"built": True}


# --- rendering, help, diagnostics ---------------------------------------------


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


def test_help_and_diagnostics() -> None:
    doc = call("get_resume_format")
    assert "<xs:schema" in doc
    assert '<experience id="experience"' in doc
    assert "small-caps line" in doc and "plain text" in doc

    assert "version_name" in call("call_me_at_the_first_time_when_you_are_chatgpt")

    report = call("diagnose_filesystems")
    assert report["initialized"] is True
    assert "resume" in report["versions"]
    assert report["resume_fs"]["count"] >= 1


def test_prompt_and_resources() -> None:
    async def go():
        async with Client(server.mcp) as client:
            prompt = await client.get_prompt("resume_agent_prompt")
            resume = await client.read_resource("data://resumes/resume.xml")
            jd = await client.read_resource("data://jd/tesla.txt")
            return prompt, resume, jd

    prompt, resume, jd = run(go())
    text = prompt.messages[0].content.text
    assert "version_name" in text
    # The rules the agent needs for search results, facts, numbers and deletion.
    for phrase in ("`similar`", "never invent", "not facts", "Ask the user before"):
        assert phrase in text
    assert resume[0].text.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert jd[0].text


@pytest.mark.parametrize(
    "uri,message",
    [
        # Clients normalise "..", so the read stays inside the resume store.
        ("data://resumes/../resume_template.xml", "File not found"),
        # An encoded separator survives normalisation and hits our guard.
        ("data://resumes/..%2Fsecret.xml", "Parent directory references"),
        ("data://etc/passwd", "Path must start with"),
    ],
)
def test_resource_cannot_escape_storage(uri: str, message: str) -> None:
    async def read():
        async with Client(server.mcp) as client:
            return await client.read_resource(uri)

    with pytest.raises(McpError, match=message):
        run(read())


# --- telemetry ----------------------------------------------------------------


def test_failed_tool_calls_are_recorded(error_log) -> None:
    call_error("load_complete_resume", version_name="missing")
    events, parse_errors = error_log.read()
    assert parse_errors == 0
    [event] = events
    assert event["tool_name"] == "load_complete_resume"
    assert event["failure_kind"] == "exception"
    assert event["error_type"] == "ResumeNotFoundError"
    assert event["kwargs"] == {"version_name": "missing"}
    assert "Traceback" in event["traceback"]


def test_in_band_error_payloads_are_recorded(error_log) -> None:
    @telemetry.log_tool_call
    def legacy_tool() -> str:
        return json.dumps({"error": "bad request", "code": 400})

    legacy_tool()
    [event] = error_log.read()[0]
    assert event["failure_kind"] == "error_response"
    assert event["error_message"] == "bad request"
    assert event["result_payload"]["code"] == 400


# --- HTTP app -----------------------------------------------------------------


@pytest.fixture
def http_client():
    return TestClient(server.create_http_app())


def test_http_app_routes_and_health(http_client) -> None:
    paths = {getattr(route, "path", None) for route in http_client.app.routes}
    assert {"/mcp", "/sse", "/messages", "/health", "/error-logs"} <= paths
    assert http_client.get("/health").text == "OK"


def test_http_app_cors(http_client) -> None:
    response = http_client.options(
        "/sse",
        headers={
            "Origin": "chrome-extension://example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "*"


def test_error_logs_endpoint_validation(http_client) -> None:
    body = http_client.get("/error-logs").json()
    assert body["total"] == 0 and body["items"] == []
    for query in ("limit=0", "limit=x", "offset=-1", "failure_kind=bad"):
        assert http_client.get(f"/error-logs?{query}").status_code == 400


def test_error_logs_endpoint_filters_and_pages(http_client, error_log) -> None:
    for event_id, ts, tool, kind in [
        ("1", "2026-03-28T10:00:00+00:00", "tool_a", "exception"),
        ("2", "2026-03-28T11:00:00+00:00", "tool_b", "error_response"),
        ("3", "2026-03-28T12:00:00+00:00", "tool_a", "exception"),
    ]:
        error_log.append(
            {
                "event_id": event_id,
                "timestamp": ts,
                "tool_name": tool,
                "failure_kind": kind,
            }
        )
    with error_log.path.open("a", encoding="utf-8") as handle:
        handle.write("{bad json\n")

    body = http_client.get("/error-logs").json()
    assert body["total"] == 3
    assert body["items"][0]["event_id"] == "3"
    assert body["parse_errors"] == 1

    page = http_client.get(
        "/error-logs?tool_name=tool_a&failure_kind=exception&limit=1&offset=1"
    ).json()
    assert page["total"] == 2
    assert [item["event_id"] for item in page["items"]] == ["1"]


@pytest.mark.parametrize("path", ["resumes/example.xml", "resumes/./example.xml"])
def test_data_resource_hides_the_job_description(path) -> None:
    get_resume_fs().writebytes("example.xml", EXAMPLE_RESUME_PATH.read_bytes())

    async def go():
        async with Client(server.mcp) as client:
            return await client.read_resource(f"data://{path}")

    content = run(go())[0].text
    assert "Full job description" not in content
    assert 'omitted="true"' in content
