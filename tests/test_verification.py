"""verify_app against the real stand: base failures and patched success."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from incident_agent.models import Repository, SdkEvent
from incident_agent.verification import VerificationError, verify_app
from incident_agent.workspace import Workspace

from tests.test_investigation import EVENT

STAND = Path.home() / "incident-lab-app"

FIXED_API_JS = (
    "export function searchUrl(term) {\n  return `/api/search?q=${encodeURIComponent(term)}`;\n}\n"
)


def _stand_available() -> bool:
    return (STAND / "package.json").exists()


def _workspace(tmp_path: Path) -> Workspace:
    event = SdkEvent.model_validate(
        {
            **EVENT.model_dump(),
            "release": subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=STAND, capture_output=True, text=True
            ).stdout.strip(),
        }
    )
    return Workspace.from_repository(
        Repository(url=str(STAND), ref=None), event, tmp_path / "var", install_deps=True
    )


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_base_search_fails_with_controls_passing(tmp_path: Path):
    ws = _workspace(tmp_path)
    result = verify_app(ws, "/api/search")
    assert result["passed"] is False
    assert result["controlsPassed"] is True
    assert result["errors"] == 2 and result["successes"] == 1
    assert result["targetPassed"] is False
    names = [c["name"] for c in result["checks"]]
    assert names == [
        "control:catalog",
        "control:cart",
        "control:coupon",
        "target:search:0",
        "target:search:1",
        "target:search:2",
    ]
    assert result["release"] == ws.base_sha
    assert result["runId"].startswith("verification-")


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_base_cart_and_orders_fail(tmp_path: Path):
    ws = _workspace(tmp_path)
    cart = verify_app(ws, "/api/cart")
    assert cart["errors"] == 3 and cart["successes"] == 0 and cart["controlsPassed"] is True
    orders = verify_app(ws, "/api/orders")
    assert orders["errors"] == 3 and orders["successes"] == 0


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_fixed_search_passes(tmp_path: Path):
    ws = _workspace(tmp_path)
    (ws.root / "public" / "api.js").write_text(FIXED_API_JS, encoding="utf-8")
    result = verify_app(ws, "/api/search")
    assert result["passed"] is True
    assert result["targetPassed"] is True
    assert result["controlsPassed"] is True
    assert result["errors"] == 0 and result["successes"] == 3


@pytest.mark.skipif(not _stand_available(), reason="incident-lab-app stand is not available")
def test_unknown_route_rejected(tmp_path: Path):
    ws = _workspace(tmp_path)
    with pytest.raises(VerificationError) as exc_info:
        verify_app(ws, "/api/unknown")
    assert exc_info.value.code == "UNSUPPORTED_ROUTE"
