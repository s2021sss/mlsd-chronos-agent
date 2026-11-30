"""Метрики сохранённых прогонов воспроизводятся из предсказаний без обращения к API."""

import json
from pathlib import Path

import pytest

from chronos_agent.common.data import load_examples, select
from chronos_agent.common.evaluate import RUNS, report

REPORTS = sorted(p for p in RUNS.rglob("*_*.json") if "dev_history" not in p.parts)


@pytest.mark.parametrize("path", REPORTS, ids=lambda p: str(p.relative_to(RUNS)))
def test_saved_metrics_match_predictions(path: Path):
    saved = json.loads(path.read_text(encoding="utf-8"))
    preds_path = path.with_suffix(".jsonl")
    if not preds_path.exists():
        pytest.skip("предсказания этого прогона перезаписаны другим подмножеством")
    preds = {p["id"]: p for p in map(json.loads, preds_path.read_text().splitlines())}
    examples = [
        ex for ex in select(load_examples(saved["split"]), saved["scope"]) if ex["id"] in preds
    ]
    recomputed = report(examples, [preds[ex["id"]] for ex in examples], n_resamples=10)
    assert recomputed["metrics"] == saved["metrics"]
