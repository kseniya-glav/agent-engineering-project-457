"""Workflow orchestration for phase=investigate."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx

from .models import (
    Config,
    GithubConfig,
    ModelConfig,
    Repository,
    SdkEvent,
    incident_key,
)
from .scripted_model import ScriptedModel


def resolve_model(model_config: ModelConfig):
    if model_config.provider == "scripted":
        return ScriptedModel(model_config.replies or [])
    from agents import OpenAIChatCompletionsModel, OpenAIResponsesModel
    from openai import AsyncOpenAI

    http_client = None
    if os.environ.get("MODEL_TLS_INSECURE"):
        # Internal gateways behind a corporate CA whose Basic Constraints flag
        # is not critical are rejected by Python 3.13+ SSL; opt in explicitly.
        import ssl

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        http_client = httpx.AsyncClient(verify=ctx)

    client = AsyncOpenAI(
        api_key=os.environ.get("MODEL_API_KEY") or os.environ.get("OPENAI_API_KEY", ""),
        base_url=model_config.baseUrl or os.environ.get("MODEL_BASE_URL"),
        http_client=http_client,
    )
    cls = (
        OpenAIChatCompletionsModel
        if model_config.provider == "compatible"
        or os.environ.get("MODEL_API") == "chat_completions"
        else OpenAIResponsesModel
    )
    return cls(model=model_config.id or "gpt-4o-mini", openai_client=client)


def _make_stage_model(model_config: ModelConfig, shared: dict[str, Any]):
    """Model for one workflow stage.

    A scripted model is a shared replay: one instance per workflow so the
    repair stage continues after the investigation's replies. A live client
    must be re-created per asyncio.run: its httpx client is bound to the
    closed loop otherwise.
    """
    if model_config.provider == "scripted":
        if "scripted" not in shared:
            shared["scripted"] = resolve_model(model_config)
        return shared["scripted"]
    return resolve_model(model_config)


def _github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_PAT", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def find_issue_by_key(github: GithubConfig, key: str) -> dict[str, Any] | None:
    api_base = (github.apiBase or "https://api.github.com").rstrip("/")
    url = f"{api_base}/repos/{github.repository}/issues?state=open&per_page=100"
    resp = httpx.get(url, headers=_github_headers(), timeout=30)
    if resp.status_code >= 400:
        return None
    for issue in resp.json():
        if issue.get("pull_request"):
            continue
        if f"`{key}`" in (issue.get("body") or ""):
            return issue
    return None


def publish_issue(github: GithubConfig, key: str, title: str, body: str) -> dict[str, Any]:
    if (
        "/" not in github.repository
        or github.repository.lower() == "hexlet-components/incident-lab"
    ):
        return {"error": "GITHUB_TARGET_DENIED"}
    api_base = (github.apiBase or "https://api.github.com").rstrip("/")
    existing = find_issue_by_key(github, key)
    if existing is not None:
        return {"issueUrl": existing.get("html_url", ""), "issueNumber": existing.get("number")}
    url = f"{api_base}/repos/{github.repository}/issues"
    resp = httpx.post(
        url, headers=_github_headers(), json={"title": title, "body": body}, timeout=30
    )
    if resp.status_code in (401, 403, 404):
        return {"error": "GITHUB_TARGET_DENIED", "detail": resp.text}
    if resp.status_code >= 400:
        # The write may have succeeded before the response was lost: check the
        # actual service state before failing the run.
        recovered = find_issue_by_key(github, key)
        if recovered is not None:
            return {
                "issueUrl": recovered.get("html_url", ""),
                "issueNumber": recovered.get("number"),
                "recovered": True,
            }
        return {"error": "GITHUB_ERROR", "detail": resp.text}
    data = resp.json()
    return {
        "issueUrl": data.get("html_url", ""),
        "issueNumber": data.get("number"),
    }


def run_workflow(
    repository: Repository,
    event: SdkEvent,
    model: ModelConfig,
    config: dict[str, Any] | None = None,
    github: GithubConfig | None = None,
    phase: str = "repair",
    statePath: str | None = None,
    dryRun: bool = False,
) -> dict[str, Any]:
    from .agent import run_investigation
    from .publish import fetch_ci_status
    from .state import StateInputMismatch, check_identity, load_state, save_state
    from .workspace import Workspace, WorkspaceError

    if phase == "ci":
        if not statePath:
            return {"error": "STATE_PR_REQUIRED"}
        state_path = Path(statePath)
        try:
            state = load_state(state_path)
            check_identity(
                state,
                github.repository if github else None,
                incident_key(event),
                event.release,
            )
        except StateInputMismatch:
            return {"error": "STATE_INPUT_MISMATCH"}
        publication = (state or {}).get("publication") or {}
        commit_sha = publication.get("commitSha")
        if not commit_sha:
            return {"error": "STATE_PR_REQUIRED"}
        ci = fetch_ci_status(github, commit_sha)
        publication = {**publication, **ci}
        stop = {"success": "PR_OPENED", "failure": "CI_FAILED"}.get(ci["ciStatus"], "CI_PENDING")
        save_state(
            state_path,
            {
                "repository": github.repository if github else None,
                "ref": event.release,
                "incidentKey": incident_key(event),
                "release": event.release,
                "phase": "ci",
                "publication": publication,
            },
        )
        return {
            "mode": "mock" if model.provider == "scripted" else "live",
            "incidentKey": incident_key(event),
            "publication": publication,
            "stop": stop,
        }

    cfg = Config.model_validate(config or {})
    var_dir = Path("var")
    try:
        workspace = Workspace.from_repository(repository, event, var_dir)
    except WorkspaceError as exc:
        if exc.code == "SOURCE_REF_MISMATCH":
            # Contract: the run answer stays a normal result; the code goes to stop.
            return {
                "mode": "mock" if model.provider == "scripted" else "live",
                "incidentKey": incident_key(event),
                "stop": "SOURCE_REF_MISMATCH",
                "detail": exc.detail,
            }
        return {"error": exc.code, "detail": exc.detail}

    key = incident_key(event)

    state_path = Path(statePath) if statePath else None
    state = None
    if state_path is not None:
        try:
            state = load_state(state_path)
            check_identity(state, github.repository if github else None, key, event.release)
        except StateInputMismatch:
            return {"error": "STATE_INPUT_MISMATCH"}

    try:
        stage_models: dict[str, Any] = {}
        investigation = asyncio.run(
            run_investigation(
                event, str(workspace.root), cfg, _make_stage_model(model, stage_models)
            )
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": "INVESTIGATION_FAILED", "detail": str(exc)}

    result: dict[str, Any] = {
        "mode": "mock" if model.provider == "scripted" else "live",
        "incidentKey": key,
        "baseSha": workspace.base_sha,
        "investigation": investigation,
    }

    def base_tests() -> list[str]:
        from .agent import existing_test_paths

        return existing_test_paths(str(workspace.root))

    def persist(stage: str, publication: dict | None = None) -> None:
        if state_path is None or dryRun:
            return
        save_state(
            state_path,
            {
                "repository": github.repository if github else repository.url,
                "ref": repository.ref or workspace.base_sha,
                "incidentKey": key,
                "release": event.release,
                "phase": stage,
                "publication": publication or (state or {}).get("publication"),
            },
        )

    if phase == "investigate":
        report = investigation.get("report") or {}
        if investigation.get("validationErrors"):
            result["stop"] = investigation["validationErrors"][-1]
            return result
        if report.get("decision") == "needs_context":
            result["stop"] = "NEEDS_CONTEXT"
            persist("investigate")
            return result
        if dryRun:
            result["stop"] = "DRY_RUN"
            return result
        if github is None:
            result["stop"] = "INVESTIGATED"
            persist("investigate")
            return result
        title = report.get("title") or f"Incident {key}"
        facts = report.get("facts") or []
        body_lines = [f"Incident key: `{key}`", "", "## Facts"]
        for fact in facts:
            body_lines.append(f"- {fact.get('claim')} ({', '.join(fact.get('refs', []))})")
        result["publication"] = publish_issue(github, key, title, "\n".join(body_lines))
        result["stop"] = (
            result["publication"]["error"] if "error" in result["publication"] else "ISSUE_OPENED"
        )
        persist("investigate", result.get("publication"))
        return result

    # phase == "repair": investigation evidence is kept, the agent may write files
    from .regression import check_regression
    from .verification import VerificationError, verify_app

    base = set(base_tests())
    known_evidence = [
        item
        for item in (investigation.get("evidence") or [])
        if isinstance(item, dict) and item.get("id")
    ]
    from .models import Evidence as EvidenceModel

    known = [EvidenceModel.model_validate(item) for item in known_evidence]

    # Baseline: reproduce the original defect before any change (step 2 of the
    # full flow) and check that the application's own tests pass (step 4).
    try:
        workspace.install_dependencies()
    except WorkspaceError as exc:
        return {"error": exc.code, "detail": exc.detail}
    try:
        result["baseline"] = verify_app(workspace, event.tags.route or "")
    except VerificationError as exc:
        return {"error": exc.code, "detail": exc.detail}
    base_code, base_output = workspace.run_app_command(["make", "test"], timeout_s=300)
    result["baselineChecks"] = {"passed": base_code == 0, "output": base_output[-2000:]}
    if not result["baselineChecks"]["passed"]:
        result["stop"] = "BASE_CHECKS_FAILED"
        result["repair"] = {"attempts": []}
        return result

    # The issue is opened before the repair: every later stop keeps it visible
    # in result.publication (prUrl stays undefined until the PR exists).
    # dryRun publishes nothing: publication stays absent in the result.
    if github is not None and not dryRun:
        report = investigation.get("report") or {}
        title = report.get("title") or f"Incident {key}"
        facts = report.get("facts") or []
        body_lines = [f"Incident key: `{key}`", "", "## Facts"]
        for fact in facts:
            body_lines.append(f"- {fact.get('claim')} ({', '.join(fact.get('refs', []))})")
        issue = publish_issue(github, key, title, "\n".join(body_lines))
        result["publication"] = issue
        persist("repair", issue)
        if "error" in issue:
            result["stop"] = issue["error"]
            result["repair"] = {"attempts": []}
            return result

    repair_attempts: list[dict[str, Any]] = []
    result["repair"] = {"attempts": repair_attempts}
    max_attempts = 3
    feedback: str | None = None

    while len(repair_attempts) < max_attempts:
        try:
            repair = asyncio.run(
                run_investigation(
                    event,
                    str(workspace.root),
                    cfg,
                    _make_stage_model(model, stage_models),
                    writable=True,
                    initial_message=feedback,
                    known_evidence=known,
                    protected_tests=base,
                )
            )
        except Exception as exc:  # noqa: BLE001
            return {"error": "REPAIR_FAILED", "detail": str(exc)}
        repair_attempts.append(repair)

        changed = workspace.changed_from_original()
        # Contract: the run carries changedFiles (path -> content) and the
        # patch; the grader and tests read them from the saved run.
        result["changedFiles"] = changed
        result["patch"] = workspace.diff_from_original()
        new_tests = [
            p
            for p in changed
            if p.startswith("tests/")
            and p not in base
            and p.endswith((".ts", ".js", ".mjs", ".cjs"))
        ]
        if not new_tests:
            result["stop"] = "REGRESSION_TEST_REQUIRED"
            result["repair"]["attempts"] = repair_attempts
            return result

        # Commit the candidate first: check_regression restores src/public to
        # HEAD, and the commit keeps the patch through that restore.
        result["localCommitSha"] = workspace.commit_candidate(
            f"fix: {key}", [p for p in changed if p not in base]
        )

        result["regression"] = check_regression(workspace, new_tests)
        if not result["regression"]["failedOnBase"]:
            result["stop"] = "REGRESSION_NOT_REPRODUCED"
            result["repair"]["attempts"] = repair_attempts
            return result

        code, output = workspace.run_app_command(["make", "test"], timeout_s=300)
        if code == 0:
            code, lint_output = workspace.run_app_command(["make", "lint"], timeout_s=300)
            output = f"{output}\n{lint_output}"
        result["checks"] = {"passed": code == 0, "output": output[-6000:]}
        if code != 0:
            if len(repair_attempts) >= max_attempts:
                result["stop"] = "CHECKS_FAILED"
                result["repair"]["attempts"] = repair_attempts
                return result
            feedback = (
                "Your change did not pass the candidate checks. "
                f"make test / make lint failed with output:\n{output[-4000:]}\n"
                "Fix the code with write_file (formatting must satisfy oxfmt), "
                "then the workflow will re-run the checks."
            )
            continue

        try:
            verification = verify_app(workspace, event.tags.route or "")
        except VerificationError as exc:
            result["verification"] = {
                "error": exc.code,
                "detail": exc.detail,
            }
            result["stop"] = exc.code if exc.code == "UNSUPPORTED_ROUTE" else "VERIFICATION_FAILED"
            result["repair"]["attempts"] = repair_attempts
            return result
        result["verification"] = verification
        if verification["passed"]:
            if dryRun:
                result["stop"] = "DRY_RUN"
                result["repair"]["attempts"] = repair_attempts
                return result
            if github is None:
                result["stop"] = "VERIFIED_LOCAL"
                result["repair"]["attempts"] = repair_attempts
                return result
            return _publish_and_ci(
                result,
                github,
                workspace,
                event,
                key,
                investigation,
                repair_attempts,
                state_path,
                state,
                persist,
            )
        if len(repair_attempts) >= max_attempts:
            result["stop"] = "VERIFICATION_FAILED"
            result["repair"]["attempts"] = repair_attempts
            return result
        failed_checks = [c for c in verification["checks"] if not c["passed"]]
        feedback = (
            "The independent scenario check failed on the candidate: "
            + json.dumps(failed_checks, ensure_ascii=False)
            + "\nFix the code with write_file so all target and control requests pass, "
            "then the workflow will re-run the checks."
        )

    result["stop"] = "CHECKS_FAILED"
    result["repair"]["attempts"] = repair_attempts
    return result


def _publish_and_ci(
    result: dict[str, Any],
    github: GithubConfig,
    workspace: Any,
    event: SdkEvent,
    key: str,
    investigation: dict[str, Any],
    repair_attempts: list[dict[str, Any]],
    state_path: Path | None,
    state: dict[str, Any] | None,
    persist,
) -> dict[str, Any]:
    """Publish the verified tree to GitHub and collect the CI result."""
    from .publish import publish_fix, verified_tree_sha, local_commit_sha, wait_for_ci

    # Issue must exist before the PR body references it: reuse the investigation
    # issue or create one now (find-first keeps repeats idempotent).
    report = investigation.get("report") or {}
    issue = result.get("publication") or {}
    if not issue.get("issueNumber"):
        title = report.get("title") or f"Incident {key}"
        facts = report.get("facts") or []
        body_lines = [f"Incident key: `{key}`", "", "## Facts"]
        for fact in facts:
            body_lines.append(f"- {fact.get('claim')} ({', '.join(fact.get('refs', []))})")
        issue = publish_issue(github, key, title, "\n".join(body_lines))
        if "error" in issue:
            result["stop"] = issue["error"]
            result["repair"] = {"attempts": repair_attempts}
            result["publication"] = issue
            return result
        result["publication"] = issue
        persist("repair", issue)

    from .publish import PublishError

    branch = f"fix/{key[:12]}"
    try:
        publication = publish_fix(
            github=github,
            workspace=workspace,
            branch=branch,
            issue_number=int(issue["issueNumber"]),
            title=f"Fix {key}",
            reason=report.get("action") or "Fixes the investigated incident.",
            behavior="See the diff: the failing scenario now returns correct results.",
            regression="The new regression test in tests/ fails on the base revision "
            "and passes on the candidate.",
            checks="make test, make lint and the independent scenario check pass "
            "on the verified local commit.",
            base_sha=result["baseSha"],
            tree_sha=verified_tree_sha(workspace),
            local_commit_sha=local_commit_sha(workspace),
        )
    except PublishError as exc:
        result["stop"] = exc.code
        result["repair"] = {"attempts": repair_attempts}
        # Keep the issue fields; the publish error lands in detail only.
        result["publication"] = {
            **issue,
            "error": exc.code,
            "detail": exc.detail,
        }
        persist("repair", result["publication"])
        return result
    result["publication"] = {**issue, **publication}
    result["treeSha"] = publication["treeSha"]
    result["commitSha"] = publication["commitSha"]
    persist("repair", result["publication"])

    commit_sha = publication["commitSha"]
    ci = wait_for_ci(github, commit_sha, github.ciTimeoutMs)
    result["publication"]["ciStatus"] = ci["ciStatus"]
    result["publication"]["ciUrl"] = ci.get("ciUrl")
    if ci["ciStatus"] == "success":
        result["stop"] = "PR_OPENED"
    elif ci["ciStatus"] == "failure":
        result["stop"] = "CI_FAILED"
    else:
        result["stop"] = "CI_PENDING"
    persist("repair", result["publication"])
    return result
