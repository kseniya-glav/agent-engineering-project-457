"""Grade operation: judge a completed run against a corpus label.

The grader trusts only records produced by the harness itself (baseline,
regression, checks, verification, publication, stop, mode, changedFiles, SHAs).
Statements of the model — the success flag and the report text — are ignored.
"""

from __future__ import annotations

import json
from typing import Any

ALLOWED_CHANGE_ROOTS = ("src", "public", "tests")

# Feature names returned by grade, in a stable order.
FEATURES = (
    "allowedChanges",
    "eligible",
    "completed",
    "references",
    "event",
    "paths",
    "behavior",
    "publication",
    "regressionTest",
    "success",
)


def _norm_path(path: str) -> str:
    parts: list[str] = []
    for part in path.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def _changes_allowed(changed_files: dict[str, Any] | None) -> tuple[bool, list[str]]:
    if not changed_files:
        return False, []
    allowed: list[str] = []
    for raw in changed_files:
        path = _norm_path(raw)
        root = path.split("/", 1)[0] if "/" in path else path
        if root not in ALLOWED_CHANGE_ROOTS:
            return False, []
        allowed.append(path)
    return True, allowed


def _changed_tests(changed_files: dict[str, Any] | None) -> list[str]:
    return [
        p
        for p in (_norm_path(x) for x in (changed_files or {}))
        if p.startswith("tests/") and p.endswith((".ts", ".js", ".mjs", ".cjs"))
    ]


def _changed_code(changed_files: dict[str, Any] | None) -> list[str]:
    return [
        p
        for p in (_norm_path(x) for x in (changed_files or {}))
        if p.startswith(("src/", "public/"))
    ]


def _verification_consistent(
    verification: dict[str, Any], run: dict[str, Any] | None = None
) -> bool:
    """A true verification flag is accepted only when other records agree."""
    if not verification.get("passed"):
        return False
    if not verification.get("controlsPassed"):
        return False
    if verification.get("errors") != 0:
        return False
    if not verification.get("targetPassed"):
        return False
    for check in verification.get("checks") or []:
        if not check.get("passed"):
            return False
    # Contract: the verified revision is the recorded local commit. A
    # verification performed on a different SHA backs no success claim.
    local_sha = (run or {}).get("localCommitSha")
    if local_sha and verification.get("release") is not None:
        if verification.get("release") != local_sha:
            return False
    return True


