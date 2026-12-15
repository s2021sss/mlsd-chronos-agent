"""Метрики пилота по базе сервиса (раздел 3.3, шаг 5): исходы, решения по элементам, задержка.

    uv run python scripts/pilot_summary.py --database data/service/chronos.sqlite3 --days 1

Читает только таблицу `plans`, ключ шифрования токенов не нужен. Undo rate и доля планов с
отметкой «что-то пропущено» появятся вместе с этими кнопками (раздел 4.1).
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from chronos_agent.service.pilot_metrics import element_decisions, element_rates
from chronos_agent.service.storage import Storage


def percentile(values: list[float], share: float) -> float | None:
    """Перцентиль по ближайшему рангу, None для пустого списка."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--days", type=float, required=True, help="за сколько последних суток")
    args = parser.parse_args()
    if not args.database.exists():
        raise SystemExit(f"нет базы {args.database}")

    storage = Storage(args.database, token_key=None)
    since = datetime.now(UTC) - timedelta(days=args.days)
    costs = storage.plan_costs_since(since)
    decisions = element_decisions(storage.plans_since(since))
    rates = element_rates(decisions)

    outcomes = Counter(row["outcome"] for row in costs)
    latency_p95 = percentile([row["latency_seconds"] for row in costs], 0.95)
    print(f"Сообщений: {len(costs)}, по исходам: {dict(outcomes)}")
    print(f"Элементы: {dict(decisions)}")
    for name, value in rates.items():
        print(f"{name}: {'нет данных' if value is None else f'{value:.1%}'}")
    print(f"p95 времени ответа: {'нет данных' if latency_p95 is None else f'{latency_p95:.1f} с'}")
    print(
        "Токенов на вход и выход: "
        f"{sum(row['prompt_tokens'] for row in costs)} и "
        f"{sum(row['completion_tokens'] for row in costs)}"
    )


if __name__ == "__main__":
    main()
