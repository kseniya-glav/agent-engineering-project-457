"""Publish flow against the fake GitHub double: PR, repeat, faults, CI."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request

import httpx
import pytest

from incident_agent.models import GithubConfig, ModelConfig, Repository, SdkEvent, incident_key
from incident_agent.publish import fetch_ci_status
from incident_agent.workflow import run_workflow
from tests.test_investigation import EVENT

FAKE = "http://127.0.0.1:8090"
STAND = "/Users/k.glavatskikh/incident-lab-app"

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


def _fake_up() -> bool:
    try:
        return httpx.get(f"{FAKE}/__control/state", timeout=3).is_success
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _fake_up(), reason="fake GitHub double is not running")


def _control(method: str, path: str, payload: dict | None = None):
    req = urllib.request.Request(
        f"{FAKE}{path}",
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read() or b"{}")
    except Exception as exc:  # noqa: BLE001
        return {"control_error": str(exc)}


def _state() -> dict:
    with urllib.request.urlopen(f"{FAKE}/__control/state", timeout=10) as resp:
        return json.loads(resp.read())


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
        "action": "searchUrl builds query= but the server expects q",
        "decision": "repair",
    }


def _run(replies: list, tmp_key_suffix: str = "", state_path: str | None = None):
    event = _stand_event()
    return run_workflow(
        repository=Repository(url=STAND, ref=None),
        event=event,
        model=ModelConfig(provider="scripted", replies=replies),
        github=GithubConfig(repository="kseniya-glav/incident-lab", apiBase=FAKE),
        phase="repair",
        statePath=state_path,
    )


def _repair_replies(event: SdkEvent) -> list:
    return [
        # investigation
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "public/api.js"}}]},
        {"report": _report(event)},
        # repair: regression test + fix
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


def test_publish_opens_pr_with_issue_link():
    event = _stand_event()
    result = _run(_repair_replies(event))
    assert result["stop"] == "PR_OPENED", result.get("stop")
    publication = result["publication"]
    assert publication["prNumber"]
    assert publication["commitSha"] and publication["treeSha"]
    assert publication["ciStatus"] == "success"
    # PR body references the issue and carries the verified tree
    prs = _state()["prs"]
    pr = next(p for p in prs if p["number"] == publication["prNumber"])
    body = pr["body"]
    assert f"Closes #{publication['issueNumber']}" in body
    assert publication["treeSha"] in body
    assert result["baseSha"] in body
    assert (
        "## Риски" in body and "## Границы проверки" in body and "## Как отменить изменение" in body
    )
    # branch contains the verified tree
    ref = httpx.get(
        f"{FAKE}/repos/kseniya-glav/incident-lab/git/ref/heads/fix/{result['incidentKey'][:12]}",
        timeout=10,
    ).json()
    assert ref["object"]["sha"] == publication["commitSha"]


def test_repeat_reuses_issue_and_pr():
    event = _stand_event()
    first = _run(_repair_replies(event))
    state_before = _state()
    second = _run(_repair_replies(event))
    state_after = _state()
    assert second["stop"] == "PR_OPENED"
    assert second["publication"]["prNumber"] == first["publication"]["prNumber"]
    assert second["publication"]["issueNumber"] == first["publication"]["issueNumber"]
    assert len(state_after["issues"]) == len(state_before["issues"])
    assert len(state_after["prs"]) == len(state_before["prs"])


def test_lost_pr_response_recovers():
    event = _stand_event()
    # The first PR for this branch exists (opened by the previous test);
    # arm a fault on PR creation: the write happens but responds 502, and the
    # workflow must recover the existing PR instead of failing.
    _control("POST", "/__control/faults", {"method": "POST", "path": "/pulls", "times": 1})
    result = _run(_repair_replies(event))
    assert result["stop"] == "PR_OPENED", result.get("stop")


def test_ci_statuses_from_check_runs():
    event = _stand_event()
    result = _run(_repair_replies(event))
    commit = result["publication"]["commitSha"]
    assert fetch_ci_status(_fake_github(), commit)["ciStatus"] == "success"
    _control(
        "PUT",
        "/__control/check-runs",
        {"check_runs": [{"name": "check", "conclusion": "failure"}]},
    )
    assert fetch_ci_status(_fake_github(), commit)["ciStatus"] == "failure"
    # restore default success runs
    _control(
        "PUT",
        "/__control/check-runs",
        {
            "check_runs": [
                {"name": "check", "conclusion": "success"},
                {"name": "lint", "conclusion": "success"},
            ]
        },
    )
    assert fetch_ci_status(_fake_github(), commit)["ciStatus"] == "success"


def _fake_github():
    return GithubConfig(repository="kseniya-glav/incident-lab", apiBase=FAKE)


def test_phase_ci_reads_state_without_model(tmp_path):
    event = _stand_event()
    state_path = str(tmp_path / "state.json")
    result = _run(_repair_replies(event), state_path=state_path)
    assert result["stop"] == "PR_OPENED"
    assert os.path.exists(state_path)
    ci_run = run_workflow(
        repository=Repository(url=STAND, ref=None),
        event=event,
        model=ModelConfig(provider="scripted", replies=[]),
        github=_fake_github(),
        phase="ci",
        statePath=state_path,
    )
    assert ci_run["stop"] == "PR_OPENED", ci_run
    assert ci_run["publication"]["ciStatus"] == "success"

    # phase=ci without a saved publication -> STATE_PR_REQUIRED
    missing = run_workflow(
        repository=Repository(url=STAND, ref=None),
        event=event,
        model=ModelConfig(provider="scripted", replies=[]),
        github=_fake_github(),
        phase="ci",
        statePath=str(tmp_path / "empty.json"),
    )
    assert missing["error"] == "STATE_PR_REQUIRED"
