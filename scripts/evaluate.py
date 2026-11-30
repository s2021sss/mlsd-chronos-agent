"""Оценка конфигурации на dev или test.

    uv run python scripts/evaluate.py rules --split test --scope single
    uv run python scripts/evaluate.py single_call --model seed-2-0-mini-260428 --scope no_calendar

Предсказания и отчёт сохраняются в reports/runs/<конфигурация>/. Ответы LLM кэшируются в
data/llm_cache/, поэтому повторный запуск не обращается к API. С CHRONOS_OFFLINE=1 промах кэша
считается ошибкой.
"""

from __future__ import annotations

import argparse

from chronos_agent.agent.loop import Agent
from chronos_agent.common.data import SCOPES, load_examples
from chronos_agent.common.evaluate import format_metrics, run
from chronos_agent.rules_baseline import predict as rules
from chronos_agent.single_call.predict import FEW_SHOT_IDS, SingleCall

MODELS = ["deepseek-v4-1-flash-economy-261017", "glm-5-3-flash-260828", "seed-2-0-mini-260428"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", choices=["rules", "single_call", "agent"])
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--scope", choices=sorted(SCOPES), default="all")
    parser.add_argument("--model", default=MODELS[0])
    parser.add_argument("--shots", type=int, default=5)
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--max-steps", type=int, default=6)
    parser.add_argument("--run", type=int, default=0, help="номер повторного прогона")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    examples = load_examples(args.split)
    if args.config == "rules":
        name, predict, exclude, workers = "rules", rules.predict, (), 1
    else:
        if args.config == "single_call":
            predict = SingleCall(args.model, args.shots, args.thinking, args.run)
        else:
            predict = Agent(args.model, args.thinking, args.max_steps, run=args.run)
        name, exclude, workers = f"{predict.name}/run{args.run}", FEW_SHOT_IDS, args.workers
    result = run(name, predict, examples, args.split, args.scope, workers=workers, exclude=exclude)
    print(format_metrics(result))


if __name__ == "__main__":
    main()
