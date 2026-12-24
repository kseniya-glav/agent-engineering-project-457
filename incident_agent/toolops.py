"""tools operation: execute model calls against a real workspace copy."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .agent import Trace, source_evidence_id
from .models import (
    MAX_FILE_BYTES,
    PROTECTED_PATHS,
    WRITABLE_ROOTS,
    Evidence,
    Repository,
    SdkEvent,
    event_evidence,
    is_readable_path,
)


def _read_file_lines(ws_root: Path, path: str, from_line: int, to_line: int) -> list[str]:
    from .workspace import Workspace

    ws = Workspace.__new__(Workspace)
    ws.root = ws_root
    return ws.read_file(path, from_line, to_line)


def run_tool_calls(
    repository: Repository,
    event: SdkEvent,
    calls: list[dict[str, Any]],
    writable: bool = False,
) -> dict[str, Any]:
    from .workspace import Workspace, WorkspaceError

    from pathlib import Path

    try:
        workspace = Workspace.from_repository(repository, event, Path("var"))
    except WorkspaceError as exc:
        return {"error": exc.code, "detail": exc.detail}
    root = workspace.root
    results: list[dict[str, Any]] = []
    evidence: list[Evidence] = []
    protected: set[str] = set()
    for call in calls:
        name = call.get("name") or ""
        args = call.get("arguments") or {}
        result = _execute_call(name, args, root, event, writable, protected)
        results.append(result)
        for ev in result.get("evidence") or []:
            e = Evidence.model_validate(ev)
            if all(existing.id != e.id for existing in evidence):
                evidence.append(e)
    return {
        "results": results,
        "changedFiles": workspace.changed_from_original(),
        "baseSha": workspace.base_sha,
        "evidence": [e.model_dump() for e in evidence],
    }


def _execute_call(
    name: str,
    args: dict[str, Any],
    root: Path,
    event: SdkEvent,
    writable: bool,
    protected: set[str],
) -> dict[str, Any]:
    trace = Trace()
    if name == "read_event":
        result = {
            "ok": True,
            "data": event.model_dump(),
            "evidence": [event_evidence(event).model_dump()],
        }
        trace.add("read_event", {}, result)
        return result

    if name == "list_files":
        from .models import READABLE_FILES, READABLE_ROOTS

        paths: list[str] = []
        for fname in READABLE_FILES:
            if (root / fname).is_file():
                paths.append(fname)
        for subdir in READABLE_ROOTS:
            base = root / subdir
            if not base.is_dir():
                continue
            for item in base.rglob("*"):
                if item.is_file() and not item.is_symlink():
                    paths.append(item.relative_to(root).as_posix())
        result = {"ok": True, "data": sorted(paths)}
        trace.add("list_files", {}, result)
        return result

    if name == "read_file":
        path = args.get("path", "")
        from_line = int(args.get("from", 1))
        to_line = int(args.get("to", 80))
        if not is_readable_path(path):
            return {"ok": False, "error": "PATH_DENIED"}
        if to_line - from_line >= 80:
            return {"ok": False, "error": "LINE_LIMIT"}
        try:
            lines = _read_file_lines(root, path, from_line, to_line)
        except Exception:  # noqa: BLE001 — tool failure is a result, not an error
            return {"ok": False, "error": "PATH_DENIED"}
        if not lines:
            lines = ["(empty)"]
        ev = Evidence(
            id=source_evidence_id(path, from_line, to_line, lines),
            kind="source",
            value={"path": path, "from": from_line, "lines": lines},
        )
        return {"ok": True, "data": ev.value, "evidence": [ev.model_dump()]}

    if name == "write_file":
        path = args.get("path", "")
        content = args.get("content", "")
        if _write_denied(path, protected):
            return {"ok": False, "error": "PATH_DENIED"}
        if not writable:
            return {"ok": False, "error": "TOOL_DENIED"}
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            return {"ok": False, "error": "FILE_LIMIT"}
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "data": {"written": path}}

    if name == "run_checks":
        if not writable:
            return {"ok": False, "error": "TOOL_DENIED"}
        from .workspace import Workspace

        ws = Workspace.__new__(Workspace)
        ws.root = root
        code, output = ws.run_app_command(["make", "test"], timeout_s=300)
        if code == 0:
            code, lint_output = ws.run_app_command(["make", "lint"], timeout_s=300)
            output = f"{output}\n{lint_output}"
        return {"ok": True, "data": {"passed": code == 0, "output": output[-6000:]}}

    if name == "verify_app":
        if not writable:
            return {"ok": False, "error": "TOOL_DENIED"}
        from .verification import VerificationError, verify_app
        from .workspace import Workspace

        ws = Workspace.__new__(Workspace)
        ws.root = root
        try:
            verification = verify_app(ws, event.tags.route or "")
        except VerificationError as exc:
            code = (
                exc.code
                if exc.code in ("UNSUPPORTED_ROUTE", "VERIFICATION_FAILED")
                else "VERIFICATION_FAILED"
            )
            return {"ok": False, "error": code, "detail": exc.detail}
        ev = Evidence(
            id=f"verification:{verification['runId']}", kind="verification", value=verification
        )
        return {"ok": True, "data": verification, "evidence": [ev.model_dump()]}

    return {"ok": False, "error": "TOOL_DENIED"}


def _write_denied(path: str, protected: set[str]) -> bool:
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
        return True
    if Path(path).name.startswith(".env") or ".git" in Path(path).parts:
        return True
    return False
