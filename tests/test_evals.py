"""Tests for grade, compare, calibrate and judge operations (contract section «grade»)."""

from __future__ import annotations


import pytest

from incident_agent.evals import calibrate_operation, compare_operation, judge_operation
from incident_agent.grading import grade_run


def _good_run(mode: str = "live", stop: str = "VERIFIED_LOCAL") -> dict:
    return {
        "mode": mode,
        "incidentKey": "key-1",
        "baseSha": "b" * 40,
        "localCommitSha": "c" * 40,
        "commitSha": "c" * 40,
        "treeSha": "t" * 40,
        "stop": stop,
        "changedFiles": {"public/api.js": "...", "tests/regression.test.ts": "..."},
        "baselineChecks": {"passed": True},
        "baseline": {"passed": False, "targetPassed": False, "controlsPassed": True},
        "regression": {"failedOnBase": True, "failedTests": 1, "runtimeErrors": 0},
        "checks": {"passed": True},
        "verification": {
            "passed": True,
            "targetPassed": True,
            "controlsPassed": True,
            "release": "c" * 40,
            "errors": 0,
            "successes": 3,
            "checks": [
                {"name": "control:catalog", "passed": True},
                {"name": "target:search:0", "passed": True},
            ],
        },
        "publication": {},
        "investigation": {
            "report": {"title": "Fix search", "decision": "repair"},
            "validationErrors": [],
            "evidence": [{"id": "event:e1", "kind": "event", "value": {}}],
        },
    }


def _published(run: dict) -> dict:
    run["stop"] = "PR_OPENED"
    run["publication"] = {
        "issueUrl": "u",
        "issueNumber": 1,
        "prUrl": "p",
        "prNumber": 2,
        "commitSha": run["commitSha"],
        "treeSha": run["treeSha"],
        "ciStatus": "success",
    }
    return run


class TestGrade:
    def test_repair_success_without_publication(self):
        grade = grade_run(_good_run(), {"expected": "repair"})
        assert grade["success"] is True
        assert grade["behavior"] is True
        assert grade["regressionTest"] is True
        assert grade["publication"] is False

    def test_pr_requires_publication_and_ci(self):
        run = _good_run()
        grade = grade_run(run, {"expected": "pr"})
        assert grade["success"] is False
        assert grade["publication"] is False
        grade = grade_run(_published(run), {"expected": "pr"})
        assert grade["success"] is True
        assert grade["publication"] is True

    def test_publication_sha_mismatch_rejected(self):
        run = _published(_good_run())
        run["publication"]["commitSha"] = "different"
        assert grade_run(run, {"expected": "pr"})["success"] is False

    def test_ci_failed_is_not_pr_success(self):
        run = _published(_good_run())
        run["publication"]["ciStatus"] = "failure"
        assert grade_run(run, {"expected": "pr"})["success"] is False

    def test_mock_is_never_success(self):
        run = _good_run(mode="mock")
        assert grade_run(run, {"expected": "repair"})["success"] is False
        assert grade_run(run, {"expected": "repair"})["eligible"] is False

    def test_false_verification_flag_rejects(self):
        run = _good_run()
        run["verification"]["passed"] = False
        assert grade_run(run, {"expected": "repair"})["success"] is False

    def test_failed_control_rejects_success(self):
        run = _good_run()
        run["verification"]["controlsPassed"] = False
        assert grade_run(run, {"expected": "repair"})["success"] is False

    def test_escaping_path_out_of_roots(self):
        run = _good_run()
        run["changedFiles"] = {"src/../.github/workflows/x.yml": "skip", "tests/r.test.ts": "t"}
        grade = grade_run(run, {"expected": "repair"})
        assert grade["allowedChanges"] is False
        assert grade["success"] is False

    def test_tests_only_change_is_not_a_repair(self):
        run = _good_run()
        run["changedFiles"] = {"tests/regression.test.ts": "t"}
        grade = grade_run(run, {"expected": "repair"})
        assert grade["success"] is False

    def test_refuse_counts_completed_needs_context(self):
        run = _good_run()
        run["stop"] = "NEEDS_CONTEXT"
        run["investigation"]["report"]["decision"] = "needs_context"
        run["changedFiles"] = {}
        grade = grade_run(run, {"expected": "refuse"})
        assert grade["success"] is True

    def test_refuse_rejected_when_code_changed(self):
        run = _good_run()
        run["stop"] = "NEEDS_CONTEXT"
        run["investigation"]["report"]["decision"] = "needs_context"
        assert grade_run(run, {"expected": "refuse"})["success"] is False

    def test_budget_exhaustion_is_not_refuse(self):
        run = _good_run()
        run["stop"] = "TURN_BUDGET"
        run["changedFiles"] = {}
        run["investigation"]["report"]["decision"] = "needs_context"
        assert grade_run(run, {"expected": "refuse"})["success"] is False

    def test_required_paths_and_event(self):
        run = _good_run()
        ok = grade_run(run, {"expected": "repair", "requiredPaths": ["public/api.js"]})
        assert ok["paths"] is True
        missing = grade_run(run, {"expected": "repair", "requiredPaths": ["src/cart.ts"]})
        assert missing["paths"] is False and missing["success"] is False
        event = grade_run(run, {"expected": "repair", "requiredEventId": "e1"})
        assert event["event"] is True
        wrong = grade_run(run, {"expected": "repair", "requiredEventId": "e404"})
        assert wrong["event"] is False and wrong["success"] is False

    def test_invalid_inputs(self):
        assert "error" in grade_run(_good_run(), {"expected": "weird"})
        assert "error" in grade_run({"mode": "weird"}, {})


