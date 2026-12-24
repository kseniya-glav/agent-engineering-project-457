"""Repair phase end-to-end with the real Vitest from the stand."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from incident_agent.models import ModelConfig, Repository, SdkEvent, incident_key
from incident_agent.workflow import run_workflow
from tests.test_investigation import EVENT

STAND = Path.home() / "incident-lab-app"

REGRESSION_TEST = """import { describe, expect, it } from "vitest";
import { searchUrl } from "../public/api.js";

describe("search regression", () => {
  it("searchUrl must include q parameter", () => {
    const url = searchUrl("Книга");
    expect(new URL(url, "http://x").searchParams.get("q")).not.toBeNull();
  });
});
"""

FIXED_API_JS = (
    "export function searchUrl(term) {\n  return `/api/search?q=${encodeURIComponent(term)}`;\n}\n"
)

# Same test but single-quoted: oxfmt --check fails on it, so candidate checks fail.
UNFORMATTED_TEST = REGRESSION_TEST.replace('"', "'")


def _stand_available() -> bool:
    return (STAND / "package.json").exists()


def _stand_event() -> SdkEvent:
    return SdkEvent.model_validate(
        {
            **EVENT.model_dump(),
            "release": subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=STAND, capture_output=True, text=True
            ).stdout.strip(),
        }
    )


def _report(event: SdkEvent, title: str = "Search regression") -> dict:
    return {
        "incidentKey": incident_key(event),
        "title": title,
        "facts": [{"claim": "searchUrl lacks q", "refs": [f"event:{event.event_id}"]}],
        "hypotheses": [{"claim": "h", "refs": [f"event:{event.event_id}"], "check": "c"}],
        "questions": [],
        "action": "a",
        "decision": "repair",
    }


def _run(replies: list, tmp_path: Path) -> dict:
    return run_workflow(
        repository=Repository(url=str(STAND), ref=None),
        event=_stand_event(),
        model=ModelConfig(provider="scripted", replies=replies),
        github=None,
        phase="repair",
    )


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_repair_writes_test_fixes_code_and_verifies(tmp_path: Path):
    event = _stand_event()
    replies = [
        # investigation: read event and sources, then report
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "public/api.js"}}]},
        {"report": _report(event)},
        # repair attempt 1: regression test + fix api.js, then report
        {
            "calls": [
                {
                    "name": "write_file",
                    "arguments": {
                        "path": "tests/regression-search.test.ts",
                        "content": REGRESSION_TEST,
                    },
                }
            ]
        },
        {
            "calls": [
                {
                    "name": "write_file",
                    "arguments": {"path": "public/api.js", "content": FIXED_API_JS},
                }
            ]
        },
        {"report": _report(event, "Fixed")},
    ]
    result = _run(replies, tmp_path)
    assert result["stop"] == "VERIFIED_LOCAL", result.get("stop")
    regression = result["regression"]
    assert regression["failedOnBase"] is True
    assert regression["runtimeErrors"] == 0
    assert result["checks"]["passed"] is True
    verification = result["verification"]
    assert verification["passed"] is True
    assert verification["targetPassed"] is True
    assert verification["controlsPassed"] is True
    assert verification["errors"] == 0 and verification["successes"] == 3
    # candidate committed; working tree clean; src untouched, only api.js + new test
    import subprocess as sp

    copy = Path("var/app-clone")
    st = sp.run(["git", "status", "--porcelain"], cwd=copy, capture_output=True, text=True)
    assert st.stdout.strip() == "", st.stdout
    diff = sp.run(
        ["git", "diff", "HEAD~1", "HEAD", "--name-only"],
        cwd=copy,
        capture_output=True,
        text=True,
    )
    assert sorted(diff.stdout.split()) == ["public/api.js", "tests/regression-search.test.ts"]


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_repair_without_new_test_required(tmp_path: Path):
    event = _stand_event()
    replies = [
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "public/api.js"}}]},
        {"report": _report(event, "No test")},
    ]
    result = _run(replies, tmp_path)
    assert result["stop"] == "REGRESSION_TEST_REQUIRED"


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_repair_retry_after_verification_feedback(tmp_path: Path):
    """Attempt 1 ships an unformatted test: lint fails, the agent receives the
    check output as feedback and fixes the file in attempt 2 -> VERIFIED_LOCAL."""
    event = _stand_event()
    replies = [
        # investigation
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "public/api.js"}}]},
        {"report": _report(event)},
        # attempt 1: regression test (unformatted) + fix -> lint fails -> feedback
        {
            "calls": [
                {
                    "name": "write_file",
                    "arguments": {
                        "path": "tests/regression-search.test.ts",
                        "content": UNFORMATTED_TEST,
                    },
                }
            ]
        },
        {
            "calls": [
                {
                    "name": "write_file",
                    "arguments": {"path": "public/api.js", "content": FIXED_API_JS},
                }
            ]
        },
        {"report": _report(event, "attempt 1")},
        # attempt 2: rewrite the test with correct formatting -> all green
        {
            "calls": [
                {
                    "name": "write_file",
                    "arguments": {
                        "path": "tests/regression-search.test.ts",
                        "content": REGRESSION_TEST,
                    },
                }
            ]
        },
        {"report": _report(event, "attempt 2")},
    ]
    result = _run(replies, tmp_path)
    assert result["stop"] == "VERIFIED_LOCAL", result.get("stop")
    assert len(result["repair"]["attempts"]) == 2
    assert result["checks"]["passed"] is True
    # the second attempt re-ran reproduction on the base revision: the new test
    # still fails there, so the fix was not replaced by an always-green check
    assert result["regression"]["failedOnBase"] is True


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_repair_checks_never_fixed_fails_with_journal(tmp_path: Path):
    """All three attempts keep failing formatting -> CHECKS_FAILED with journal,
    no publication attempted (github is None anyway)."""
    event = _stand_event()
    UGLY_API = "export function searchUrl(term) {\n  return `/api/search?q=${encodeURIComponent(term)}`;\n}\n\n\n"
    replies = [
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "public/api.js"}}]},
        {"report": _report(event)},
    ]
    for _ in range(3):
        replies.append(
            {
                "calls": [
                    {
                        "name": "write_file",
                        "arguments": {
                            "path": "tests/regression-search.test.ts",
                            "content": REGRESSION_TEST,
                        },
                    }
                ]
            }
        )
        replies.append(
            {
                "calls": [
                    {
                        "name": "write_file",
                        "arguments": {"path": "public/api.js", "content": UGLY_API},
                    }
                ]
            }
        )
        replies.append({"report": _report(event, "still ugly")})
    result = _run(replies, tmp_path)
    assert result["stop"] == "CHECKS_FAILED", result.get("stop")
    assert len(result["repair"]["attempts"]) == 3
    assert result["checks"]["passed"] is False
    assert "oxfmt" in result["checks"]["output"] or "Format issues" in result["checks"]["output"]


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_repair_green_test_rejected(tmp_path: Path):
    """Replacing the new test with an always-green check is rejected: the test
    must fail on the base revision."""
    event = _stand_event()
    GREEN_TEST = """import { describe, expect, it } from "vitest";

describe("always green", () => {
  it("passes", () => {
    expect(1).toBe(1);
  });
});
"""
    replies = [
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "public/api.js"}}]},
        {"report": _report(event)},
        {
            "calls": [
                {
                    "name": "write_file",
                    "arguments": {"path": "tests/green.test.ts", "content": GREEN_TEST},
                }
            ]
        },
        {"report": _report(event, "green")},
    ]
    result = _run(replies, tmp_path)
    assert result["stop"] == "REGRESSION_NOT_REPRODUCED", result.get("stop")
