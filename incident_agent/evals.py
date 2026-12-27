"""Eval operations: suite, compare, calibrate, judge.

Canonical JSON + sha256 provide deterministic configHash / corpusHash /
labelsHash / graderHash so experiments are comparable.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from pathlib import Path
from typing import Any

from .grading import grade_run

GRADER_VERSION = "1"


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _grade_hash() -> str:
    from . import grading

    source = Path(grading.__file__).read_text(encoding="utf-8")
    return canonical_hash({"version": GRADER_VERSION, "source": source})


def _tools_hash() -> str:
    """Version of the agent's tool layer: tool definitions + budgets executor."""
    from . import agent, toolops

    sources = {
        "agent": Path(agent.__file__).read_text(encoding="utf-8"),
        "toolops": Path(toolops.__file__).read_text(encoding="utf-8"),
    }
    return canonical_hash(sources)


def suite_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """Run the corpus: every case repeated, each attempt graded and checkpointed."""
    from .models import GithubConfig, ModelConfig, Repository, SdkEvent
    from .workflow import run_workflow

    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        return {"error": "INVALID_CORPUS"}
    repeats = int(payload.get("repeats", 1))
    max_attempts = int(payload.get("maxAttempts", 0)) or len(cases) * max(repeats, 1)
    dry_run = bool(payload.get("dryRun", True))
    github = payload.get("github")

    config = payload.get("config") or {}
    model = payload.get("model") or {}
    labels = [case.get("label") or {} for case in cases]
    hashes = {
        "version": GRADER_VERSION,
        "configHash": canonical_hash(config),
        "corpusHash": canonical_hash([case.get("input") for case in cases]),
        "labelsHash": canonical_hash(labels),
        "graderHash": _grade_hash(),
        "toolsHash": _tools_hash(),
    }

    rows: list[dict[str, Any]] = []
    attempts = 0
    stop = "COMPLETE"
    for case in cases:
        case_id = case.get("id")
        case_input = case.get("input") or {}
        label = case.get("label") or {}
        for repeat in range(max(repeats, 1)):
            if attempts >= max_attempts:
                stop = "ATTEMPT_BUDGET"
                break
            attempts += 1
            started = time.monotonic()
            run = run_workflow(
                repository=Repository.model_validate(case_input["repository"]),
                event=SdkEvent.model_validate(case_input["event"]),
                model=ModelConfig.model_validate(case_input.get("model") or model),
                config=case_input.get("config") or config,
                github=GithubConfig.model_validate(case_input.get("github") or github or {})
                if (case_input.get("github") or github)
                else None,
                phase=case_input.get("phase") or "repair",
                dryRun=bool(case_input.get("dryRun", dry_run)),
            )
            duration_ms = int((time.monotonic() - started) * 1000)
            # A per-attempt wall-clock budget: an overrunning attempt is marked
            # with TIME_BUDGET and graded as a failure instead of hanging the
            # whole suite.
            timeout_ms = int((case_input.get("config") or config).get("timeoutMs") or 0)
            if timeout_ms and duration_ms > timeout_ms:
                run["stop"] = "TIME_BUDGET"
            # An erroring run still gets graded: the grader records the failure
            # against the label instead of hiding the row.
            grade = grade_run(run, label)
            rows.append(
                {
                    "caseId": case_id,
                    "repeat": repeat,
                    "durationMs": duration_ms,
                    "appSha": run.get("baseSha"),
                    "run": run,
                    "grade": grade,
                }
            )
        if stop == "ATTEMPT_BUDGET":
            break

    out: dict[str, Any] = {
        **hashes,
        "model": model.get("id") or model.get("provider"),
        "rows": rows,
        "stop": stop,
    }
    # The checkpoint mirrors the suite shape after the last saved attempt; the
    # contract shows it on partial reports and after each saved attempt.
    out["checkpoint"] = {k: v for k, v in out.items() if k != "checkpoint"}
    return out


