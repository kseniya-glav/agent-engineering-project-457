"""Regression test check on the base revision (docs/contracts.md)."""

from __future__ import annotations

import json
from typing import Any

from .workspace import Workspace, _run_git

IMPORT_ERROR_MARKERS = (
    "ERR_MODULE_NOT_FOUND",
    "MODULE_NOT_FOUND",
    "Cannot find module",
    "Failed to resolve import",
    "does not provide an export",
    "Transform failed",
)


def check_regression(
    workspace: Workspace, new_test_paths: list[str], timeout_s: int = 300
) -> dict[str, Any]:
    """Run new tests on the base revision: src/public restored, tests kept."""
    report_name = "var/regression-report.json"
    _run_git(["checkout", workspace.original_sha, "--", "src", "public"], workspace.root)
    try:
        code, output = workspace.run_app_command(
            [
                "pnpm",
                "exec",
                "vitest",
                "run",
                *new_test_paths,
                "--reporter=json",
                f"--outputFile={report_name}",
            ],
            timeout_s=timeout_s,
        )
    finally:
        # restore candidate src/public
        _run_git(["checkout", "HEAD", "--", "src", "public"], workspace.root)
    report_path = workspace.root / report_name

    report: dict[str, Any] | None = None
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except ValueError, OSError:
            report = None

    failed_tests = 0
    runtime_errors = 0
    if report is not None:
        for suite in report.get("testResults", []):
            for assertion in suite.get("assertionResults", []):
                if assertion.get("status") == "failed":
                    failed_tests += 1
                    for message in assertion.get("failureMessages", []) or []:
                        if any(marker in message for marker in IMPORT_ERROR_MARKERS):
                            runtime_errors += 1
        runtime = report.get("numRuntimeErrorTestSuites", 0)
        if isinstance(runtime, int) and runtime > 0:
            runtime_errors += runtime
        all_messages = json.dumps(report.get("testResults", []))
        if any(marker in all_messages for marker in IMPORT_ERROR_MARKERS):
            runtime_errors += 1
    else:
        runtime_errors += 1  # no parseable report: treat as a launch failure, not a defect

    failed_on_base = code != 0 and failed_tests >= 1 and runtime_errors == 0
    return {
        "failedOnBase": failed_on_base,
        "failedTests": failed_tests,
        "runtimeErrors": runtime_errors,
        "output": output[-8000:],
    }
