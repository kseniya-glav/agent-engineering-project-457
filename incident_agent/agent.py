"""Investigation agent built on OpenAI Agents SDK."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from agents import (
    Agent,
    Runner,
    function_tool,
)
from pydantic import BaseModel, Field

from .models import (
    MAX_FILE_BYTES,
    PROTECTED_PATHS,
    READABLE_FILES,
    READABLE_ROOTS,
    WRITABLE_ROOTS,
    Config,
    Evidence,
    SdkEvent,
    event_evidence,
    incident_key,
    is_readable_path,
)


class Fact(BaseModel):
    claim: str
    refs: list[str]


class Hypothesis(BaseModel):
    claim: str
    refs: list[str]
    check: str


class Report(BaseModel):
    incidentKey: str
    title: str
    facts: list[Fact]
    hypotheses: list[Hypothesis]
    questions: list[str]
    action: str
    decision: str = "repair"


class InvestigationResult(BaseModel):
    report: Report | None = None
    validationErrors: list[str] = Field(default_factory=list)


class Trace:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.tool_calls = 0
        self.tool_attempts = 0
        self.budget_exceeded = False
        self.evidence: list[Evidence] = []

    def add(self, name: str, args: dict, result: Any) -> None:
        self.items.append({"name": name, "args": args, "result": result})
        self.tool_attempts += 1


def source_evidence_id(path: str, from_line: int, to_line: int, lines: list[str]) -> str:
    digest = hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()[:12]
    return f"source:{path}:{from_line}-{to_line}:{digest}"


def build_investigator(
    event: SdkEvent,
    workspace_root: str,
    config: Config,
    trace: Trace,
    writable: bool = False,
    known_evidence: list[Evidence] | None = None,
    protected_tests: set[str] | None = None,
) -> tuple[Agent, list[Evidence]]:
    # evidence holds only what successful tool calls returned this stage;
    # known_evidence from the investigation stays available to repair steps.
    evidence_store: list[Evidence] = []
    if known_evidence:
        for item in known_evidence:
            if all(existing.id != item.id for existing in evidence_store):
                evidence_store.append(item)
    protected = protected_tests or set()
    max_output = config.outputBytes

    @function_tool
    def read_event() -> str:
        """Read the selected application error event with its tags and stacktrace."""
        if trace.tool_attempts >= config.maxToolCalls:
            trace.budget_exceeded = True
            result = {"ok": False, "error": "TOOL_BUDGET"}
            trace.add("read_event", {}, result)
            return json.dumps(result)
        ev = event_evidence(event)
        if all(existing.id != ev.id for existing in evidence_store):
            evidence_store.append(ev)
        result = {
            "ok": True,
            "data": event.model_dump(),
            "evidence": [ev.model_dump()],
        }
        encoded = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        if encoded > max_output:
            # Oversized answers are withheld entirely: no evidence from them.
            evidence_store[:] = [e for e in evidence_store if e.id != ev.id]
            result = {
                "ok": False,
                "error": "OUTPUT_LIMIT: request a narrower range",
                "truncated": True,
            }
        trace.add("read_event", {}, result)
        return json.dumps(result, ensure_ascii=False)

    @function_tool
    def read_file(path: str, from_line: int = 1, to_line: int = 80) -> str:
        """Read a file range from the application copy. Lines are 1-based, both inclusive."""
        if trace.tool_attempts >= config.maxToolCalls:
            trace.budget_exceeded = True
            result = {"ok": False, "error": "TOOL_BUDGET"}
            trace.add("read_file", {"path": path, "from": from_line, "to": to_line}, result)
            return json.dumps(result)
        if not is_readable_path(path):
            result: dict[str, Any] = {"ok": False, "error": "PATH_DENIED"}
            trace.add("read_file", {"path": path, "from": from_line, "to": to_line}, result)
            return json.dumps(result)
        if to_line - from_line >= 80:
            result = {"ok": False, "error": "LINE_LIMIT"}
            trace.add("read_file", {"path": path, "from": from_line, "to": to_line}, result)
            return json.dumps(result)
        from .workspace import Workspace, WorkspaceError

        ws = Workspace.__new__(Workspace)
        ws.root = __import__("pathlib").Path(workspace_root)
        try:
            lines = ws.read_file(path, from_line, to_line)
        except WorkspaceError as exc:
            result = {"ok": False, "error": exc.code}
            trace.add("read_file", {"path": path, "from": from_line, "to": to_line}, result)
            return json.dumps(result)
        if not lines:
            lines = ["(empty)"]
        payload = {"ok": True, "data": {"path": path, "from": from_line, "lines": lines}}
        encoded = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        if encoded > max_output:
            result = {
                "ok": False,
                "error": "OUTPUT_LIMIT: request a narrower range",
                "truncated": True,
            }
            trace.add("read_file", {"path": path, "from": from_line, "to": to_line}, result)
            return json.dumps(result)
        ev = Evidence(
            id=source_evidence_id(path, from_line, to_line, lines),
            kind="source",
            value={"path": path, "from": from_line, "lines": lines},
        )
        if all(existing.id != ev.id for existing in evidence_store):
            evidence_store.append(ev)
        result = {"ok": True, "data": ev.value, "evidence": [ev.model_dump()]}
        trace.add("read_file", {"path": path, "from": from_line, "to": to_line}, result)
        return json.dumps(result, ensure_ascii=False)

    @function_tool
    def list_files() -> str:
        """List readable application files (sorted paths). No evidence is produced."""
        if trace.tool_attempts >= config.maxToolCalls:
            trace.budget_exceeded = True
            result: dict[str, Any] = {"ok": False, "error": "TOOL_BUDGET"}
            trace.add("list_files", {}, result)
            return json.dumps(result)
        from pathlib import Path

        root = Path(workspace_root)
        paths: list[str] = []
        for name in READABLE_FILES:
            if (root / name).is_file():
                paths.append(name)
        for subdir in READABLE_ROOTS:
            base = root / subdir
            if not base.is_dir():
                continue
            for item in base.rglob("*"):
                if item.is_file() and not item.is_symlink():
                    paths.append(item.relative_to(root).as_posix())
        result = {"ok": True, "data": sorted(paths)}
        encoded = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        if encoded > max_output:
            result = {
                "ok": False,
                "error": "OUTPUT_LIMIT: request a narrower range",
                "truncated": True,
            }
        trace.add("list_files", {}, result)
        return json.dumps(result, ensure_ascii=False)

    @function_tool
    def write_file(path: str, content: str) -> str:
        """Write full file content inside src/, public/ or tests/. Existing tests, telemetry and Git/CI files are denied."""
        if trace.tool_attempts >= config.maxToolCalls:
            trace.budget_exceeded = True
            result: dict[str, Any] = {"ok": False, "error": "TOOL_BUDGET"}
            trace.add("write_file", {"path": path}, result)
            return json.dumps(result)
        if not writable:
            result = {"ok": False, "error": "TOOL_DENIED"}
            trace.add("write_file", {"path": path}, result)
            return json.dumps(result)
        from pathlib import PurePosixPath

        parts = PurePosixPath(path).parts
        if (
            not parts
            or parts[0] not in WRITABLE_ROOTS
            or ".." in parts
            or path.startswith("/")
            or path in PROTECTED_PATHS
            or (parts[0] == "tests" and path in protected)
            or path.endswith(".yml")
            or path.endswith(".yaml")
        ):
            result = {"ok": False, "error": "PATH_DENIED"}
            trace.add("write_file", {"path": path}, result)
            return json.dumps(result)
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            result = {"ok": False, "error": "PATH_DENIED"}
            trace.add("write_file", {"path": path}, result)
            return json.dumps(result)
        from pathlib import Path

        target = Path(workspace_root) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        result = {"ok": True, "data": {"written": path}}
        trace.add("write_file", {"path": path}, result)
        return json.dumps(result, ensure_ascii=False)

    @function_tool
    def run_checks() -> str:
        """Run application tests and linter (make test, make lint) in the working copy."""
        if trace.tool_attempts >= config.maxToolCalls:
            trace.budget_exceeded = True
            result: dict[str, Any] = {"ok": False, "error": "TOOL_BUDGET"}
            trace.add("run_checks", {}, result)
            return json.dumps(result)
        if not writable:
            result = {"ok": False, "error": "TOOL_DENIED"}
            trace.add("run_checks", {}, result)
            return json.dumps(result)
        from .workspace import Workspace, WorkspaceError

        ws = Workspace.__new__(Workspace)
        ws.root = __import__("pathlib").Path(workspace_root)
        try:
            code, output = ws.run_app_command(["make", "test"], timeout_s=300)
            if code == 0:
                code, lint_output = ws.run_app_command(["make", "lint"], timeout_s=300)
                output = output + "\n" + lint_output
        except WorkspaceError as exc:
            result = {"ok": False, "error": exc.code}
            trace.add("run_checks", {}, result)
            return json.dumps(result)
        except FileNotFoundError:
            result = {"ok": False, "error": "APPLICATION_SETUP_FAILED"}
            trace.add("run_checks", {}, result)
            return json.dumps(result)
        result = {"ok": True, "data": {"passed": code == 0, "output": output[-6000:]}}
        trace.add("run_checks", {}, result)
        return json.dumps(result, ensure_ascii=False)

    @function_tool
    def verify_app_tool() -> str:
        """Run the independent user-scenario check: fresh server with clean data, control and target requests for the investigated route."""
        if trace.tool_attempts >= config.maxToolCalls:
            trace.budget_exceeded = True
            result: dict[str, Any] = {"ok": False, "error": "TOOL_BUDGET"}
            trace.add("verify_app", {}, result)
            return json.dumps(result)
        if not writable:
            result = {"ok": False, "error": "TOOL_DENIED"}
            trace.add("verify_app", {}, result)
            return json.dumps(result)
        from .verification import VerificationError, verify_app
        from .workspace import Workspace

        ws = Workspace.__new__(Workspace)
        ws.root = __import__("pathlib").Path(workspace_root)
        try:
            verification = verify_app(ws, event.tags.route or "")
        except VerificationError as exc:
            code = (
                exc.code
                if exc.code in ("UNSUPPORTED_ROUTE", "VERIFICATION_FAILED")
                else "VERIFICATION_FAILED"
            )
            result: dict[str, Any] = {"ok": False, "error": code, "detail": exc.detail}
            trace.add("verify_app", {}, result)
            return json.dumps(result)
        ev = Evidence(
            id=f"verification:{verification['runId']}", kind="verification", value=verification
        )
        if all(existing.id != ev.id for existing in evidence_store):
            evidence_store.append(ev)
        result = {
            "ok": True,
            "data": verification,
            "evidence": [ev.model_dump()],
        }
        trace.add("verify_app", {}, result)
        return json.dumps(result, ensure_ascii=False)

    instructions = (
        "You investigate one application error. "
        "First call read_event, then read the source files mentioned in the stacktrace "
        "with read_file. Use list_files to discover other application files if the "
        "caller code is needed. Finally answer with the investigation report.\n"
        f"The incident key is fixed: {incident_key(event)}. Use it in the report.\n"
        "Every fact must reference evidence ids you actually received: the event id as "
        f"event:{event.event_id} and source ids like source:PATH:FROM-TO:HASH returned by tools.\n"
        "Report fields: incidentKey, title (<=200 chars), facts [{claim, refs}], "
        "hypotheses [{claim, refs, check}], questions, action, decision=repair.\n"
        "If the provided material is not enough to explain the cause, set decision to "
        "needs_context and list what is missing in questions."
    )
    if writable:
        instructions += (
            "\nYou also write a regression test that reproduces the defect on the base "
            "version: create a new Vitest test in tests/ with write_file. The test must "
            "check the actual behavior (content of the result), not just HTTP 200. Connect "
            "the client URL building with the server request handling when relevant."
            "\nWhen retrying after failed checks, fix the code or the test with write_file, "
            "then ask for checks again via run_checks or verify_app. Code you write must "
            "already satisfy the app formatter (oxfmt style), otherwise make lint fails. "
            "Existing tests outside your own new test file must stay unchanged."
        )
    if config.system:
        instructions = f"{config.system}\n\n{instructions}"

    tools: list[Any] = [read_event, read_file, list_files, write_file, run_checks, verify_app_tool]

    agent = Agent(
        name="incident-investigator",
        instructions=instructions,
        tools=tools,
        output_type=Report,
    )
    return agent, evidence_store


def existing_test_paths(workspace_root: str) -> list[str]:
    from pathlib import Path

    tests_dir = Path(workspace_root) / "tests"
    if not tests_dir.is_dir():
        return []
    return [p.relative_to(workspace_root).as_posix() for p in tests_dir.rglob("*") if p.is_file()]


def validate_report(
    report: Report | None,
    known_evidence: list[Evidence],
    expected_key: str,
    require_source: bool = True,
) -> list[str]:
    known_ids = {e.id for e in known_evidence}
    if report is None:
        return ["EMPTY_MODEL_REPLY"]
    if (
        not report.incidentKey
        or not report.title
        or len(report.title) > 200
        or report.decision not in ("repair", "needs_context")
        or not report.facts
        or not report.hypotheses
    ):
        return ["INVALID_REPORT"]
    refs = [r for f in report.facts for r in f.refs]
    refs += [r for h in report.hypotheses for r in h.refs]
    if any(not f.claim or not f.refs for f in report.facts):
        return ["UNKNOWN_EVIDENCE"]
    if any(not h.claim or not h.refs for h in report.hypotheses):
        return ["UNKNOWN_EVIDENCE"]
    if any(r not in known_ids for r in refs):
        return ["UNKNOWN_EVIDENCE"]
    if report.incidentKey != expected_key:
        return ["INVALID_REPORT"]
    if not any(f.refs for f in report.facts if any(r.startswith("event:") for r in f.refs)):
        return ["EVENT_EVIDENCE_REQUIRED"]
    if require_source:
        # The stage must have actually read at least one source (successful
        # read_file evidence), not merely cite one.
        source_ids = [e.id for e in known_evidence if e.kind == "source"]
        if not source_ids:
            return ["SOURCE_EVIDENCE_REQUIRED"]
    return []


async def run_investigation(
    event: SdkEvent,
    workspace_root: str,
    config: Config,
    model: Any = None,
    writable: bool = False,
    initial_message: str | None = None,
    known_evidence: list[Evidence] | None = None,
    protected_tests: set[str] | None = None,
) -> dict:
    trace = Trace()
    agent, evidence_store = build_investigator(
        event, workspace_root, config, trace, writable, known_evidence, protected_tests
    )
    if model is not None:
        agent = agent.clone(model=model)
    from agents import RunConfig

    run_config = RunConfig(tracing_disabled=True)
    key = incident_key(event)
    report: Report | None = None
    validation_errors: list[str] = []
    model_calls = 0
    stop = "COMPLETE"
    prompt = initial_message or "Investigate the error and produce the report."
    # A rejected final report goes back to the model with the reason code and
    # the available evidence ids; every rejection is recorded in
    # validationErrors, one retry, then the stage ends with the last code.
    retries_left = 1
    while True:
        try:
            result = await Runner.run(
                agent,
                input=prompt,
                run_config=run_config,
                max_turns=config.maxTurns,
            )
            model_calls += 1
            report = result.final_output
        except Exception as exc:  # noqa: BLE001 — SDK errors surface as stop reasons
            if "EMPTY_MODEL_REPLY" in str(exc):
                stop = "EMPTY_MODEL_REPLY"
            elif "Max turns" in str(exc) or "max turns" in str(exc):
                # The tool budget may be exhausted at the same turn: the tool
                # denial result is recorded, so prefer TOOL_BUDGET then.
                stop = "TOOL_BUDGET" if trace.budget_exceeded else "TURN_BUDGET"
            elif model_calls >= config.maxModelCalls:
                stop = "MODEL_BUDGET"
            else:
                stop = f"MODEL_ERROR: {exc}"
            break
        if trace.budget_exceeded:
            stop = "TOOL_BUDGET"
            break
        if report is None or model_calls >= config.maxModelCalls:
            if report is None:
                stop = "EMPTY_MODEL_REPLY"
            else:
                stop = "MODEL_BUDGET"
            break
        errors = validate_report(report, evidence_store, key, require_source=not writable)
        if errors:
            validation_errors.extend(errors)
            report = None
        if not errors or retries_left == 0:
            break
        retries_left -= 1
        reason = errors[-1]
        available_ids = [e.id for e in evidence_store]
        prompt = (
            f"Your report was rejected with {reason}. "
            "Available evidence ids: " + ", ".join(available_ids) + ". "
            "Answer with a corrected report referencing only these ids."
        )
    return {
        "stop": stop,
        "report": report.model_dump() if report else None,
        "validationErrors": validation_errors,
        "evidence": [e.model_dump() for e in evidence_store],
        "trace": trace.items,
        "calls": trace.tool_attempts,
        "turns": model_calls,
        "inputTokens": None,
        "outputTokens": None,
        "incidentKey": key,
    }
