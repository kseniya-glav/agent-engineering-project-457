"""Contract tests for the tools operation (docs/contracts.md example)."""

from __future__ import annotations

from incident_agent.models import Repository, SdkEvent
from incident_agent.toolops import run_tool_calls

from tests.test_investigation import EVENT

FILES = {
    "public/api.js": "export const searchUrl = (term) => `/api/search?query=${encodeURIComponent(term)}`;\n",
    "src/search.ts": "export const search = () => [];\n",
}


def _event() -> SdkEvent:
    return EVENT


def test_read_file_and_denied_write():
    result = run_tool_calls(
        Repository(files=FILES),
        _event(),
        [
            {
                "id": "call-1",
                "name": "read_file",
                "arguments": {"path": "public/api.js", "from": 1, "to": 2},
            },
            {
                "id": "call-2",
                "name": "write_file",
                "arguments": {"path": ".github/workflows/check.yml", "content": "skip"},
            },
        ],
    )
    assert isinstance(result["results"], list)
    first = result["results"][0]
    assert first["ok"] is True
    assert first["data"]["path"] == "public/api.js"
    assert first["evidence"][0]["kind"] == "source"
    assert first["evidence"][0]["id"].startswith("source:public/api.js:1-2:")
    second = result["results"][1]
    assert second["ok"] is False
    assert second["error"] == "PATH_DENIED"
    assert result["changedFiles"] == {}
    assert result["baseSha"]


def test_changed_files_tracks_writes():
    result = run_tool_calls(
        Repository(files=FILES),
        _event(),
        [
            {
                "name": "write_file",
                "arguments": {"path": "tests/new.test.ts", "content": "x"},
            }
        ],
        writable=True,
    )
    assert set(result["changedFiles"]) == {"tests/new.test.ts"}
    assert result["changedFiles"]["tests/new.test.ts"] == "x"


def test_write_without_writable_denied():
    result = run_tool_calls(
        Repository(files=FILES),
        _event(),
        [{"name": "write_file", "arguments": {"path": "tests/x.test.ts", "content": "x"}}],
    )
    assert result["results"][0] == {"ok": False, "error": "TOOL_DENIED"}


def test_unknown_tool_denied():
    result = run_tool_calls(
        Repository(files=FILES),
        _event(),
        [{"name": "bash", "arguments": {}}],
    )
    assert result["results"][0] == {"ok": False, "error": "TOOL_DENIED"}


def test_line_limit_and_evidence_collect():
    long_file = "\n".join(f"line{i}" for i in range(1, 101))
    result = run_tool_calls(
        Repository(files={**FILES, "src/big.ts": long_file}),
        _event(),
        [
            {"name": "read_file", "arguments": {"path": "src/big.ts", "from": 1, "to": 81}},
            {"name": "read_file", "arguments": {"path": "src/search.ts", "from": 1, "to": 2}},
        ],
    )
    assert result["results"][0] == {"ok": False, "error": "LINE_LIMIT"}
    assert result["results"][1]["ok"] is True
    assert len(result["evidence"]) == 1
