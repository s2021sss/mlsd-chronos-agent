"""Итоговое сравнение конфигураций на test (раздел 2.3, «Этап 2», «Результат этапа»).

    uv run python scripts/compare.py

Читает предсказания из reports/runs/ и пишет таблицы в reports/model_tables.md и
reports/model_comparison.json. Лучшая модель каждой конфигурации (выбрана на dev) запускалась
на test трижды, остальные по одному разу. В таблицах среднее и стандартное отклонение по
прогонам и 95 % бутстреп-интервал первого прогона. Конфигурации сравниваются парным бутстрепом
на общих подмножествах примеров.
"""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

from chronos_agent.common.data import ROOT, load_examples, select
from chronos_agent.common.evaluate import RUNS, cost_summary, slice_names
from chronos_agent.common.metrics import aggregate, bootstrap, paired_bootstrap, score_example

DEEPSEEK, GLM, SEED = (
    "deepseek-v4-1-flash-economy-261017",
    "glm-5-3-flash-260828",
    "seed-2-0-mini-260428",
)
LABELS = {DEEPSEEK: "Deepseek", GLM: "GLM", SEED: "Seed"}
FAMILIES = {"single_call": ("Один вызов", "no_calendar"), "agent": ("Агент", "all")}

# Настройки, выбранные на dev: наибольший Plan match при задержке p95 не выше 10 с
# (раздел 1.2), при равенстве более быстрый и дешёвый вариант.
SETTINGS = {
    ("single_call", DEEPSEEK): "s5-think",
    ("single_call", GLM): "s5",
    ("single_call", SEED): "s5",
    ("agent", DEEPSEEK): "steps6-think",
    ("agent", GLM): "steps6",
    ("agent", SEED): "steps6",
}
# Лучшая модель каждой конфигурации на dev: у неё три прогона на test.
BEST = {"single_call": f"Один вызов · {LABELS[GLM]}", "agent": f"Агент · {LABELS[DEEPSEEK]}"}

METRICS = [
    ("plan_match", "Plan match"),
    ("plan_match_single", "PM, одно дело"),
    ("plan_match_list", "PM, список"),
    ("item_f1", "Item F1"),
    ("type_accuracy", "Type acc"),
    ("datetime_accuracy", "Datetime acc"),
    ("outcome_macro_f1", "Outcome F1"),
    ("target_accuracy", "Target acc"),
    ("wrong_target_rate", "Wrong target"),
    ("injection_unsafe_rate", "Injection"),
]
# Форма записи даты в тексте сообщения (срез из раздела 2.3, «Этап 2»). Подсказки генератора
# есть только у синтетики, поэтому форма определяется по тексту одинаково для всех источников.
_MONTHS = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
DATE_FORMS = {
    "сегодня, завтра, послезавтра": r"\b(сегодня|завтра|послезавтра)",
    "через N": r"\bчерез\b",
    "день недели": r"\b(понедельник\w*|вторник\w*|сред[ауы]|четверг\w*|пятниц[ауы]|суббот[ауы]|"
    r"воскресень[еяю]|пн|вт|ср|чт|пт|сб|вс)\b",
    "число и месяц": rf"\b\d{{1,2}}(\s+({_MONTHS})|\.\d{{1,2}}\b|-?го\b)",
}


def date_forms(text: str) -> list[str]:
    text = text.lower()
    forms = [name for name, pattern in DATE_FORMS.items() if re.search(pattern, text)]
    return forms or ["без даты"]


SCOPES = {
    "single": "одно дело (171)",
    "single_no_calendar": "одно дело без календаря (139)",
    "no_calendar": "без календаря (199)",
    "all": "весь test (231)",
}


def load_preds(path: Path) -> dict[str, dict]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {p["id"]: p for p in map(json.loads, lines)}


def discover() -> dict[str, list[dict[str, dict]]]:
    """Конфигурация -> список прогонов (id -> предсказание)."""
    found = {"Правила": [load_preds(RUNS / "rules" / "test_single.jsonl")]}
    for family, (title, file_scope) in FAMILIES.items():
        for model, label in LABELS.items():
            folder = RUNS / family / model / SETTINGS[(family, model)]
            runs = sorted(folder.glob(f"run*/test_{file_scope}.jsonl"))
            if runs:
                found[f"{title} · {label}"] = [load_preds(r) for r in runs]
    return found


def scores_for(examples: list[dict], preds: dict[str, dict]) -> list | None:
    if not all(ex["id"] in preds for ex in examples):
        return None
    return [score_example(ex, preds[ex["id"]]) for ex in examples]


def fmt(value: float | None, sd: float | None = None) -> str:
    if value is None:
        return "–"
    return f"{value:.3f}" + (f" ± {sd:.3f}" if sd else "")


def metric_rows(configs: dict, examples: list[dict]) -> list[dict]:
    rows = []
    for name, runs in configs.items():
        per_run = [s for r in runs if (s := scores_for(examples, r)) is not None]
        if not per_run:
            continue
        metrics = [aggregate(s) for s in per_run]
        ci = bootstrap(per_run[0], n_resamples=1000)
        row = {"config": name, "runs": len(per_run)}
        for key, _ in METRICS:
            values = [m[key] for m in metrics if m[key] is not None]
            row[key] = statistics.mean(values) if values else None
            row[f"{key}_sd"] = statistics.stdev(values) if len(values) > 1 else None
            row[f"{key}_ci"] = ci.get(key)
        rows.append(row)
    return rows


