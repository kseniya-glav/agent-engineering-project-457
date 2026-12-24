"""CLI: run the workflow and the eval operations from JSON input files."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def _load_json(text: str) -> dict:
    return json.loads(text)


def _run_cli(argv: list[str]) -> int:
    input_path = Path(argv[2])
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    phase = payload.get("phase", "repair")
    if "--phase" in argv:
        phase = argv[argv.index("--phase") + 1]
    state_path = None
    if "--state-path" in argv:
        state_path = argv[argv.index("--state-path") + 1]
    from .models import GithubConfig, ModelConfig, Repository, SdkEvent
    from .workflow import run_workflow

    result = run_workflow(
        repository=Repository.model_validate(payload["repository"]),
        event=SdkEvent.model_validate(payload["event"]),
        model=ModelConfig.model_validate(payload.get("model") or {}),
        config=payload.get("config") or {},
        github=GithubConfig.model_validate(payload["github"]) if payload.get("github") else None,
        phase=phase,
        statePath=state_path,
        dryRun="--dry-run" in argv,
    )
    # The full run result is the input of grade: save it whole, do not truncate.
    if "--out" in argv:
        out_path = Path(argv[argv.index("--out") + 1])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _eval_cli(argv: list[str]) -> int:
    command = argv[1]
    from .evals import calibrate_operation, compare_operation, judge_operation, suite_operation
    from .grading import grade_run

    if command == "grade":
        run = _load_json(Path(argv[2]).read_text(encoding="utf-8"))
        label = {}
        if "--label" in argv:
            label = _load_json(Path(argv[argv.index("--label") + 1]).read_text(encoding="utf-8"))
            if "label" in label and "expected" not in label:
                label = label["label"]
        result = grade_run(run, label)
    elif command == "suite":
        payload = _load_json(Path(argv[2]).read_text(encoding="utf-8"))
        result = suite_operation(payload)
        if "--out" in argv:
            out_dir = Path(argv[argv.index("--out") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = result.get("corpusHash", "suite")[:12]
            (out_dir / f"suite-{stamp}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    elif command == "compare":
        left = _load_json(Path(argv[2]).read_text(encoding="utf-8"))
        right = _load_json(Path(argv[3]).read_text(encoding="utf-8"))
        payload = {"left": left, "right": right}
        if "--seed" in argv:
            payload["seed"] = int(argv[argv.index("--seed") + 1])
        result = compare_operation(payload)
    elif command == "calibrate":
        payload = _load_json(Path(argv[2]).read_text(encoding="utf-8"))
        result = calibrate_operation(payload)
    elif command == "judge":
        run = _load_json(Path(argv[2]).read_text(encoding="utf-8"))
        payload = {"run": run}
        if "--model" in argv:
            payload["model"] = {"provider": argv[argv.index("--model") + 1]}
        if "--model-id" in argv:
            payload.setdefault("model", {})["id"] = argv[argv.index("--model-id") + 1]
        result = judge_operation(payload)
    else:
        print(f"unknown eval command: {command}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    commands = {"run", "start", "grade", "suite", "compare", "calibrate", "judge"}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        print(
            "usage: python -m incident_agent run INPUT.json [--phase investigate] [--out FILE]\n"
            "       python -m incident_agent grade RUN.json --label LABEL.json\n"
            "       python -m incident_agent suite SUITE.json [--out DIR]\n"
            "       python -m incident_agent compare LEFT.json RIGHT.json [--seed N]\n"
            "       python -m incident_agent calibrate CALIBRATION.json\n"
            "       python -m incident_agent judge RUN.json --model openai --model-id ID",
            file=sys.stderr,
        )
        return 2
    if sys.argv[1] == "start":
        import uvicorn

        from .http import app

        uvicorn.run(app, host="0.0.0.0", port=8080)
        return 0
    if sys.argv[1] == "run":
        return _run_cli(sys.argv)
    return _eval_cli(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
