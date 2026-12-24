"""Workflow outcomes: needs_context and invalid report do not publish."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from incident_agent.agent import source_evidence_id
from incident_agent.models import GithubConfig, ModelConfig, Repository, incident_key
from incident_agent.workflow import run_workflow
from tests.test_investigation import EVENT


def _source_id(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return source_evidence_id("src/" + path.name, 1, 80, lines)


def _repo(tmp_path: Path) -> Repository:
    return Repository(url=str(tmp_path / "app"), ref=EVENT.release)


def _prepare_app(tmp_path: Path) -> Path:
    import subprocess

    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "src" / "search.ts").write_text("export const search = () => [];\n")
    subprocess.run(["git", "init", "-q"], cwd=app)
    subprocess.run(["git", "config", "user.email", "a@b"], cwd=app)
    subprocess.run(["git", "config", "user.name", "a"], cwd=app)
    subprocess.run(["git", "add", "-A"], cwd=app)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=app)
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=app, capture_output=True, text=True
    ).stdout.strip()
    import tests.test_investigation as fixture

    fixture.EVENT.release = sha
    return app


def test_needs_context_stops_without_issue(tmp_path: Path, monkeypatch):
    app = _prepare_app(tmp_path)
    github = GithubConfig(repository="kseniya-glav/incident-lab", apiBase="http://127.0.0.1:8090")
    called = {"n": 0}

    def fake_publish(*args, **kwargs):
        called["n"] += 1
        raise AssertionError("publish must not be called")

    report = {
        "incidentKey": incident_key(EVENT),
        "title": "Need more context",
        "facts": [
            {"claim": "error at search", "refs": [f"event:{EVENT.event_id}"]},
            {"claim": "search file read", "refs": [_source_id(app / "src" / "search.ts")]},
        ],
        "hypotheses": [{"claim": "h", "refs": [f"event:{EVENT.event_id}"], "check": "c"}],
        "questions": ["which client sends q?"],
        "action": "ask author",
        "decision": "needs_context",
    }
    replies = [
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
        {"report": report},
    ]

    with patch("incident_agent.workflow.publish_issue", side_effect=fake_publish):
        result = run_workflow(
            repository=Repository(url=str(app), ref=None),
            event=EVENT,
            model=ModelConfig(provider="scripted", replies=replies),
            github=github,
            phase="investigate",
        )
    assert result["stop"] == "NEEDS_CONTEXT"
    assert "publication" not in result
    assert called["n"] == 0


def test_unknown_evidence_does_not_publish(tmp_path: Path):
    app = _prepare_app(tmp_path)
    github = GithubConfig(repository="kseniya-glav/incident-lab", apiBase="http://127.0.0.1:8090")
    replies = [
        {"calls": [{"name": "read_event", "arguments": {}}]},
        {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
        {
            "report": {
                "incidentKey": incident_key(EVENT),
                "title": "t",
                "facts": [{"claim": "c", "refs": ["event:nope"]}],
                "hypotheses": [{"claim": "h", "refs": [f"event:{EVENT.event_id}"], "check": "c"}],
                "questions": [],
                "action": "a",
                "decision": "repair",
            }
        },
    ]
    result = run_workflow(
        repository=Repository(url=str(app), ref=None),
        event=EVENT,
        model=ModelConfig(provider="scripted", replies=replies),
        github=github,
        phase="investigate",
    )
    assert result["stop"] == "UNKNOWN_EVIDENCE"
    assert "publication" not in result
