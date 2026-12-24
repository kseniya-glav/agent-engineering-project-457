"""Tests for the investigation workflow with a scripted model (mode=mock)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from incident_agent.agent import run_investigation
from incident_agent.models import Config, SdkEvent
from incident_agent.scripted_model import ScriptedModel

EVENT = SdkEvent.model_validate(
    {
        "event_id": "e1",
        "timestamp": 1793000000,
        "release": "abc123",
        "environment": "lab",
        "tags": {"route": "/api/search", "run_id": "first-run", "request_id": "r1"},
        "exception": {
            "values": [
                {
                    "type": "Error",
                    "value": "Missing required search parameter q",
                    "stacktrace": {
                        "frames": [
                            {
                                "filename": "/app/src/server.ts",
                                "function": "handle",
                                "lineno": 40,
                                "in_app": True,
                            },
                            {
                                "filename": "/app/src/search.ts",
                                "function": "searchProducts",
                                "lineno": 7,
                                "in_app": True,
                            },
                        ]
                    },
                }
            ]
        },
    }
)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "src" / "search.ts").write_text("export const search = () => [];\n", encoding="utf-8")
    return app


async def test_mock_run_reads_event_then_stops_on_empty_reply(workspace: Path):
    model = ScriptedModel(
        [
            {"calls": [{"name": "read_event", "arguments": {}}]},
            {"report": None},
        ]
    )
    result = await run_investigation(EVENT, str(workspace), Config(), model)
    assert result["calls"] == 1
    assert result["stop"] == "EMPTY_MODEL_REPLY"
    assert result["evidence"][0]["id"] == "event:e1"


async def test_tool_budget_stops_looped_model(workspace: Path):
    model = ScriptedModel([{"calls": [{"name": "read_event", "arguments": {}}]}])
    config = Config(maxToolCalls=3, maxTurns=10)
    result = await run_investigation(EVENT, str(workspace), config, model)
    assert result["stop"] == "TOOL_BUDGET"
    budget_replies = [t for t in result["trace"] if "TOOL_BUDGET" in json.dumps(t["result"])]
    assert budget_replies
    assert json.dumps(result["trace"][-1]["result"]).find("TOOL_BUDGET") >= 0


async def test_valid_mock_report(workspace: Path):
    (workspace / "src" / "search.ts").write_text(
        "export const search = () => [];\n", encoding="utf-8"
    )
    model = ScriptedModel(
        [
            {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
        ]
    )
    result = await run_investigation(EVENT, str(workspace), Config(maxTurns=2), model)
    source_ev = [e for e in result["evidence"] if e["kind"] == "source"]
    assert source_ev and source_ev[0]["id"].startswith("source:src/search.ts:1-")


async def test_list_files_returns_sorted_readonly_paths(workspace: Path):
    (workspace / "src").mkdir(exist_ok=True)
    (workspace / "public").mkdir(exist_ok=True)
    (workspace / "src" / "search.ts").write_text("export const search = () => [];\n")
    (workspace / "src" / "server.ts").write_text("const server = 1;\n")
    (workspace / "public" / "api.js").write_text("export const u = 1;\n")
    (workspace / "Makefile").write_text("test:\n")
    (workspace / ".env").write_text("SECRET=1\n")
    model = ScriptedModel(
        [
            {"calls": [{"name": "list_files", "arguments": {}}]},
        ]
    )
    result = await run_investigation(EVENT, str(workspace), Config(maxTurns=2), model)
    listing = result["trace"][0]["result"]["data"]
    assert listing == sorted(listing)
    assert "Makefile" in listing
    assert "src/search.ts" in listing
    assert "public/api.js" in listing
    assert ".env" not in listing
    assert all(not e["id"].startswith("source:") for e in result["evidence"][1:])