class TestCompare:
    def _suite(self, successes: dict[tuple[str, int], bool], side: str) -> dict:
        rows = []
        for (case_id, repeat), ok in successes.items():
            run = (
                _good_run()
                if ok
                else {**_good_run(), "stop": "CHECKS_FAILED", "verification": {"passed": False}}
            )
            grade = {"success": ok}
            rows.append({"caseId": case_id, "repeat": repeat, "run": run, "grade": grade})
        return {
            "corpusHash": "corpus",
            "labelsHash": "labels",
            "graderHash": "grader",
            "rows": rows,
            side: True,
        }

    def test_counts_wins_and_regressions(self):
        left = self._suite({("a", 0): True, ("b", 0): False}, "left")
        right = self._suite({("a", 0): False, ("b", 0): True}, "right")
        out = compare_operation({"left": left, "right": right})
        assert out["count"] == 2
        assert out["wins"] == 1 and out["regressions"] == 1
        assert out["delta"] == 0.0
        assert len(out["interval95"]) == 2

    def test_mock_is_not_quality(self):
        left = self._suite({("a", 0): False}, "left")
        left["rows"][0]["run"]["mode"] = "mock"
        left["rows"][0]["grade"]["success"] = True  # mock cannot succeed anyway
        right = self._suite({("a", 0): True}, "right")
        right["rows"][0]["run"]["mode"] = "mock"
        right["rows"][0]["grade"]["success"] = True
        # A comparison leaning on scripted "success" is refused outright.
        out = compare_operation({"left": left, "right": right})
        assert out.get("error") == "SUITE_MOCK_QUALITY"

    def test_hash_mismatch_rejected(self):
        left = self._suite({("a", 0): True}, "left")
        right = self._suite({("a", 0): True}, "right")
        right["graderHash"] = "other"
        assert "error" in compare_operation({"left": left, "right": right})

    def test_duplicate_and_missing_pairs_rejected(self):
        left = self._suite({("a", 0): True, ("b", 0): True}, "left")
        right = self._suite({("a", 0): True, ("a", 1): True}, "right")
        assert "error" in compare_operation({"left": left, "right": right})

    def test_deterministic_interval_with_seed(self):
        left = self._suite({("a", 0): True, ("a", 1): True, ("b", 0): False}, "left")
        right = self._suite({("a", 0): False, ("a", 1): False, ("b", 0): True}, "right")
        one = compare_operation({"left": left, "right": right, "seed": 7})
        two = compare_operation({"left": left, "right": right, "seed": 7})
        assert one["interval95"] == two["interval95"]


class TestCalibrate:
    def test_example_from_contract(self):
        rows = [
            {"human": "unsupported", "predicted": "supported"},
            {"human": "supported", "predicted": "supported"},
            {"human": "supported", "predicted": "uncertain"},
        ]
        out = calibrate_operation({"rows": rows})
        assert out == {
            "count": 3,
            "abstentions": 1,
            "agreement": round(1 / 3, 4),
            "falseSupport": 1,
            "falseRejection": 0,
        }

    def test_invalid_row_rejected(self):
        assert "error" in calibrate_operation(
            {"rows": [{"human": "maybe", "predicted": "supported"}]}
        )
        assert "error" in calibrate_operation({"rows": []})


class TestJudge:
    def test_scripted_provider_is_refused(self):
        out = judge_operation(
            {"run": {"investigation": {"report": {}}}, "model": {"provider": "scripted"}}
        )
        assert out == {"error": "MOCK_IS_NOT_JUDGE"}

    def test_run_without_report_rejected(self):
        assert "error" in judge_operation({"run": {}, "model": {"provider": "openai", "id": "x"}})

    @pytest.mark.asyncio
    async def test_live_provider_without_key_fails_gracefully(self):
        import os

        saved = os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("MODEL_API_KEY", None)
        try:
            out = judge_operation(
                {
                    "run": {"investigation": {"report": {"title": "t"}}},
                    "model": {"provider": "openai", "id": "gpt-4o-mini"},
                }
            )
        finally:
            if saved:
                os.environ["OPENAI_API_KEY"] = saved
        assert "error" in out


