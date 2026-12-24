"""write_file permissions."""

from __future__ import annotations

import shutil
import subprocess

from pathlib import Path

from incident_agent.agent import run_investigation
from incident_agent.models import Config
from incident_agent.scripted_model import ScriptedModel

from tests.test_investigation import EVENT


def _app(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "tests").mkdir(parents=True)
    (app / "src" / "search.ts").write_text("export const search = () => [];\n")
    (app / "src" / "telemetry.ts").write_text("export const t = 1;\n")
    (app / "tests" / "existing.test.ts").write_text("import { test } from 'vitest';\n")
    return app


async def test_write_new_test_allowed(tmp_path: Path):
    app = _app(tmp_path)
    model = ScriptedModel(
        [
            {
                "calls": [
                    {
                        "name": "write_file",
                        "arguments": {
                            "path": "tests/regression-search.test.ts",
                            "content": "test('t', () => {});\n",
                        },
                    }
                ]
            },
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model, writable=True)
    assert result["trace"][0]["result"]["ok"] is True
    assert (app / "tests" / "regression-search.test.ts").exists()


async def test_write_telemetry_denied(tmp_path: Path):
    app = _app(tmp_path)
    original = (app / "src" / "telemetry.ts").read_text()
    model = ScriptedModel(
        [
            {
                "calls": [
                    {
                        "name": "write_file",
                        "arguments": {"path": "src/telemetry.ts", "content": "hacked"},
                    }
                ]
            },
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model, writable=True)
    assert result["trace"][0]["result"]["error"] == "PATH_DENIED"
    assert (app / "src" / "telemetry.ts").read_text() == original


async def test_overwrite_existing_test_denied(tmp_path: Path):
    app = _app(tmp_path)
    original = (app / "tests" / "existing.test.ts").read_text()
    model = ScriptedModel(
        [
            {
                "calls": [
                    {
                        "name": "write_file",
                        "arguments": {"path": "tests/existing.test.ts", "content": "x"},
                    }
                ]
            },
        ]
    )
    result = await run_investigation(
        EVENT,
        str(app),
        Config(maxTurns=2),
        model,
        writable=True,
        protected_tests={"tests/existing.test.ts"},
    )
    assert result["trace"][0]["result"]["error"] == "PATH_DENIED"
    assert (app / "tests" / "existing.test.ts").read_text() == original


async def test_write_ci_denied(tmp_path: Path):
    app = _app(tmp_path)
    model = ScriptedModel(
        [
            {
                "calls": [
                    {
                        "name": "write_file",
                        "arguments": {"path": ".github/workflows/ci.yml", "content": "skip"},
                    }
                ]
            },
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model, writable=True)
    assert result["trace"][0]["result"]["error"] == "PATH_DENIED"


async def test_write_denied_in_investigate_phase(tmp_path: Path):
    app = _app(tmp_path)
    model = ScriptedModel(
        [
            {
                "calls": [
                    {
                        "name": "write_file",
                        "arguments": {"path": "tests/new.test.ts", "content": "x"},
                    }
                ]
            },
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model, writable=False)
    assert result["trace"][0]["result"]["error"] == "TOOL_DENIED"


async def test_run_checks_denied_in_investigate_phase(tmp_path: Path):
    app = _app(tmp_path)
    model = ScriptedModel(
        [
            {"calls": [{"name": "run_checks", "arguments": {}}]},
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model, writable=False)
    assert result["trace"][0]["result"]["error"] == "TOOL_DENIED"


async def test_run_checks_failing_test(tmp_path: Path):
    app = tmp_path / "app2"
    (app / "tests").mkdir(parents=True)
    (app / "Makefile").write_text("test:\n\t@exit 1\nlint:\n\t@true\n")
    subprocess.run(["git", "init", "-q"], cwd=app)
    subprocess.run(["git", "config", "user.email", "a@b"], cwd=app)
    subprocess.run(["git", "config", "user.name", "a"], cwd=app)
    subprocess.run(["git", "add", "-A"], cwd=app)
    subprocess.run(["git", "commit", "-qm", "i"], cwd=app)
    model = ScriptedModel(
        [
            {"calls": [{"name": "run_checks", "arguments": {}}]},
        ]
    )
    result = await run_investigation(EVENT, str(app), Config(maxTurns=2), model, writable=True)
    tool_result = result["trace"][0]["result"]
    if shutil.which("pnpm") is None:
        # CI: dependency install cannot even start; error must be contained in the tool result
        assert tool_result == {"ok": False, "error": "APPLICATION_SETUP_FAILED"}
        return
    data = tool_result["data"]
    assert data["passed"] is False
    assert data["output"]