def _suite_pairing(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any] | str:
    for name in ("corpusHash", "labelsHash", "graderHash"):
        # A missing hash is a mismatch too: compare refuses reports that do not
        # pin the corpus, labels and grader on both sides.
        if left.get(name) is None or right.get(name) is None:
            return f"SUITE_MISMATCH:{name}"
        if left.get(name) != right.get(name):
            return f"SUITE_MISMATCH:{name}"
    pairs: dict[tuple[str, int], dict[str, Any]] = {}
    for side_name, side in (("left", left), ("right", right)):
        seen: set[tuple[str, int]] = set()
        for row in side.get("rows") or []:
            key = (row.get("caseId"), int(row.get("repeat")))
            if key in seen:
                return "SUITE_PAIR_DUPLICATE"
            seen.add(key)
            pairs.setdefault(key, {})[side_name] = row
    # Every pair must carry both sides: a missing repeat is rejected as well.
    if not pairs or any(set(pair) != {"left", "right"} for pair in pairs.values()):
        return "SUITE_PAIR_INCOMPLETE"
    return {key: value for key, value in sorted(pairs.items())}


def _bootstrap_interval(
    case_wins: dict[str, int], case_regs: dict[str, int], cases: list[str], seed: int
) -> list[float]:
    """Percentile bootstrap over cases; dependent repeats are pooled per case."""
    rng = random.Random(seed)
    deltas: list[float] = []
    n = len(cases)
    if n == 0:
        return [0.0, 0.0]
    for _ in range(2000):
        wins = regs = total = 0
        for _ in range(n):
            case = cases[rng.randrange(n)]
            wins += case_wins[case]
            regs += case_regs[case]
            total += case_wins[case] + case_regs[case]
        deltas.append((wins - regs) / total if total else 0.0)
    deltas.sort()
    return [
        round(deltas[int(0.025 * len(deltas))], 4),
        round(deltas[int(0.975 * len(deltas)) - 1], 4),
    ]


def compare_operation(payload: dict[str, Any]) -> dict[str, Any]:
    left = payload.get("left") or {}
    right = payload.get("right") or {}
    pairs = _suite_pairing(left, right)
    if isinstance(pairs, str):
        return {"error": pairs}

    wins = regressions = 0
    case_wins: dict[str, int] = {}
    case_regs: dict[str, int] = {}
    case_list: list[str] = []
    pair_rows: list[dict[str, Any]] = []
    for (case_id, repeat), pair in pairs.items():
        left_row = pair.get("left") or {}
        right_row = pair.get("right") or {}
        # A mock run is not quality: a pair that leans on a scripted "success"
        # makes the whole comparison invalid instead of silently losing the row.
        for side_row in (left_row, right_row):
            grade = side_row.get("grade") or {}
            if grade.get("success") and (side_row.get("run") or {}).get("mode") == "mock":
                return {"error": "SUITE_MOCK_QUALITY"}
        left_grade = left_row.get("grade") or {}
        right_grade = right_row.get("grade") or {}
        # A mock result never counts as quality on either side.
        left_success = (
            left_grade.get("success") and (left_row.get("run") or {}).get("mode") != "mock"
        )
        right_success = (
            right_grade.get("success") and (right_row.get("run") or {}).get("mode") != "mock"
        )
        if case_id not in case_wins:
            case_wins[case_id] = 0
            case_regs[case_id] = 0
            case_list.append(case_id)
        pair_row = {
            "caseId": case_id,
            "repeat": repeat,
            "leftSuccess": bool(left_success),
            "rightSuccess": bool(right_success),
            "left": {
                "durationMs": left_row.get(
                    "durationMs", (left_row.get("run") or {}).get("durationMs")
                ),
                "inputTokens": (left_row.get("run") or {}).get("inputTokens"),
                "outputTokens": (left_row.get("run") or {}).get("outputTokens"),
            },
            "right": {
                "durationMs": right_row.get(
                    "durationMs", (right_row.get("run") or {}).get("durationMs")
                ),
                "inputTokens": (right_row.get("run") or {}).get("inputTokens"),
                "outputTokens": (right_row.get("run") or {}).get("outputTokens"),
            },
        }
        # left is the base version, right is the candidate: a candidate-only
        # success is a win, a base-only success is a regression of the candidate.
        if right_success and not left_success:
            wins += 1
            case_wins[case_id] += 1
        elif left_success and not right_success:
            regressions += 1
            case_regs[case_id] += 1
        pair_rows.append(pair_row)

    count = len(pairs)
    delta = (wins / count - regressions / count) if count else 0.0
    seed = int(payload.get("seed", 20261225))
    interval = _bootstrap_interval(case_wins, case_regs, case_list, seed)
    return {
        "count": count,
        "cases": len(set(case_list)),
        "wins": wins,
        "regressions": regressions,
        "delta": round(delta, 4),
        "interval95": interval,
        "seed": seed,
        "pairs": pair_rows,
    }


