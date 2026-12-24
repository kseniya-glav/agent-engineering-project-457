"""State store: roundtrip, atomicity, no secrets."""

from __future__ import annotations

from pathlib import Path

import pytest

from incident_agent.state import (
    StateInputMismatch,
    check_identity,
    load_state,
    save_state,
)


def test_save_load_roundtrip(tmp_path: Path):
    path = tmp_path / "var" / "state.json"
    state = {
        "repository": "kseniya-glav/incident-lab",
        "ref": "abc",
        "incidentKey": "k1",
        "release": "abc",
        "phase": "investigate",
        "publication": {"issueUrl": "http://x/1", "issueNumber": 1},
        "gh_pat": "should-not-be-saved",
        "env": {"SECRET": "nope"},
    }
    save_state(path, state)
    loaded = load_state(path)
    assert loaded["incidentKey"] == "k1"
    assert loaded["publication"]["issueNumber"] == 1
    assert loaded["phase"] == "investigate"
    raw = path.read_text(encoding="utf-8")
    assert "should-not-be-saved" not in raw
    assert "SECRET" not in raw


def test_save_is_atomic_no_tmp_left(tmp_path: Path):
    path = tmp_path / "state.json"
    save_state(path, {"incidentKey": "k"})
    assert not (tmp_path / "state.json.tmp").exists()


def test_identity_mismatch_release(tmp_path: Path):
    state = {"repository": "o/r", "incidentKey": "k1", "release": "r1"}
    check_identity(state, "o/r", "k1", "r1")
    with pytest.raises(StateInputMismatch):
        check_identity(state, "o/r", "k1", "r2")


def test_identity_mismatch_repository_and_key(tmp_path: Path):
    state = {"repository": "o/r", "incidentKey": "k1", "release": "r1"}
    with pytest.raises(StateInputMismatch):
        check_identity(state, "other/r", "k1", "r1")
    with pytest.raises(StateInputMismatch):
        check_identity(state, "o/r", "k2", "r1")


def test_check_identity_noop_without_state():
    check_identity(None, "o/r", "k1", "r1")
