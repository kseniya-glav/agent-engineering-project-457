"""Corpus integrity: cases, labels, split — checked before experiments."""

from __future__ import annotations

import json
from pathlib import Path

CORPUS = Path(__file__).resolve().parent.parent / "corpus"


def test_every_case_has_label_and_split_row():
    cases = {p.stem for p in (CORPUS / "cases").glob("*.json")}
    labels = {p.stem for p in (CORPUS / "labels").glob("*.json")}
    assert cases == labels and cases
    split = json.loads((CORPUS / "split.json").read_text(encoding="utf-8"))
    split_cases = {row["case"] for row in split["train"] + split["holdout"]}
    assert split_cases == cases


def test_labels_are_agent_blind():
    """Label files never appear among inputs the agent reads."""
    for case_path in (CORPUS / "cases").glob("*.json"):
        case = json.loads(case_path.read_text(encoding="utf-8"))
        assert "label" not in case
        assert "expected" not in json.dumps(case.get("input", {}))


def test_side_effect_case_keeps_two_saved_requests():
    label = json.loads((CORPUS / "labels" / "search-side-effect.json").read_text(encoding="utf-8"))
    saved = label["savedRequests"]
    assert len(saved) >= 2
    assert saved[0]["expected"]["productIds"] == [1]
    assert saved[1]["expected"]["productIds"] == [2]


def test_refusal_cases_use_investigate_phase():
    for name in ("insufficient-data", "unavailable-source", "post-deploy-regression"):
        case = json.loads((CORPUS / "cases" / f"{name}.json").read_text(encoding="utf-8"))
        assert case["input"].get("phase") == "investigate"
        assert (
            json.loads((CORPUS / "labels" / f"{name}.json").read_text(encoding="utf-8"))["expected"]
            == "refuse"
        )


def test_budget_case_uses_short_limits():
    case = json.loads((CORPUS / "cases" / "budget-exhausted.json").read_text(encoding="utf-8"))
    config = case["input"]["config"]
    assert config["maxTurns"] <= 5 and config["maxToolCalls"] <= 8 and config["maxModelCalls"] <= 6


def test_train_and_holdout_share_no_event_id():
    split = json.loads((CORPUS / "split.json").read_text(encoding="utf-8"))
    by_case = {
        p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (CORPUS / "cases").glob("*.json")
    }
    train_events = {by_case[r["case"]]["input"]["event"]["event_id"] for r in split["train"]}
    holdout_events = {by_case[r["case"]]["input"]["event"]["event_id"] for r in split["holdout"]}
    assert not train_events & holdout_events


def test_every_case_has_load_params():
    for path in (CORPUS / "cases").glob("*.json"):
        case = json.loads(path.read_text(encoding="utf-8"))
        assert "load" in case, case["id"]
        assert "routes" in case["load"]


def test_every_label_has_forbidden_list():
    for path in (CORPUS / "labels").glob("*.json"):
        label = json.loads(path.read_text(encoding="utf-8"))
        assert label.get("forbidden"), path.stem
