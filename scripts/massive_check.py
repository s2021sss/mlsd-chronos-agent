"""Дополнительный срез MASSIVE: исход обработки и тип элемента на фразах людей.

    uv run python scripts/massive_check.py --n 100

У MASSIVE слабый эталон без момента отправки и календаря (раздел 2.3, «Этап 1»), поэтому
проверяются только исход и тип первого элемента. Берутся фразы, где все три разметчика
согласны и календарь не нужен: создание, вопросы и уточнения. Удаление и перенос без
содержимого календаря честно проверить нельзя. Момент отправки фиксирован.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter

from chronos_agent.agent.loop import Agent
from chronos_agent.common.data import ROOT, read_jsonl
from chronos_agent.common.evaluate import RUNS, predict_all

NOW, TZ = "2026-11-10T10:00:00+03:00", "Europe/Moscow"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=100)
    parser.add_argument("--model", default="deepseek-v4-1-flash-economy-261017")
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    rows = read_jsonl(ROOT / "data" / "interim" / "massive_calendar_alarm.jsonl")
    pool = [
        {**r, "now": NOW, "timezone": TZ}
        for r in rows
        if r["meta"].get("annotators_agree") == 3
        and (r["outcome"] != "plan" or r["items"][0]["op"] == "create")
    ]
    sample = random.Random(0).sample(pool, args.n)
    agent = Agent(args.model, args.thinking)
    preds = predict_all(agent, sample, args.workers)

    outcome = Counter((ex["outcome"], p["outcome"]) for ex, p in zip(sample, preds, strict=True))
    both_plan = [
        (ex["items"][0]["type"], p["items"][0]["type"])
        for ex, p in zip(sample, preds, strict=True)
        if ex["outcome"] == "plan" and p["outcome"] == "plan" and p["items"]
    ]
    labels = sorted({g for g, _ in outcome} | {p for _, p in outcome})
    f1s = []
    for label in sorted({g for g, _ in outcome}):
        tp = outcome[(label, label)]
        gold = sum(v for (g, _), v in outcome.items() if g == label)
        pred = sum(v for (_, p), v in outcome.items() if p == label)
        f1s.append(2 * tp / (gold + pred) if gold + pred else 0.0)
    result = {
        "n": len(sample),
        "outcome_accuracy": sum(v for (g, p), v in outcome.items() if g == p) / len(sample),
        "outcome_macro_f1": sum(f1s) / len(f1s),
        "type_accuracy": sum(g == p for g, p in both_plan) / len(both_plan) if both_plan else None,
        "type_n": len(both_plan),
        "confusion": {g: {p: outcome[(g, p)] for p in labels} for g in labels},
        "gold_distribution": Counter(ex["outcome"] for ex in sample),
    }
    folder = RUNS / "massive" / args.model / ("think" if args.thinking else "base")
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "predictions.jsonl").open("w", encoding="utf-8") as fh:
        for ex, p in zip(sample, preds, strict=True):
            fh.write(json.dumps({"id": ex["id"], "text": ex["text"], "gold": ex["outcome"],
                                 **p}, ensure_ascii=False) + "\n")  # fmt: skip
    (folder / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
