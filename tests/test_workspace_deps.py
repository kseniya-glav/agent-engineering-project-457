"""Workspace dependency setup against the real application repository."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from incident_agent.models import Repository, SdkEvent
from incident_agent.workspace import Workspace, _app_env

from tests.test_investigation import EVENT


def _stand_repo() -> str | None:
    stand = Path.home() / "incident-lab-app"
    if (stand / "package.json").exists():
        return str(stand)
    return None


def test_app_env_has_no_secrets():
    os.environ["OPENAI_API_KEY"] = "sk-test"
    os.environ["GH_PAT"] = "github_pat_test"
    env = _app_env()
    assert "OPENAI_API_KEY" not in env
    assert "GH_PAT" not in env
    assert "PATH" in env


def test_workspace_creates_copy_without_pnpm(tmp_path):
    """Copy creation must not require pnpm (CI has none)."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "package.json").write_text('{"name":"x"}')
    subprocess.run(["git", "init", "-q"], cwd=src)
    subprocess.run(["git", "config", "user.email", "a@b"], cwd=src)
    subprocess.run(["git", "config", "user.name", "a"], cwd=src)
    subprocess.run(["git", "add", "-A"], cwd=src)
    subprocess.run(["git", "commit", "-qm", "i"], cwd=src)
    event = SdkEvent.model_validate(
        {
            **EVENT.model_dump(),
            "release": subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=src, capture_output=True, text=True
            ).stdout.strip(),
        }
    )
    ws = Workspace.from_repository(Repository(url=str(src), ref=None), event, tmp_path / "var")
    assert (ws.root / "package.json").exists()
    assert not (ws.root / "node_modules" / ".pnpm").exists()


@pytest.mark.skipif(not _stand_repo(), reason="incident-lab-app stand is not available")
def test_workspace_installs_deps_from_stand(tmp_path):
    stand = _stand_repo()
    event = SdkEvent.model_validate(
        {
            **EVENT.model_dump(),
            "release": subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=stand, capture_output=True, text=True
            ).stdout.strip(),
        }
    )
    ws = Workspace.from_repository(
        Repository(url=stand, ref=None), event, tmp_path / "var", install_deps=True
    )
    assert (ws.root / "node_modules").exists()
    assert (ws.root / "package.json").exists()
    # app command runs with clean env
    code, output = ws.run_app_command(["node", "-e", "console.log('ok')"], timeout_s=30)
    assert code == 0
    assert "ok" in output
    shutil.rmtree(ws.root, ignore_errors=True)
