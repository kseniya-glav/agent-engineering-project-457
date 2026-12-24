"""Regression check on the base revision with the real Vitest from the stand."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from incident_agent.models import Repository, SdkEvent
from incident_agent.regression import check_regression
from incident_agent.workspace import Workspace

from tests.test_investigation import EVENT

STAND = Path.home() / "incident-lab-app"


def _stand_available() -> bool:
    return (STAND / "package.json").exists()


def _workspace(tmp_path: Path, test_content: str) -> Workspace:
    event = SdkEvent.model_validate(
        {
            **EVENT.model_dump(),
            "release": subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=STAND, capture_output=True, text=True
            ).stdout.strip(),
        }
    )
    ws = Workspace.from_repository(Repository(url=str(STAND), ref=None), event, tmp_path / "var")
    (ws.root / "tests" / "regression-search.test.ts").write_text(test_content, encoding="utf-8")
    return ws


GOOD_FAILING_TEST = """
import { describe, expect, it } from 'vitest';
import { searchUrl } from '../public/api.js';

describe('search regression', () => {
  it('searchUrl must include q parameter', () => {
    const url = searchUrl('Книга');
    expect(new URL(url, 'http://x').searchParams.get('q')).not.toBeNull();
  });
});
"""

GREEN_TEST = """
import { describe, expect, it } from 'vitest';

describe('always green', () => {
  it('passes', () => { expect(1).toBe(1); });
});
"""

BROKEN_IMPORT_TEST = """
import { missing } from '../src/missing-module.js';
describe('broken', () => { it('x', () => { missing(); }); });
"""


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_failing_test_on_base(tmp_path: Path):
    ws = _workspace(tmp_path, GOOD_FAILING_TEST)
    result = check_regression(ws, ["tests/regression-search.test.ts"])
    assert result["failedOnBase"] is True
    assert result["failedTests"] >= 1
    assert result["runtimeErrors"] == 0


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_green_test_not_reproducing(tmp_path: Path):
    ws = _workspace(tmp_path, GREEN_TEST)
    result = check_regression(ws, ["tests/regression-search.test.ts"])
    assert result["failedOnBase"] is False


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_import_error_not_a_defect(tmp_path: Path):
    ws = _workspace(tmp_path, BROKEN_IMPORT_TEST)
    result = check_regression(ws, ["tests/regression-search.test.ts"])
    assert result["failedOnBase"] is False
    assert result["runtimeErrors"] >= 1
