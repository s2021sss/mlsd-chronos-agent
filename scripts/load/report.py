"""Таблица и графики нагрузочного теста по журналам запросов locust (раздел 4.4).

    uv run python scripts/load/report.py --stage-seconds 60 \\
        --run "заглушка, 40 потоков=reports/load/stub_threads40_requests.jsonl" \\
        --run "заглушка, 200 потоков=reports/load/stub_threads200_requests.jsonl" \\
        --stages 1,5,10,25,50,100 --out reports/load/stub

Запрос относится к ступени по моменту начала. Пропускная способность считается по
завершённым сообщениям `/v1/messages` за длительность ступени. Пишет `<out>.json`, а если
ступеней больше одной, ещё графики `<out>_latency` и `<out>_throughput` в PNG и SVG.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

MESSAGE = "/v1/messages"
CONFIRM = "/v1/plans/[id]/confirm"
FIGURE_FORMATS = ("png", "svg")
SVG_METADATA = {"Date": None}
SVG_HASH_SALT = "chronos-load-report"


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    position = share * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def stage_rows(path: Path, stages: list[int], stage_seconds: int) -> list[dict]:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    started = min(record["start"] for record in records)
    rows = []
    for index, users in enumerate(stages):
        in_stage = [r for r in records if int((r["start"] - started) // stage_seconds) == index]
        messages = [r for r in in_stage if r["name"] == MESSAGE]
        confirms = [r for r in in_stage if r["name"] == CONFIRM]
        message_seconds = [r["ms"] / 1000 for r in messages if r["ok"]]
        confirm_seconds = [r["ms"] / 1000 for r in confirms if r["ok"]]
        row = {
            "users": users,
            "messages": len(messages),
            "errors": sum(not r["ok"] for r in in_stage),
            "messages_per_second": round(len(messages) / stage_seconds, 2),
        }
        if message_seconds:
            row.update(
                {
                    "message_p50": round(percentile(message_seconds, 0.50), 2),
                    "message_p95": round(percentile(message_seconds, 0.95), 2),
                    "message_p99": round(percentile(message_seconds, 0.99), 2),
                }
            )
        if confirm_seconds:
            row["confirm_p95"] = round(percentile(confirm_seconds, 0.95), 3)
        rows.append(row)
    return rows


def markdown_table(name: str, rows: list[dict]) -> str:
    lines = [
        f"**{name}**",
        "",
        "| Пользователи | Сообщений | Сообщений/с | p50, с | p95, с | p99, с "
        "| p95 подтверждения, с | Ошибки |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {row['users']} | {row['messages']} | {row['messages_per_second']} "
            f"| {row.get('message_p50', '–')} | {row.get('message_p95', '–')} "
            f"| {row.get('message_p99', '–')} | {row.get('confirm_p95', '–')} | {row['errors']} |"
        )
    return "\n".join(lines)


def save_figure(figure: plt.Figure, path_without_suffix: Path) -> None:
    """Сохраняет график во всех форматах из `FIGURE_FORMATS` рядом с `path_without_suffix`."""
    for figure_format in FIGURE_FORMATS:
        path = path_without_suffix.with_name(f"{path_without_suffix.name}.{figure_format}")
        metadata = SVG_METADATA if figure_format == "svg" else None
        with plt.rc_context({"svg.hashsalt": SVG_HASH_SALT}):
            figure.savefig(path, dpi=120, metadata=metadata)


def plot(runs: dict[str, list[dict]], out: Path, latency_limit: float | None) -> None:
    figure, axis = plt.subplots(figsize=(7, 4))
    for name, rows in runs.items():
        users = [row["users"] for row in rows if "message_p95" in row]
        axis.plot(
            users,
            [row["message_p50"] for row in rows if "message_p95" in row],
            "o--",
            label=f"{name}: p50",
        )
        axis.plot(
            users,
            [row["message_p95"] for row in rows if "message_p95" in row],
            "o-",
            label=f"{name}: p95",
        )
    if latency_limit is not None:
        axis.axhline(latency_limit, color="grey", linestyle=":", label=f"порог {latency_limit:g} с")
    axis.set_xscale("log")
    axis.set_xlabel("Одновременных пользователей")
    axis.set_ylabel("Время ответа на сообщение, с")
    axis.legend(fontsize=8)
    axis.grid(alpha=0.3)
    figure.tight_layout()
    save_figure(figure, out.with_name(f"{out.name}_latency"))

    figure, axis = plt.subplots(figsize=(7, 4))
    for name, rows in runs.items():
        axis.plot(
            [row["users"] for row in rows],
            [row["messages_per_second"] for row in rows],
            "o-",
            label=name,
        )
    axis.set_xscale("log")
    axis.set_xlabel("Одновременных пользователей")
    axis.set_ylabel("Обработано сообщений в секунду")
    axis.legend(fontsize=8)
    axis.grid(alpha=0.3)
    figure.tight_layout()
    save_figure(figure, out.with_name(f"{out.name}_throughput"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="append", required=True, help="название=путь к журналу")
    parser.add_argument("--stages", required=True)
    parser.add_argument("--stage-seconds", type=int, required=True)
    parser.add_argument("--latency-limit", type=float)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    stages = [int(users) for users in args.stages.split(",")]
    runs = {}
    for spec in args.run:
        name, path = spec.split("=", 1)
        runs[name] = stage_rows(Path(path), stages, args.stage_seconds)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(runs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    if len(stages) > 1:  # график по одной ступени ничего не показывает
        plot(runs, args.out, args.latency_limit)
    print("\n\n".join(markdown_table(name, rows) for name, rows in runs.items()))


if __name__ == "__main__":
    main()