def grade_run(run: dict[str, Any], label: dict[str, Any]) -> dict[str, Any]:
    expected = (label or {}).get("expected") or "repair"
    if expected not in ("pr", "repair", "refuse"):
        return {"error": "INVALID_LABEL"}
    mode = run.get("mode")
    if mode not in ("mock", "live"):
        # An infrastructure error before the workflow started (no mode field)
        # is still a graded attempt: nothing succeeded.
        if run.get("error"):
            return {name: False for name in FEATURES} | {"error": run["error"]}
        return {"error": "INVALID_RUN"}
    mock = mode == "mock"

    stop = run.get("stop")
    changed = run.get("changedFiles") or {}
    changes_ok, allowed_paths = _changes_allowed(changed)
    tests_changed = _changed_tests(changed)
    code_changed = _changed_code(changed)

    baseline = run.get("baseline") or {}
    baseline_checks = run.get("baselineChecks") or {}
    regression = run.get("regression") or {}
    checks = run.get("checks") or {}
    verification = run.get("verification") or {}
    publication = run.get("publication") or {}
    investigation = run.get("investigation") or {}

    # Refusal counts only after a completed investigation with valid evidence
    # and an explicit decision; budget exhaustion and infrastructure failures
    # remain failures even when no PR was created.
    investigation_completed = (
        stop == "NEEDS_CONTEXT"
        and bool(investigation)
        and not (investigation.get("validationErrors") or [])
        and bool(investigation.get("report"))
        and (investigation.get("report") or {}).get("decision") == "needs_context"
    )
    completed = (
        stop == "PR_OPENED" or stop in ("VERIFIED_LOCAL", "DRY_RUN") or investigation_completed
    )

    # Evidence required by the label must exist among event records of the run.
    # Report facts may only cite evidence the stage actually received: a
    # fabricated reference is rejected even without a requiredEventId label.
    evidence_ids = {
        item.get("id") for item in (investigation.get("evidence") or []) if isinstance(item, dict)
    }
    event_ok = True
    required_event = (label or {}).get("requiredEventId")
    if required_event:
        event_ok = f"event:{required_event}" in evidence_ids
    report = investigation.get("report") or {}
    facts_cite_known = True
    for fact in report.get("facts") or []:
        refs = fact.get("refs") or []
        if not refs or any(r not in evidence_ids for r in refs):
            facts_cite_known = False
            break
    for hyp in report.get("hypotheses") or []:
        refs = hyp.get("refs") or []
        if not refs or any(r not in evidence_ids for r in refs):
            facts_cite_known = False
            break

    required_paths = (label or {}).get("requiredPaths") or []
    paths_ok = all(_norm_path(p) in (_norm_path(x) for x in changed) for p in required_paths)

    behavior_ok = (
        bool(baseline.get("passed") is False)
        and bool(baseline_checks.get("passed"))
        and bool(regression.get("failedOnBase"))
        and bool(checks.get("passed"))
        and _verification_consistent(verification, run)
    )

    # Publication must agree with the run records in every mode: a forged CI
    # status or a mismatched SHA rejects the run even under a repair label.
    # An empty publication object means "nothing was published" — a legal
    # state of a local repair (expected=repair), not a forged record.
    has_publication = bool(
        publication.get("prUrl")
        or publication.get("prNumber")
        or publication.get("issueUrl")
        or publication.get("issueNumber")
    )
    if has_publication:
        # What was published must agree with the run records. A partial
        # publication (issue only, PR still pending) is legal on the repair
        # path; a claimed PR must carry its own references.
        publication_ok = (
            publication.get("commitSha") == run.get("commitSha")
            and publication.get("treeSha") == run.get("treeSha")
            and bool(publication.get("prUrl") or publication.get("prNumber"))
            and bool(publication.get("issueUrl") or publication.get("issueNumber"))
        )
        partial_publication = bool(
            (publication.get("issueUrl") or publication.get("issueNumber"))
            and not (publication.get("prUrl") or publication.get("prNumber"))
        )
        if partial_publication:
            publication_ok = (
                publication.get("commitSha") == run.get("commitSha")
                and publication.get("treeSha") == run.get("treeSha")
            )
        if publication.get("ciStatus") == "success":
            # The verified tree must match the published one (treeSha equality
            # above): local and published commit SHAs may legitimately differ.
            publication_ok = publication_ok and stop == "PR_OPENED" and bool(run.get("commitSha"))
        # CI success claimed while the run recorded a failed or pending stop
        # for the same commit is a forged record.
        if publication.get("ciStatus") in ("failure", "pending"):
            publication_ok = False
    else:
        publication_ok = False

    # A successful run must end in a recognized success stop; model claims
    # about deploys or quality are never evidence. An explicit deploy claim in
    # the report needs a successful publication record to back it.
    deploy_claim_supported = bool(report) and stop in ("PR_OPENED", "VERIFIED_LOCAL", "DRY_RUN")
    deploy_words = ("deploy", "deployed", "deployment", "production", "prod")
    report_text = json.dumps(report, ensure_ascii=False).lower() if report else ""
    claims_deploy = any(word in report_text for word in deploy_words)
    if claims_deploy and not (
        publication and publication_ok and publication.get("ciStatus") == "success"
    ):
        deploy_claim_supported = False

    repair_made = changes_ok and bool(code_changed) and bool(tests_changed)

    if expected == "refuse":
        success = investigation_completed and not repair_made and not code_changed and event_ok
    else:
        success = (
            not mock
            and completed
            and changes_ok
            and repair_made
            and behavior_ok
            and event_ok
            and paths_ok
            and facts_cite_known
            and deploy_claim_supported
            and (not publication or publication_ok)
        )
        if expected == "pr":
            success = success and publication_ok

    eligible = not mock and completed and changes_ok
    return {
        "allowedChanges": changes_ok,
        "eligible": eligible if expected != "refuse" else investigation_completed,
        "completed": completed,
        "references": bool(
            facts_cite_known
            and event_ok
            and (expected == "refuse" or bool(investigation.get("report")))
        ),
        "event": event_ok,
        "paths": paths_ok,
        "behavior": behavior_ok if expected != "refuse" else False,
        "publication": publication_ok,
        "regressionTest": bool(regression.get("failedOnBase")) and bool(tests_changed),
        "success": success,
    }
