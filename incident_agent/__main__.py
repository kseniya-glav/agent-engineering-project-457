"""CLI: run the workflow from a JSON input file."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .workflow import run_workflow


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in {"run", "start"}:
        print(
            "usage: python -m incident_agent run INPUT.json [--phase investigate]", file=sys.stderr
        )
        return 2
    if sys.argv[1] == "start":
        import uvicorn

        from .http import app

        uvicorn.run(app, host="0.0.0.0", port=8080)
        return 0
    input_path = Path(sys.argv[2])
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    phase = "investigate" if "--phase" in sys.argv else payload.get("phase", "repair")
    if "--phase" in sys.argv:
        phase = sys.argv[sys.argv.index("--phase") + 1]
    state_path = None
    if "--state-path" in sys.argv:
        state_path = sys.argv[sys.argv.index("--state-path") + 1]
    from .models import (
        GithubConfig,
        ModelConfig,
        Repository,
        SdkEvent,
    )

    result = run_workflow(
        repository=Repository.model_validate(payload["repository"]),
        event=SdkEvent.model_validate(payload["event"]),
        model=ModelConfig.model_validate(payload.get("model") or {}),
        config=payload.get("config") or {},
        github=GithubConfig.model_validate(payload["github"]) if payload.get("github") else None,
        phase=phase,
        statePath=state_path,
        dryRun="--dry-run" in sys.argv,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
