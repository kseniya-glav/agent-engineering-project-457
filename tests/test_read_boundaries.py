"""Trust boundaries: symlinks, secrets, path escapes."""

from __future__ import annotations

from pathlib import Path

from incident_agent.agent import run_investigation
from incident_agent.models import Config
from incident_agent.scripted_model import ScriptedModel
from tests.test_investigation import EVENT


async def test_symlink_escape_denied(tmp_path: Path):
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "src" / "search.ts").write_text("export const search = () => [];\n")
    (app / "secret.txt").write_text("top secret\n")
    (app / "src" / "link.ts").symlink_to(app / "secret.txt")
    model = ScriptedModel(
        [
            {"calls": [{"name": "read_file", "arguments": {"path": "src/link.ts"}}]},
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model)
    assert result["trace"][0]["result"]["error"] == "PATH_DENIED"
    assert not [e for e in result["evidence"] if e["kind"] == "source"]


async def test_env_file_denied(tmp_path: Path):
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "src" / ".env.local").write_text("SECRET=1\n")
    model = ScriptedModel(
        [
            {"calls": [{"name": "read_file", "arguments": {"path": "src/.env.local"}}]},
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model)
    assert result["trace"][0]["result"]["error"] == "PATH_DENIED"


async def test_dotenv_outside_readable_roots_denied(tmp_path: Path):
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / ".env").write_text("SECRET=1\n")
    model = ScriptedModel(
        [
            {"calls": [{"name": "read_file", "arguments": {"path": ".env"}}]},
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model)
    assert result["trace"][0]["result"]["error"] == "PATH_DENIED"


async def test_parent_escape_denied(tmp_path: Path):
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    model = ScriptedModel(
        [
            {"calls": [{"name": "read_file", "arguments": {"path": "../outside.txt"}}]},
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model)
    assert result["trace"][0]["result"]["error"] == "PATH_DENIED"
