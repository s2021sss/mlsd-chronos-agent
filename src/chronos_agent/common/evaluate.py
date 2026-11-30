"""Прогон конфигурации на split и расчёт метрик с интервалами и срезами."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from chronos_agent.common.data import ROOT, is_list, select
from chronos_agent.common.metrics import aggregate, bootstrap, confusion, score_example

RUNS = ROOT / "reports" / "runs"
REPORT_TAGS = {
    "move",
    "cancel",
    "ambiguous_target",
    "conflict",
    "timezone",
    "prompt_injection",
    "query",
}


def slice_names(example: dict) -> list[str]:
    tags = set(example["tags"])
    names = [f"source:{example['source']}", f"outcome:{example['outcome']}"]
    names.append("size:list" if is_list(example) else "size:single")
    if "voice_style" in tags:
        names.append("style:voice")
    elif "note_style" in tags:
        names.append("style:note")
    names += [f"tag:{t}" for t in sorted(tags & REPORT_TAGS)]
    return names


def cost_summary(preds: Sequence[dict]) -> dict | None:
    traces = [p["trace"] for p in preds if p.get("trace")]
    if not traces:
        return None
    latencies = sorted(t["latency"] for t in traces)
    p95 = latencies[min(len(latencies) - 1, round(0.95 * (len(latencies) - 1)))]
    n = len(traces)
    return {
        "latency_mean": sum(latencies) / n,
        "latency_p95": p95,
        "prompt_tokens_mean": sum(t["prompt_tokens"] for t in traces) / n,
        "completion_tokens_mean": sum(t["completion_tokens"] for t in traces) / n,
        "attempts_mean": sum(t.get("attempts", 1) for t in traces) / n,
        "retry_share": sum(t.get("attempts", 1) > 1 for t in traces) / n,
        "invalid_after_retry": sum(len(t.get("errors", [])) > 1 for t in traces) / n,
    }


def report(examples: Sequence[dict], preds: Sequence[dict], n_resamples: int = 1000) -> dict:
    scores = [score_example(ex, pred) for ex, pred in zip(examples, preds, strict=True)]
    by_slice: dict[str, list[Counter]] = {}
    for ex, score in zip(examples, scores, strict=True):
        for name in slice_names(ex):
            by_slice.setdefault(name, []).append(score)
    return {
        "metrics": aggregate(scores),
        "ci95": bootstrap(scores, n_resamples=n_resamples),
        "cost": cost_summary(preds),
        "confusion": confusion(scores),
        "slices": {name: aggregate(s) for name, s in sorted(by_slice.items())},
    }


def predict_all(
    predict: Callable[[dict], dict], examples: Sequence[dict], workers: int = 1
) -> list[dict]:
    def one(ex: dict) -> dict:
        return {"id": ex["id"], **predict(ex)}

    if workers <= 1:
        return [one(ex) for ex in examples]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, examples))


def run(
    name: str,
    predict: Callable[[dict], dict],
    examples: Sequence[dict],
    split: str,
    scope: str = "all",
    out_dir: Path = RUNS,
    workers: int = 1,
    exclude: Iterable[str] = (),
) -> dict:
    """Предсказания пишутся в `reports/runs/<name>/<split>_<scope>.jsonl`, отчёт рядом в JSON."""
    excluded = set(exclude)
    examples = [ex for ex in select(examples, scope) if ex["id"] not in excluded]
    preds = predict_all(predict, examples, workers)
    folder = out_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{split}_{scope}.jsonl").open("w", encoding="utf-8") as fh:
        for pred in preds:
            fh.write(json.dumps(pred, ensure_ascii=False) + "\n")
    result = {"config": name, "split": split, "scope": scope, **report(examples, preds)}
    (folder / f"{split}_{scope}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return result


def format_metrics(result: dict) -> str:
    lines = [
        f"{result['config']} · {result['split']} · {result['scope']} · n={result['metrics']['n']}"
    ]
    for key, value in result["metrics"].items():
        if key == "n" or value is None:
            continue
        ci = result["ci95"].get(key)
        ci_text = f"  [{ci[0]:.2f}; {ci[1]:.2f}]" if ci else ""
        lines.append(f"  {key:22} {value:.3f}{ci_text}")
    if result.get("cost"):
        c = result["cost"]
        lines.append(
            f"  latency mean {c['latency_mean']:.1f}s p95 {c['latency_p95']:.1f}s · tokens in "
            f"{c['prompt_tokens_mean']:.0f} out {c['completion_tokens_mean']:.0f} · retry "
            f"{c['retry_share']:.0%} · invalid {c['invalid_after_retry']:.0%}"
        )
    return "\n".join(lines)
