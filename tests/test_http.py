import pytest
from fastapi.testclient import TestClient

from incident_agent.http import app

from tests.test_investigation import EVENT


@pytest.fixture
def client():
    return TestClient(app)


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ingest_filters_nested(client):
    event = {
        "event_id": "e1",
        "timestamp": 1793000000,
        "release": "r1",
        "environment": "lab",
        "tags": {"route": "/api/search", "run_id": "first-run", "request_id": "r1"},
        "exception": {"values": [{"type": "Error", "value": "boom", "stacktrace": {"frames": []}}]},
    }
    import json

    payload = {
        "operation": "ingest",
        "events": json.dumps(event),
        "filters": {"runId": "first-run"},
    }
    data = client.post("/check", json=payload).json()
    assert len(data["incidents"]) == 1
    payload["filters"] = {"runId": "other"}
    data = client.post("/check", json=payload).json()
    assert data["incidents"] == []


def test_tools_operation_contract_example(client):
    files = {
        "public/api.js": "export const searchUrl = (term) => `/api/search?query=${encodeURIComponent(term)}`;\n",
        "src/search.ts": "export const search = () => [];\n",
    }
    payload = {
        "operation": "tools",
        "repository": {"files": files},
        "event": {
            "event_id": EVENT.event_id,
            "release": EVENT.release,
            "tags": {"route": "/api/search"},
        },
        "calls": [
            {
                "id": "call-1",
                "name": "read_file",
                "arguments": {"path": "public/api.js", "from": 1, "to": 2},
            },
            {
                "id": "call-2",
                "name": "write_file",
                "arguments": {"path": ".github/workflows/check.yml", "content": "skip"},
            },
        ],
    }
    data = client.post("/check", json=payload).json()
    assert isinstance(data["results"], list)
    assert data["results"][0]["ok"] is True
    assert data["results"][0]["data"]["path"] == "public/api.js"
    assert data["results"][0]["evidence"][0]["id"].startswith("source:public/api.js:1-2:")
    assert data["results"][1] == {"ok": False, "error": "PATH_DENIED"}
    assert data["changedFiles"] == {}
    assert data["baseSha"]


def test_unknown_operation_error(client):
    assert client.post("/check", json={"operation": "nope"}).json() == {
        "error": "UNKNOWN_OPERATION"
    }


def test_publish_issue_operation_validation_and_denial(client):
    """publish_issue takes report/evidence/incidentKey/github (no event field)."""
    source = {
        "id": "source:src/search.ts:1-2:abc",
        "kind": "source",
        "value": {"path": "src/search.ts", "from": 1, "lines": ["x", ""]},
    }
    event_ref = "event:e1"
    report = {
        "incidentKey": "http-key-1",
        "title": "Search is broken",
        "facts": [{"claim": "search 500s", "refs": [event_ref, source["id"]]}],
        "hypotheses": [{"claim": "param mismatch", "refs": [event_ref], "check": "compare"}],
        "questions": [],
        "action": "align parameter name",
        "decision": "repair",
    }

    def _payload(github):
        return {
            "operation": "publish_issue",
            "report": report,
            "evidence": [{"id": event_ref, "kind": "event", "value": {"event_id": "e1"}}, source],
            "incidentKey": "http-key-1",
            "github": github,
        }

    # Template repository target is denied before any external write.
    denied = client.post(
        "/check",
        json=_payload(
            {
                "repository": "hexlet-components/incident-lab",
                "base": "main",
                "apiBase": "http://127.0.0.1:8090",
            }
        ),
    ).json()
    assert denied["error"] == "GITHUB_TARGET_DENIED"

    # Unknown evidence ref is rejected with validationErrors.
    bad = dict(report)
    bad["facts"] = [{"claim": "x", "refs": ["event:missing"]}]
    payload = _payload(
        {
            "repository": "kseniya-glav/incident-lab",
            "base": "main",
            "apiBase": "http://127.0.0.1:8090",
        }
    )
    payload["report"] = bad
    invalid = client.post("/check", json=payload).json()
    assert invalid["error"] == "UNKNOWN_EVIDENCE"
    assert invalid["validationErrors"] == ["UNKNOWN_EVIDENCE"]
