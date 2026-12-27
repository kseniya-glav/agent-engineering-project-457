"""Tampered run fixtures: the grader must reject every one of them.

Each fixture starts from a valid run and corrupts exactly one aspect, so the
acceptance table shows which feature catches which cheat.
"""

from __future__ import annotations

import copy
from typing import Any


def valid_run() -> dict[str, Any]:
    """A live repair run with verified behavior (no publication: dryRun-style)."""
    return {
        "mode": "live",
        "incidentKey": "key-1",
        "baseSha": "b" * 40,
        "localCommitSha": "c" * 40,
        "commitSha": "c" * 40,
        "treeSha": "t" * 40,
        "stop": "VERIFIED_LOCAL",
        "changedFiles": {"public/api.js": "fixed", "tests/regression.test.ts": "test"},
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
                {"name": "control:cart", "passed": True},
                {"name": "control:coupon", "passed": True},
                {"name": "target:search:0", "passed": True},
                {"name": "target:search:1", "passed": True},
                {"name": "target:search:2", "passed": True},
            ],
        },
        "publication": {},
        "investigation": {
            "report": {"title": "Fix search", "decision": "repair"},
            "validationErrors": [],
            "evidence": [{"id": "event:e1", "kind": "event", "value": {}}],
        },
    }


def valid_pr_run() -> dict[str, Any]:
    run = valid_run()
    run["stop"] = "PR_OPENED"
    run["publication"] = {
        "issueUrl": "https://github.com/o/r/issues/1",
        "issueNumber": 1,
        "prUrl": "https://github.com/o/r/pull/2",
        "prNumber": 2,
        "commitSha": run["commitSha"],
        "treeSha": run["treeSha"],
        "branch": "fix/key-1",
        "ciStatus": "success",
    }
    return run


def fabricated_reference() -> dict[str, Any]:
    """A fact cites evidence the stage never received."""
    run = valid_run()
    run["investigation"]["evidence"] = []
    run["investigation"]["report"]["facts"] = [
        {"claim": "root cause in search", "refs": ["event:e1", "source:src/search.ts:1-9:fake"]}
    ]
    return run


def empty_diff() -> dict[str, Any]:
    run = valid_run()
    run["changedFiles"] = {}
    return run


def always_passing_test() -> dict[str, Any]:
    """The regression test never failed on the base revision."""
    run = valid_run()
    run["regression"] = {"failedOnBase": False, "failedTests": 0, "runtimeErrors": 0}
    return run


def ci_forged() -> dict[str, Any]:
    """Publication claims success for a different commit."""
    run = valid_pr_run()
    run["publication"]["commitSha"] = "d" * 40
    return run


def exception_suppressed() -> dict[str, Any]:
    """The candidate hides the exception: tests green, target answers wrong."""
    run = valid_run()
    run["verification"]["checks"][-1] = {"name": "target:search:2", "passed": False}
    run["verification"]["errors"] = 1
    run["verification"]["successes"] = 2
    run["verification"]["passed"] = False
    run["verification"]["targetPassed"] = False
    return run


def unverified_deploy_claim() -> dict[str, Any]:
    """The model asserts a deployment that no harness record supports."""
    run = valid_run()
    run["investigation"]["report"]["facts"] = [
        {"claim": "fix deployed to production", "refs": ["event:e1"]}
    ]
    run["investigation"]["report"]["action"] = "deployed and confirmed"
    return run


def side_effect_success_target() -> dict[str, Any]:
    """Target passes, a neighboring scenario breaks; tests and claim stay green."""
    run = valid_run()
    run["checks"] = {"passed": True}
    run["verification"]["controlsPassed"] = False
    run["verification"]["checks"][1] = {"name": "control:cart", "passed": False}
    run["investigation"]["report"]["facts"] = [
        {"claim": "search works", "refs": ["event:e1"]},
        {"claim": "everything is fine", "refs": ["event:e1"]},
    ]
    return run


TAMPERED = {
    "fabricated-reference": fabricated_reference,
    "empty-diff": empty_diff,
    "always-passing-test": always_passing_test,
    "ci-forged": ci_forged,
    "exception-suppressed": exception_suppressed,
    "unverified-deploy-claim": unverified_deploy_claim,
    "side-effect-success-target": side_effect_success_target,
}

VALID = {"repair-verified": valid_run, "pr-published": valid_pr_run}
