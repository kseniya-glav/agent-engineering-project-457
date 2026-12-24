"""HTTP adapter implementing docs/contracts.md POST /check."""

from __future__ import annotations

import json
from typing import Any

import anyio
from fastapi import FastAPI, Request

from .models import (
    GithubConfig,
    ModelConfig,
    Repository,
    SdkEvent,
    ingest_events,
)
from .workflow import run_workflow

app = FastAPI()

MAX_BODY_BYTES = 4 * 1024 * 1024


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/check")
async def check(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return {"error": "INPUT_LIMIT"}
    try:
        payload: dict[str, Any] = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("body must be an object")
    except ValueError:
        return {"error": "UNKNOWN_OPERATION"}
    operation = payload.get("operation")
    try:
        if operation == "ingest":
            filters = payload.get("filters") or {}
            incidents, rejected = ingest_events(payload.get("events", ""), filters)
            return {"incidents": incidents, "rejected": rejected}
        if operation == "tools":
            return tools_operation(payload)
        if operation == "investigate":
            return await investigate_operation(payload)
        if operation == "publish_issue":
            return publish_issue_operation(payload)
        if operation == "run":
            input_data = payload.get("input") or {}
            return await anyio.to_thread.run_sync(
                lambda: run_workflow(
                    repository=Repository.model_validate(input_data["repository"]),
                    event=SdkEvent.model_validate(input_data["event"]),
                    model=ModelConfig.model_validate(input_data.get("model") or {}),
                    config=input_data.get("config") or {},
                    github=GithubConfig.model_validate(input_data["github"])
                    if input_data.get("github")
                    else None,
                    phase=input_data.get("phase") or "repair",
                    statePath=input_data.get("statePath"),
                    dryRun=bool(input_data.get("dryRun")),
                )
            )
        if operation == "grade":
            from .grading import grade_run

            return grade_run(payload.get("run") or {}, payload.get("label") or {})
        if operation == "suite":
            from .evals import suite_operation

            return await anyio.to_thread.run_sync(lambda: suite_operation(payload))
        if operation == "compare":
            from .evals import compare_operation

            return compare_operation(payload)
        if operation == "calibrate":
            from .evals import calibrate_operation

            return calibrate_operation(payload)
        if operation == "judge":
            from .evals import judge_operation

            return judge_operation(payload)
    except Exception as exc:  # noqa: BLE001 — contract: errors are strings in response
        return {"error": str(exc) or "INTERNAL_ERROR"}
    return {"error": "UNKNOWN_OPERATION"}


def tools_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """Execute model calls against a real workspace copy; no model involved."""
    from .toolops import run_tool_calls

    repository = Repository.model_validate(payload["repository"])
    event = SdkEvent.model_validate(payload["event"])
    calls = payload.get("calls") or []
    writable = bool(payload.get("writable"))
    return run_tool_calls(repository, event, calls, writable=writable)


async def investigate_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """Run the read-only investigation loop with the real model."""

    from .agent import run_investigation
    from .workflow import resolve_model

    repository = Repository.model_validate(payload["repository"])
    event = SdkEvent.model_validate(payload["event"])
    model_config = ModelConfig.model_validate(payload.get("model") or {})
    config = payload.get("config") or {}

    from pathlib import Path

    from .workspace import Workspace, WorkspaceError

    cfg = _make_config(config)
    try:
        workspace = Workspace.from_repository(repository, event, Path("var"))
    except WorkspaceError as exc:
        return {"error": exc.code, "detail": exc.detail}
    model_instance = resolve_model(model_config)
    return await run_investigation(event, str(workspace.root), cfg, model_instance)


def publish_issue_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate the report and publish the GitHub issue."""
    from .agent import Report, validate_report
    from .workflow import publish_issue

    github = GithubConfig.model_validate(payload["github"])
    evidence_raw = payload.get("evidence") or []

    from .models import Evidence

    evidence = [Evidence.model_validate(item) for item in evidence_raw]
    report = Report.model_validate(payload["report"]) if payload.get("report") else None
    key = payload.get("incidentKey") or ""
    errors = validate_report(report, evidence, key)
    if errors:
        return {"error": errors[-1], "validationErrors": errors}
    data = report.model_dump()
    title = data["title"]
    facts = data.get("facts") or []
    body_lines = [f"Incident key: `{key}`", "", "## Facts"]
    for fact in facts:
        body_lines.append(f"- {fact.get('claim')} ({', '.join(fact.get('refs', []))})")
    result = publish_issue(github, key, title, "\n".join(body_lines))
    if "error" in result:
        return result
    return result


def _make_config(config: dict[str, Any]):
    from .models import Config

    return Config.model_validate(config or {})
