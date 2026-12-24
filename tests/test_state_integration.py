"""State integration: repeated runs reuse one issue; dryRun writes nothing."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx

from incident_agent.models import GithubConfig, ModelConfig, Repository, incident_key
from incident_agent.workflow import run_workflow
from tests.test_investigation import EVENT

FAKE = "http://127.0.0.1:8090"


def _fake_up() -> bool:
    try:
        return httpx.get(f"{FAKE}/__control/state", timeout=3).is_success
    except Exception:  # noqa: BLE001
        return False


def _prepare_app(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "src" / "search.ts").write_text("export const search = () => [];\n")
    subprocess.run(["git", "init", "-q"], cwd=app)
    subprocess.run(["git", "config", "user.email", "a@b"], cwd=app)
    subprocess.run(["git", "config", "user.name", "a"], cwd=app)
    subprocess.run(["git", "add", "-A"], cwd=app)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=app)
    return app


def _replies():
    return [
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
        {
            "report": {
                "incidentKey": "PLACEHOLDER",
                "title": "Search 500: missing q",
                "facts": [
                    {
                        "claim": "search empty",
                        "refs": [f"event:{EVENT.event_id}", "source:src/search.ts:1-1:x"],
                    }
                ],
                "hypotheses": [
                    {"claim": "h", "refs": ["source:src/search.ts:1-1:x"], "check": "c"}
                ],
                "questions": [],
                "action": "a",
                "decision": "repair",
            }
        },
    ]


def test_dry_run_writes_nothing(tmp_path: Path):
    if not _fake_up():
        import pytest

        pytest.skip("fake GitHub double is not running")
    app = _prepare_app(tmp_path)
    EVENT.release = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=app, capture_output=True, text=True
    ).stdout.strip()
    from incident_agent.agent import source_evidence_id

    lines = (app / "src" / "search.ts").read_text().splitlines()
    sid = source_evidence_id("src/search.ts", 1, 80, lines)
    replies = _replies()
    replies[2]["report"]["incidentKey"] = incident_key(EVENT)
    replies[2]["report"]["facts"][0]["refs"] = [f"event:{EVENT.event_id}", sid]
    replies[2]["report"]["hypotheses"][0]["refs"] = [sid]
    state_path = tmp_path / "state.json"
    before = len(httpx.get(f"{FAKE}/__control/state", timeout=5).json().get("issues", []))
    result = run_workflow(
        repository=Repository(url=str(app), ref=None),
        event=EVENT,
        model=ModelConfig(provider="scripted", replies=replies),
        github=GithubConfig(repository="kseniya-glav/incident-lab", apiBase=FAKE),
        phase="investigate",
        statePath=str(state_path),
        dryRun=True,
    )
    assert result["stop"] == "DRY_RUN"
    assert result["investigation"]["report"]["title"] == "Search 500: missing q"
    assert not state_path.exists()
    assert len(httpx.get(f"{FAKE}/__control/state", timeout=5).json().get("issues", [])) == before


def test_repeat_run_reuses_one_issue(tmp_path: Path):
    if not _fake_up():
        import pytest

        pytest.skip("fake GitHub double is not running")
    app = _prepare_app(tmp_path)
    EVENT.release = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=app, capture_output=True, text=True
    ).stdout.strip()
    from incident_agent.agent import source_evidence_id

    lines = (app / "src" / "search.ts").read_text().splitlines()
    sid = source_evidence_id("src/search.ts", 1, 80, lines)
    replies = _replies()
    replies[2]["report"]["incidentKey"] = incident_key(EVENT)
    replies[2]["report"]["facts"][0]["refs"] = [f"event:{EVENT.event_id}", sid]
    replies[2]["report"]["hypotheses"][0]["refs"] = [sid]
    github = GithubConfig(repository="kseniya-glav/incident-lab", apiBase=FAKE)
    repo = Repository(url=str(app), ref=None)
    model = ModelConfig(provider="scripted", replies=replies)
    state_path = tmp_path / "state.json"

    first = run_workflow(
        repo, EVENT, model, github=github, phase="investigate", statePath=str(state_path)
    )
    assert first["stop"] == "ISSUE_OPENED", first
    number = first["publication"]["issueNumber"]

    # simulate program restart: state file read again by a fresh call
    second = run_workflow(
        repo, EVENT, model, github=github, phase="investigate", statePath=str(state_path)
    )
    assert second["stop"] == "ISSUE_OPENED"
    assert second["publication"]["issueNumber"] == number

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["incidentKey"] == incident_key(EVENT)
    assert state["publication"]["issueNumber"] == number
    assert state["phase"] == "investigate"


def test_state_mismatch_on_other_release(tmp_path: Path):
    app = _prepare_app(tmp_path)
    EVENT.release = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=app, capture_output=True, text=True
    ).stdout.strip()
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "repository": "kseniya-glav/incident-lab",
                "incidentKey": incident_key(EVENT),
                "release": "old-release",
            }
        ),
        encoding="utf-8",
    )
    result = run_workflow(
        repository=Repository(url=str(app), ref=None),
        event=EVENT,
        model=ModelConfig(provider="scripted", replies=[]),
        github=GithubConfig(repository="kseniya-glav/incident-lab", apiBase=FAKE),
        phase="investigate",
        statePath=str(state_path),
    )
    assert result["error"] == "STATE_INPUT_MISMATCH"
