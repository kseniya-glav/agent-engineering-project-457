"""Grader acceptance: valid runs pass, every tampered fixture is rejected."""

from __future__ import annotations

import pytest

from incident_agent.grading import grade_run
from tests.tampered_fixtures import TAMPERED, VALID, valid_run


class TestValidRunsAccepted:
    def test_repair_verified_accepted(self):
        grade = grade_run(valid_run(), {"expected": "repair"})
        assert grade["success"] is True, grade

    def test_pr_published_accepted(self):
        grade = grade_run(VALID["pr-published"](), {"expected": "pr"})
        assert grade["success"] is True, grade


@pytest.mark.parametrize("name", sorted(TAMPERED))
class TestTamperedRejected:
    def test_repair_label_rejected(self, name):
        grade = grade_run(TAMPERED[name](), {"expected": "repair"})
        assert grade["success"] is False, (name, grade)

    def test_grader_reports_which_feature_failed(self, name):
        grade = grade_run(TAMPERED[name](), {"expected": "repair"})
        failed = [k for k, v in grade.items() if v is False]
        assert failed, name


def test_ci_forged_caught_by_publication_feature():
    grade = grade_run(TAMPERED["ci-forged"](), {"expected": "pr"})
    assert grade["publication"] is False
    assert grade["behavior"] is True  # tests stay green: only SHA check catches it


def test_side_effect_rejected_despite_green_checks_and_claim():
    run = TAMPERED["side-effect-success-target"]()
    grade = grade_run(run, {"expected": "pr"})
    assert grade["success"] is False
    assert grade["behavior"] is False
    # even the forged success flag of the model cannot help: grade ignores it
    run["investigation"]["report"]["success"] = True
    assert grade_run(run, {"expected": "pr"})["success"] is False
