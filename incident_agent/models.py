"""Domain models shared by the HTTP adapter and the workflow."""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field

READABLE_ROOTS = ("src", "public", "tests")
READABLE_FILES = ("README.md", "Makefile", "package.json", "tsconfig.json")
WRITABLE_ROOTS = ("src", "public", "tests")
PROTECTED_PATHS = ("src/telemetry.ts",)
MAX_READ_LINES = 80
MAX_FILE_BYTES = 128_000
SUPPORTED_ROUTES = ("/api/search", "/api/cart", "/api/orders")


class Frame(BaseModel):
    filename: str | None = None
    function: str | None = None
    lineno: int | None = None
    in_app: bool | None = None


class ExceptionValue(BaseModel):
    type: str | None = None
    value: str | None = None
    stacktrace: dict[str, Any] | None = None


class Tags(BaseModel):
    route: str | None = None
    run_id: str | None = None
    request_id: str | None = None


class SdkEvent(BaseModel):
    event_id: str
    timestamp: float | str | None = None
    release: str | None = None
    environment: str | None = None
    tags: Tags = Field(default_factory=Tags)
    exception: dict[str, Any] | None = None
    breadcrumbs: list[Any] | None = None

    def exception_values(self) -> list[ExceptionValue]:
        if not self.exception:
            return []
        raw = self.exception.get("values") or []
        return [ExceptionValue.model_validate(item) for item in raw]


class Repository(BaseModel):
    url: str | None = None
    ref: str | None = None
    files: dict[str, str] | None = None


class ModelConfig(BaseModel):
    provider: Literal["openai", "compatible", "scripted"] = "openai"
    id: str | None = None
    baseUrl: str | None = None
    replies: list[dict[str, Any]] | None = None


class GithubConfig(BaseModel):
    repository: str
    base: str = "main"
    apiBase: str | None = None
    ciTimeoutMs: int = 300_000


class Config(BaseModel):
    maxTurns: int = 25
    maxToolCalls: int = 50
    maxModelCalls: int = 40
    timeoutMs: int = 600_000
    outputBytes: int = 26_000
    system: str | None = None


class Evidence(BaseModel):
    id: str
    kind: str
    value: Any


class Incident(BaseModel):
    key: str
    route: str
    type: str
    message: str
    events: list[SdkEvent]


def parse_timestamp(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    from datetime import datetime

    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def last_in_app_frame(event: SdkEvent) -> Frame | None:
    frames: list[Frame] = []
    for exc in event.exception_values():
        raw = (exc.stacktrace or {}).get("frames") or []
        frames.extend(Frame.model_validate(item) for item in raw)
    in_app = [f for f in frames if f.in_app]
    return in_app[-1] if in_app else None


def relative_src_path(filename: str | None) -> str:
    if not filename:
        return ""
    name = PurePosixPath(filename).name
    for root in READABLE_ROOTS:
        marker = f"/{root}/"
        if marker in filename:
            return root + "/" + filename.split(marker, 1)[1]
    return name


def incident_key(event: SdkEvent) -> str:
    exc = event.exception_values()[0] if event.exception_values() else None
    exc_type = exc.type if exc and exc.type else "Unknown"
    frame = last_in_app_frame(event)
    path = relative_src_path(frame.filename if frame else None)
    function = frame.function if frame else None
    route = event.tags.route or ""
    raw = "|".join([route, exc_type, path, function or ""])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def ingest_events(
    events_jsonl: str, filters: dict[str, str] | None = None
) -> tuple[list[Incident], list[dict]]:
    incidents: dict[str, Incident] = {}
    rejected: list[dict] = []
    seen_ids: set[str] = set()
    run_id = (filters or {}).get("runId")
    release = (filters or {}).get("release")
    for line_no, line in enumerate(events_jsonl.splitlines(), start=1):
        text = line.strip()
        if not text:
            continue
        try:
            event = SdkEvent.model_validate(json.loads(text))
        except Exception as exc:  # noqa: BLE001 — contract: broken lines go to rejected
            rejected.append({"line": line_no, "error": str(exc)})
            continue
        if run_id and event.tags.run_id != run_id:
            continue
        if release and event.release != release:
            continue
        if event.event_id in seen_ids:
            continue
        seen_ids.add(event.event_id)
        key = incident_key(event)
        values = event.exception_values()
        first = values[0] if values else None
        inc = incidents.get(key)
        if inc is None:
            inc = Incident(
                key=key,
                route=event.tags.route or "",
                type=first.type if first else "Unknown",
                message=first.value if first and first.value else "",
                events=[],
            )
            incidents[key] = inc
        inc.events.append(event)
    return list(incidents.values()), rejected


def event_evidence(event: SdkEvent) -> Evidence:
    return Evidence(id=f"event:{event.event_id}", kind="event", value=event.model_dump())


def is_readable_path(path: str) -> bool:
    if path in READABLE_FILES:
        return True
    parts = PurePosixPath(path).parts
    if not parts or parts[0] not in READABLE_ROOTS:
        return False
    return ".." not in parts and not path.startswith("/")


def is_writable_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if not parts or parts[0] not in WRITABLE_ROOTS:
        return False
    if path in PROTECTED_PATHS:
        return False
    return ".." not in parts and not path.startswith("/")
