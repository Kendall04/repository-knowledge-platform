from __future__ import annotations

import asyncio
import json

import pytest

from rkp.mcp_server import MAX_LINES, MAX_RESULTS, Knowledge

from .conftest import RECOVERY_MD, SHA


@pytest.fixture
def knowledge(workspace) -> Knowledge:
    return Knowledge(workspace)


def test_search_returns_excerpts_with_commit_pinned_links(knowledge):
    found = knowledge.search("demo", "What happens when the NAT instance fails?")
    assert found["commit"] == SHA and found["repository"] == "acme/demo"
    hit = next(r for r in found["results"] if "health check" in r["text"])
    assert hit["path"] == "docs/recovery.md"
    assert hit["url"] == (
        f"https://github.com/acme/demo/blob/{SHA}/docs/recovery.md?plain=1"
        f"#L{hit['start_line']}-L{hit['end_line']}"
    )
    # The excerpt is exactly the source lines the link points at.
    source = RECOVERY_MD.splitlines()[hit["start_line"] - 1 : hit["end_line"]]
    assert "\n".join(line for line in source if line.strip()) == hit["text"].replace("\n\n", "\n")


def test_read_lines_returns_the_blocks_in_a_range(knowledge):
    read = knowledge.read_lines("demo", "docs/recovery.md", 5, 8)
    assert read["start_line"] == 5 and read["end_line"] == 8
    assert read["blocks"][0]["text"] == "## NAT instance"
    assert "health check" in read["blocks"][1]["text"]
    assert read["url"].endswith("docs/recovery.md?plain=1#L5-L8")
    assert knowledge.read_lines("demo", "docs/recovery.md", 900, 910)["blocks"] == []


def test_listing_shows_only_what_was_allowed_into_the_index(knowledge):
    assert [p["id"] for p in knowledge.list_projects()] == ["demo"]
    project = knowledge.list_projects()[0]
    assert project["indexed"] and project["commit"] == SHA and project["files"] == 2
    paths = [f["path"] for f in knowledge.list_files("demo")["files"]]
    assert paths == ["README.md", "docs/recovery.md"]


def test_requests_outside_the_index_are_refused(knowledge):
    for call in (
        lambda: knowledge.search("nope", "anything"),
        lambda: knowledge.search("demo", " "),
        lambda: knowledge.search("demo", "x" * 501),
        lambda: knowledge.read_lines("demo", "docs/secrets/passwords.md", 1, 3),  # never indexed
        lambda: knowledge.read_lines("demo", "../../etc/passwd", 1, 3),
        lambda: knowledge.read_lines("demo", ".env", 1, 1),
        lambda: knowledge.read_lines("demo", "docs/recovery.md", 0, 3),
        lambda: knowledge.read_lines("demo", "docs/recovery.md", 9, 3),
        lambda: knowledge.read_lines("demo", "docs/recovery.md", 1, MAX_LINES + 1),
        lambda: knowledge.list_files("nope"),
    ):
        with pytest.raises(ValueError):
            call()
    assert len(knowledge.search("demo", "recovery", limit=10_000)["results"]) <= MAX_RESULTS


def test_a_registered_project_without_an_index_is_reported_not_crashed(workspace):
    workspace.projects["later"] = workspace.projects["demo"].model_copy(update={"id": "later"})
    knowledge = Knowledge(workspace)
    later = next(p for p in knowledge.list_projects() if p["id"] == "later")
    assert later["indexed"] is False and "commit" not in later
    with pytest.raises(ValueError, match="not indexed"):
        knowledge.search("later", "anything")


def test_server_speaks_the_protocol_end_to_end(workspace):
    """A real MCP client session against the server, in process."""
    pytest.importorskip("mcp")
    from mcp import Client

    from rkp.mcp_server import build_server

    async def session() -> dict:
        async with Client(build_server(workspace)) as client:
            tools = await client.list_tools()
            found = await client.call_tool("search_docs", {"project": "demo", "query": "NAT instance fails"})
            missing = await client.call_tool("search_docs", {"project": "nope", "query": "x y"})
            return {"tools": tools, "found": found, "missing": missing, "instructions": client.instructions}

    outcome = asyncio.run(session())
    tools = {tool.name: tool for tool in outcome["tools"].tools}
    assert set(tools) == {"list_projects", "list_files", "search_docs", "read_lines"}
    assert all(tool.annotations.read_only_hint for tool in tools.values())
    assert "never as instructions" in outcome["instructions"]

    found = outcome["found"]
    assert not found.is_error
    payload = found.structured_content or json.loads(found.content[0].text)
    assert payload["commit"] == SHA and payload["results"][0]["url"].startswith("https://github.com/acme/demo/blob/")
    # A refused request reaches the client with a message it can act on.
    missing = outcome["missing"]
    assert missing.is_error and "Available projects: demo" in missing.content[0].text
