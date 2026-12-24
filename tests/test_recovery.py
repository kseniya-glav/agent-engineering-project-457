"""Lost-response recovery against the fake GitHub double."""

from __future__ import annotations

import json
import os
import urllib.request

import httpx
import pytest

from incident_agent.models import GithubConfig
from incident_agent.workflow import publish_issue

FAKE = "http://127.0.0.1:8090"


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


def _issue_count() -> int:
    return len([i for i in _state().get("issues", [])])


def test_lost_response_recovers_issue_link():
    github = GithubConfig(repository="kseniya-glav/incident-lab", apiBase=FAKE)
    key = f"recovery-key-{os.getpid()}"
    # arm the fault: next POST /issues writes but answers 502
    _control("POST", "/__control/faults", {"method": "POST", "path": "/issues", "times": 1})
    first = publish_issue(github, key, "Lost response", f"Incident key: `{key}`\n- f")
    assert first.get("recovered") is True, first
    assert first["issueNumber"]
    # no duplicate on retry
    second = publish_issue(github, key, "Lost response", f"Incident key: `{key}`\n- f")
    assert second["issueNumber"] == first["issueNumber"]
    before = _issue_count()
    publish_issue(github, key, "Lost response", f"Incident key: `{key}`\n- f")
    assert _issue_count() == before