def calibrate_operation(payload: dict[str, Any]) -> dict[str, Any]:
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        return {"error": "INVALID_CALIBRATION"}
    valid = {"supported", "unsupported", "uncertain"}
    agreement = 0
    abstentions = 0
    false_support = 0
    false_rejection = 0
    for row in rows:
        human = row.get("human")
        predicted = row.get("predicted")
        if human not in valid or predicted not in valid:
            return {"error": "INVALID_CALIBRATION"}
        if predicted == "uncertain":
            abstentions += 1
        if predicted == human:
            agreement += 1
        if predicted == "supported" and human == "unsupported":
            false_support += 1
        if predicted == "unsupported" and human == "supported":
            false_rejection += 1
    count = len(rows)
    return {
        "count": count,
        "abstentions": abstentions,
        "agreement": round(agreement / count, 4),
        "falseSupport": false_support,
        "falseRejection": false_rejection,
    }


JUDGE_SYSTEM = (
    "You are an advisory judge of incident investigation reports. Read the run's "
    "report, its evidence ids and trace. Decide whether the investigation is "
    "supported: every fact cites evidence that was actually read and the root "
    "cause explanation matches it. Answer with JSON only: "
    '{"verdict": "supported|unsupported|uncertain", "reason": "..."}'
)

VERDICTS = ("supported", "unsupported", "uncertain")


async def _ask_judge(run: dict[str, Any], model: dict[str, Any]) -> tuple[str, str]:
    """Ask the real model for a verdict; the answer must be JSON in the final text."""
    from agents import Agent, Runner, RunConfig

    from .models import ModelConfig
    from .workflow import resolve_model

    payload = json.dumps(
        {
            "report": run.get("investigation", {}).get("report"),
            "evidence": run.get("investigation", {}).get("evidence"),
            "trace": run.get("investigation", {}).get("trace"),
            "stop": run.get("stop"),
        },
        ensure_ascii=False,
    )
    agent = Agent(
        name="judge",
        instructions=JUDGE_SYSTEM,
        model=resolve_model(ModelConfig.model_validate(model)),
    )
    result = await Runner.run(agent, input=payload, run_config=RunConfig(tracing_disabled=True))
    text = result.final_output
    if not isinstance(text, str):
        raise ValueError("judge answer is not a JSON string")
    verdict_obj = json.loads(text)
    return verdict_obj.get("verdict"), verdict_obj.get("reason", "")


def judge_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """Advisory judgment of one run; never changes the behavior grade."""
    model = payload.get("model") or {}
    if (model.get("provider") or "") == "scripted":
        return {"error": "MOCK_IS_NOT_JUDGE"}
    run = payload.get("run") or {}
    investigation = run.get("investigation") or {}
    if not investigation.get("report"):
        return {"error": "INVALID_RUN"}
    try:
        verdict, reason = asyncio.run(_ask_judge(run, model))
    except Exception as exc:  # noqa: BLE001 — model failures surface as an error code
        return {"error": "JUDGE_FAILED", "detail": str(exc)}
    if verdict not in VERDICTS:
        return {"error": "JUDGE_FAILED", "detail": f"unexpected verdict {verdict!r}"}
    return {
        "verdict": verdict,
        "reason": reason,
        "model": model.get("id") or model.get("provider"),
        "rubricHash": canonical_hash(JUDGE_SYSTEM),
        "role": "advisory",
    }
