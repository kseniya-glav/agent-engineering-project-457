"""Build a suite input from corpus cases and labels (labels stay agent-blind)."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def build(corpus_dir: Path, case_ids: list[str] | None = None) -> dict:
    cases_dir = corpus_dir / "cases"
    labels_dir = corpus_dir / "labels"
    names = case_ids or sorted(p.stem for p in cases_dir.glob("*.json"))
    cases = []
    for name in names:
        case = json.loads((cases_dir / f"{name}.json").read_text(encoding="utf-8"))
        case["label"] = json.loads((labels_dir / f"{name}.json").read_text(encoding="utf-8"))
        cases.append(case)
    return {"cases": cases, "repeats": 1, "dryRun": True}


if __name__ == "__main__":
    corpus = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("corpus")
    only = sys.argv[2:] or None
    print(json.dumps(build(corpus, only), ensure_ascii=False, indent=2))