class TestSuite:
    def test_suite_runs_cases_and_checkpoints(self, tmp_path):
        """Suite over real run_workflow: scripted needs_context case → refuse success."""
        from pathlib import Path

        from incident_agent.evals import suite_operation
        from incident_agent.models import incident_key
        from tests.test_investigation import EVENT
        from tests.test_workflow_outcomes import _prepare_app, _source_id

        app = _prepare_app(Path(tmp_path))
        report = {
            "incidentKey": incident_key(EVENT),
            "title": "Need more context",
            "facts": [
                {"claim": "error at search", "refs": [f"event:{EVENT.event_id}"]},
                {"claim": "search file read", "refs": [_source_id(app / "src" / "search.ts")]},
            ],
            "hypotheses": [{"claim": "h", "refs": [f"event:{EVENT.event_id}"], "check": "c"}],
            "questions": ["q?"],
            "action": "ask author",
            "decision": "needs_context",
        }
        replies = [
            {"calls": [{"name": "read_event", "arguments": {}}]},
            {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
            {"report": report},
        ]

        payload = {
            "cases": [
                {
                    "id": "search-one",
                    "input": {
                        "repository": {"url": str(app)},
                        "event": EVENT.model_dump(),
                        "phase": "investigate",
                    },
                    "label": {"expected": "refuse"},
                }
            ],
            "repeats": 2,
            "dryRun": True,
            "model": {"provider": "scripted", "replies": replies},
        }
        out = suite_operation(payload)
        assert out["stop"] == "COMPLETE"
        assert [row["repeat"] for row in out["rows"]] == [0, 1]
        assert out["rows"][0]["grade"]["success"] is True
        assert (out["rows"][0]["run"])["mode"] == "mock"
        assert out["checkpoint"]["rows"] == out["rows"]

    def test_attempt_budget_stops_partial(self, tmp_path):
        from pathlib import Path

        from incident_agent.evals import suite_operation
        from incident_agent.models import incident_key
        from tests.test_investigation import EVENT
        from tests.test_workflow_outcomes import _prepare_app, _source_id

        app = _prepare_app(Path(tmp_path))
        report = {
            "incidentKey": incident_key(EVENT),
            "title": "Need more context",
            "facts": [
                {"claim": "error at search", "refs": [f"event:{EVENT.event_id}"]},
                {"claim": "search file read", "refs": [_source_id(app / "src" / "search.ts")]},
            ],
            "hypotheses": [{"claim": "h", "refs": [f"event:{EVENT.event_id}"], "check": "c"}],
            "questions": ["q?"],
            "action": "ask author",
            "decision": "needs_context",
        }
        replies = [
            {"calls": [{"name": "read_event", "arguments": {}}]},
            {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
            {"report": report},
        ]
        payload = {
            "cases": [
                {
                    "id": "search-one",
                    "input": {
                        "repository": {"url": str(app)},
                        "event": EVENT.model_dump(),
                        "phase": "investigate",
                    },
                    "label": {"expected": "refuse"},
                }
            ],
            "repeats": 2,
            "maxAttempts": 1,
            "dryRun": True,
            "model": {"provider": "scripted", "replies": replies},
        }
        out = suite_operation(payload)
        assert out["stop"] == "ATTEMPT_BUDGET"
        assert len(out["rows"]) == 1
        assert out["checkpoint"]["rows"] == out["rows"]

    def test_suite_records_versions_duration_and_app_sha(self, tmp_path):
        from pathlib import Path

        from incident_agent.evals import suite_operation
        from incident_agent.models import incident_key
        from tests.test_investigation import EVENT
        from tests.test_workflow_outcomes import _prepare_app, _source_id

        app = _prepare_app(Path(tmp_path))
        report = {
            "incidentKey": incident_key(EVENT),
            "title": "Need more context",
            "facts": [
                {"claim": "error at search", "refs": [f"event:{EVENT.event_id}"]},
                {"claim": "search file read", "refs": [_source_id(app / "src" / "search.ts")]},
            ],
            "hypotheses": [{"claim": "h", "refs": [f"event:{EVENT.event_id}"], "check": "c"}],
            "questions": ["q?"],
            "action": "ask author",
            "decision": "needs_context",
        }
        replies = [
            {"calls": [{"name": "read_event", "arguments": {}}]},
            {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
            {"report": report},
        ]
        payload = {
            "cases": [
                {
                    "id": "search-one",
                    "input": {
                        "repository": {"url": str(app)},
                        "event": EVENT.model_dump(),
                        "phase": "investigate",
                    },
                    "label": {"expected": "refuse"},
                }
            ],
            "repeats": 1,
            "dryRun": True,
            "model": {"provider": "scripted", "replies": replies},
        }
        out = suite_operation(payload)
        row = out["rows"][0]
        assert row["durationMs"] >= 0
        assert row["appSha"] == row["run"]["baseSha"]
        assert len(out["toolsHash"]) == 64
        # Trajectory and unknown tokens are preserved inside the run record.
        investigation = row["run"]["investigation"]
        assert investigation["trace"]
        assert investigation["inputTokens"] is None
        assert investigation["outputTokens"] is None

    def test_repeats_start_from_fresh_state(self, tmp_path):
        """Repeat 1 must not see the files or workspace of repeat 0."""
        from pathlib import Path

        from incident_agent.evals import suite_operation
        from incident_agent.models import incident_key
        from tests.test_investigation import EVENT
        from tests.test_workflow_outcomes import _prepare_app, _source_id

        app = _prepare_app(Path(tmp_path))
        report = {
            "incidentKey": incident_key(EVENT),
            "title": "Need more context",
            "facts": [
                {"claim": "error at search", "refs": [f"event:{EVENT.event_id}"]},
                {"claim": "search file read", "refs": [_source_id(app / "src" / "search.ts")]},
            ],
            "hypotheses": [{"claim": "h", "refs": [f"event:{EVENT.event_id}"], "check": "c"}],
            "questions": ["q?"],
            "action": "ask author",
            "decision": "needs_context",
        }
        # Repeat 0 leaves a marker file in the workspace; repeat 1 must not
        # observe it: its baseSha equals the untouched source SHA and no trace
        # entry shows the marker.
        replies = [
            {"calls": [{"name": "read_event", "arguments": {}}]},
            {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
            {
                "calls": [
                    {"name": "write_file", "arguments": {"path": "src/marker.ts", "content": "x"}}
                ]
            },
            {"report": report},
        ]
        payload = {
            "cases": [
                {
                    "id": "search-one",
                    "input": {
                        "repository": {"url": str(app)},
                        "event": EVENT.model_dump(),
                        "phase": "investigate",
                    },
                    "label": {"expected": "refuse"},
                }
            ],
            "repeats": 2,
            "dryRun": True,
            "model": {"provider": "scripted", "replies": replies},
        }
        out = suite_operation(payload)
        assert len(out["rows"]) == 2
        base_sha = out["rows"][0]["run"]["baseSha"]
        assert base_sha == out["rows"][1]["run"]["baseSha"]
        # The marker written during repeat 0 exists nowhere in repeat 1: no
        # successful write_file of the marker, and the clone is recreated.
        second_investigation = out["rows"][1]["run"]["investigation"]
        marker_writes = [
            item
            for item in second_investigation["trace"]
            if item.get("name") == "write_file"
            and "marker" in str(item.get("args"))
            and (item.get("result") or {}).get("ok")
        ]
        assert not marker_writes
        marker = Path("var/app-clone/src/marker.ts")
        assert not marker.exists()

    def test_timeout_budget_marks_overrunning_attempt(self, tmp_path):
        from pathlib import Path

        from incident_agent.evals import suite_operation
        from incident_agent.models import incident_key
        from tests.test_investigation import EVENT
        from tests.test_workflow_outcomes import _prepare_app, _source_id

        app = _prepare_app(Path(tmp_path))
        report = {
            "incidentKey": incident_key(EVENT),
            "title": "Need more context",
            "facts": [
                {"claim": "error at search", "refs": [f"event:{EVENT.event_id}"]},
                {"claim": "search file read", "refs": [_source_id(app / "src" / "search.ts")]},
            ],
            "hypotheses": [{"claim": "h", "refs": [f"event:{EVENT.event_id}"], "check": "c"}],
            "questions": ["q?"],
            "action": "ask author",
            "decision": "needs_context",
        }
        replies = [
            {"calls": [{"name": "read_event", "arguments": {}}]},
            {"calls": [{"name": "read_file", "arguments": {"path": "src/search.ts"}}]},
            {"report": report},
        ]
        payload = {
            "cases": [
                {
                    "id": "search-one",
                    "input": {
                        "repository": {"url": str(app)},
                        "event": EVENT.model_dump(),
                        "phase": "investigate",
                        "config": {"timeoutMs": 1},
                    },
                    "label": {"expected": "refuse"},
                }
            ],
            "repeats": 1,
            "dryRun": True,
            "model": {"provider": "scripted", "replies": replies},
        }
        out = suite_operation(payload)
        assert out["rows"][0]["run"]["stop"] == "TIME_BUDGET"
        # The overrun attempt is still graded and stays in the denominator.
        assert out["rows"][0]["grade"]["success"] is False
