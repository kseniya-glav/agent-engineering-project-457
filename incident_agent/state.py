"""Local run state: incident identity and publication links (docs/contracts.md)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

STATE_KEYS = (
    "repository",
    "ref",
    "incidentKey",
    "release",
    "phase",
    "updatedAt",
    "publication",
)


class StateInputMismatch(Exception):
    pass


class StatePrRequired(Exception):
    pass


def load_state(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if data else None


def save_state(path: Path, state: dict[str, Any]) -> None:
    payload = {key: state.get(key) for key in STATE_KEYS if key in state}
    payload["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def check_identity(
    state: dict[str, Any] | None,
    repository: str | None,
    incident_key: str,
    release: str | None,
) -> None:
    if state is None:
        return
    if repository and state.get("repository") and state["repository"] != repository:
        raise StateInputMismatch("STATE_INPUT_MISMATCH")
    if state.get("incidentKey") != incident_key:
        raise StateInputMismatch("STATE_INPUT_MISMATCH")
    if release and state.get("release") and state["release"] != release:
        raise StateInputMismatch("STATE_INPUT_MISMATCH")
