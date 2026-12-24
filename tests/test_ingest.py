"""Ingest: dedup, filters, broken lines."""

from __future__ import annotations

import json

from incident_agent.models import ingest_events

BASE = {
    "event_id": "e1",
    "timestamp": 1793000000,
    "release": "r1",
    "environment": "lab",
    "tags": {"route": "/api/search", "run_id": "first-run", "request_id": "q1"},
    "exception": {
        "values": [
            {
                "type": "Error",
                "value": "Missing required search parameter q",
                "stacktrace": {
                    "frames": [
                        {
                            "filename": "/app/src/server.ts",
                            "function": "handle",
                            "lineno": 40,
                            "in_app": True,
                        },
                        {
                            "filename": "/app/src/search.ts",
                            "function": "searchProducts",
                            "lineno": 7,
                            "in_app": True,
                        },
                    ]
                },
            }
        ]
    },
}


def _line(event_id: str, run_id: str = "first-run", release: str = "r1") -> str:
    ev = dict(BASE, event_id=event_id, release=release)
    ev["tags"] = dict(BASE["tags"], run_id=run_id)
    return json.dumps(ev)


def test_duplicate_event_id_counted_once():
    result = ingest_events(f"{_line('e1')}\n{_line('e1')}")
    assert len(result[0]) == 1
    assert len(result[0][0].events) == 1


def test_repeats_merge_into_one_incident():
    result = ingest_events(f"{_line('e1')}\n{_line('e2')}\n{_line('e3')}")
    assert len(result[0]) == 1
    assert len(result[0][0].events) == 3


def test_filters_drop_foreign_run_and_release():
    jsonl = "\n".join([_line("e1"), _line("e2", run_id="other"), _line("e3", release="r9")])
    result = ingest_events(jsonl, {"runId": "first-run", "release": "r1"})
    assert len(result[0]) == 1
    assert [e.event_id for e in result[0][0].events] == ["e1"]


def test_broken_line_rejected_others_kept():
    jsonl = "\n".join([_line("e1"), "{broken", _line("e2")])
    result = ingest_events(jsonl)
    assert len(result[0]) == 1
    assert len(result[0][0].events) == 2
    assert result[1][0]["line"] == 2
    assert result[1][0]["error"]


def test_different_functions_different_groups():
    other = json.dumps(
        dict(
            BASE,
            event_id="e9",
            exception={
                "values": [
                    dict(
                        BASE["exception"]["values"][0],
                        stacktrace={
                            "frames": [
                                {
                                    "filename": "/app/src/search.ts",
                                    "function": "otherFn",
                                    "lineno": 9,
                                    "in_app": True,
                                }
                            ]
                        },
                    )
                ]
            },
        )
    )
    result = ingest_events(f"{_line('e1')}\n{other}")
    assert len(result[0]) == 2