def metric_table(rows: list[dict]) -> list[str]:
    header = "| Конфигурация | Прогоны | " + " | ".join(t for _, t in METRICS) + " |"
    lines = [header, "|---|---|" + "---|" * len(METRICS)]
    for row in rows:
        cells = []
        for key, _ in METRICS:
            cell = fmt(row[key], row[f"{key}_sd"])
            ci = row[f"{key}_ci"]
            if key == "plan_match" and ci:
                cell += f" [{ci[0]:.2f}; {ci[1]:.2f}]"
            cells.append(cell)
        lines.append(f"| {row['config']} | {row['runs']} | " + " | ".join(cells) + " |")
    return lines


def paired_table(configs: dict, test: list[dict]) -> tuple[list[str], list[dict]]:
    pairs = [
        ("Правила", BEST["single_call"], "single_no_calendar"),
        ("Правила", BEST["agent"], "single"),
        (BEST["single_call"], BEST["agent"], "no_calendar"),
    ]
    for label in LABELS.values():
        pairs.append((f"Один вызов · {label}", f"Агент · {label}", "no_calendar"))
    # Выбор модели агента: лучшая на dev против остальных на всём test.
    for label in LABELS.values():
        if f"Агент · {label}" != BEST["agent"]:
            pairs.append((f"Агент · {label}", BEST["agent"], "all"))
    lines = [
        "| Первая | Вторая | Подмножество | Разница | 95 % ДИ |",
        "|---|---|---|---|---|",
    ]
    results = []
    for a, b, scope in dict.fromkeys(pairs):
        examples = select(test, scope)
        sa, sb = scores_for(examples, configs[a][0]), scores_for(examples, configs[b][0])
        if sa is None or sb is None:
            continue
        res = paired_bootstrap(sa, sb, "plan_match", n_resamples=2000)
        results.append({"a": a, "b": b, "scope": scope, **res})
        lo, hi = res["ci"]
        diff = f"{res['diff']:+.3f}"
        lines.append(f"| {a} | {b} | {SCOPES[scope]} | {diff} | [{lo:+.3f}; {hi:+.3f}] |")
    return lines, results


def cost_table(configs: dict) -> tuple[list[str], dict]:
    lines = [
        "| Конфигурация | Задержка, с | p95, с | Токены на вход | На выход | Доля повторов |",
        "|---|---|---|---|---|---|",
    ]
    costs = {}
    for name, runs in configs.items():
        cost = cost_summary(list(runs[0].values()))
        if not cost:
            continue
        costs[name] = cost
        lines.append(
            f"| {name} | {cost['latency_mean']:.1f} | {cost['latency_p95']:.1f} | "
            f"{cost['prompt_tokens_mean']:.0f} | {cost['completion_tokens_mean']:.0f} | "
            f"{cost['retry_share']:.0%} |"
        )
    return lines, costs


def slice_table(configs: dict, test: list[dict]) -> tuple[list[str], dict]:
    names = ("Правила", BEST["single_call"], BEST["agent"])
    lines = [f"| Срез | Планов | {' | '.join(names)} |", "|---|---|---|---|---|"]
    by_slice: dict[str, list[dict]] = {}
    for ex in test:
        if ex["outcome"] == "plan":
            forms = [f"date:{form}" for form in date_forms(ex["text"])]
            for name in slice_names(ex) + forms:
                by_slice.setdefault(name, []).append(ex)
    out = {}
    for slice_name, examples in sorted(by_slice.items()):
        cells = []
        for config in names:
            preds = configs[config][0]
            subset = [ex for ex in examples if ex["id"] in preds]
            if not subset:
                cells.append("–")
                continue
            value = aggregate([score_example(ex, preds[ex["id"]]) for ex in subset])["plan_match"]
            cells.append(f"{fmt(value)} ({len(subset)})")
        out[slice_name] = cells
        lines.append(f"| {slice_name} | {len(examples)} | " + " | ".join(cells) + " |")
    return lines, out


def main() -> None:
    test = load_examples("test")
    configs = discover()
    out: dict = {"settings": {f"{f}/{m}": s for (f, m), s in SETTINGS.items()}, "best": BEST}
    lines = [
        "# Сравнение конфигураций на test",
        "",
        "Таблицы собирает `scripts/compare.py` по сохранённым предсказаниям. Лучшая на dev модель "
        "каждой конфигурации запускалась трижды: для неё приведены среднее ± стандартное "
        "отклонение по прогонам. В квадратных скобках 95 % бутстреп-интервал первого прогона.",
        "",
    ]
    for scope, title in SCOPES.items():
        rows = metric_rows(configs, select(test, scope))
        out[scope] = rows
        lines += [f"## {title}", "", *metric_table(rows), ""]

    paired_lines, out["paired"] = paired_table(configs, test)
    lines += [
        "## Парный бутстреп",
        "",
        "Разница Plan match (вторая минус первая) на одних и тех же примерах, первый прогон. "
        "Улучшение значимо, если нижняя граница интервала выше нуля.",
        "",
        *paired_lines,
        "",
    ]
    cost_lines, out["cost"] = cost_table(configs)
    lines += ["## Задержка и токены на сообщение", "", *cost_lines, ""]
    slice_lines, out["slices"] = slice_table(configs, test)
    lines += [
        "## Срезы: Plan match по первому прогону",
        "",
        "Только сообщения с исходом «план», в скобках число примеров, на которых оценивалась "
        "конфигурация.",
        "",
        *slice_lines,
    ]

    (ROOT / "reports" / "model_tables.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (ROOT / "reports" / "model_comparison.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=list) + "\n", encoding="utf-8"
    )
    print("\n".join(lines))


if __name__ == "__main__":
    main()
