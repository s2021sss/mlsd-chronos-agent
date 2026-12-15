"""Основная модель: MVP-агент из раздела 2.2 с инструментами чтения календаря.

Цикл: модель вызывает `find_events` и `free_slots` на имитации календаря и завершает работу
вызовом `submit`. План проверяется кодом (`plan_schema.to_prediction`). При ошибке проверки
модель получает её описание и одну попытку исправить ответ. Если лимит шагов исчерпан или
ответ так и не прошёл проверку, возвращаются элементы, которые проверку прошли, а фрагменты
сообщения с ошибками записываются в `trace["unparsed"]`: сервис показывает их пользователю
как «не разобрано». Если не прошёл ни один элемент, исходом становится уточняющий вопрос.

`max_output_tokens` и `deadline_seconds` задаёт только сервис (раздел 3.3). В офлайн-оценке
они не заданы: так ключи кэша и результаты прогонов «Этапа 2» остаются прежними.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from chronos_agent.agent.calendar import TOOLS, Calendar
from chronos_agent.common.llm import LLM
from chronos_agent.common.plan_schema import PlanError, to_prediction
from chronos_agent.common.prompting import system_prompt, user_message

SYSTEM = Path(__file__).resolve().parent / "prompts" / "system.md"

FALLBACK = {"outcome": "clarify", "items": [], "missing": [], "answer_window": None}


class AgentDeadlineExceeded(TimeoutError):
    """Агент не уложился в `deadline_seconds`: сервис отвечает «попробуйте ещё раз»."""


@dataclass
class Agent:
    model: str
    thinking: bool = False
    max_steps: int = 6
    max_fixes: int = 1
    run: int = 0
    temperature: float = 0.0
    max_output_tokens: int | None = None
    deadline_seconds: float | None = None
    llm: LLM = field(init=False)

    def __post_init__(self) -> None:
        self.llm = LLM(self.model, purpose=f"agent thinking={self.thinking}")

    @property
    def name(self) -> str:
        return f"agent/{self.model}/steps{self.max_steps}{'-think' if self.thinking else ''}"

    def _params(self) -> dict:
        params = {
            "temperature": self.temperature,
            "tool_choice": "auto",
            "extra_body": {"thinking": {"type": "enabled" if self.thinking else "disabled"}},
        }
        if self.max_output_tokens is not None:
            params["max_tokens"] = self.max_output_tokens
        return params

    def __call__(self, example: dict) -> dict:
        calendar = Calendar(
            example.get("calendar") or [],
            datetime.fromisoformat(example["now"]),
            example["timezone"],
        )
        messages = [
            {"role": "system", "content": system_prompt(SYSTEM)},
            {"role": "user", "content": user_message(example)},
        ]
        trace = {"steps": 0, "tools": [], "latency": 0.0, "prompt_tokens": 0,
                 "completion_tokens": 0, "errors": [], "attempts": 0}  # fmt: skip
        fixes, partial, failed_fragments = 0, None, []
        started = time.monotonic()
        for _ in range(self.max_steps):
            if (
                self.deadline_seconds is not None
                and time.monotonic() - started > self.deadline_seconds
            ):
                raise AgentDeadlineExceeded(
                    f"агент не уложился в {self.deadline_seconds:g} с за {trace['steps']} шагов"
                )
            reply = self.llm.chat(messages, tools=TOOLS, run=self.run, **self._params())
            trace["steps"] += 1
            trace["latency"] += reply.latency
            trace["prompt_tokens"] += reply.usage.get("prompt_tokens", 0)
            trace["completion_tokens"] += reply.usage.get("completion_tokens", 0)
            calls = reply.message.get("tool_calls") or []
            assistant = {"role": "assistant", "content": reply.message.get("content") or ""}
            if calls:
                assistant["tool_calls"] = [
                    {"id": c["id"], "type": "function", "function": c["function"]} for c in calls
                ]
            messages.append(assistant)
            if not calls:
                messages.append(
                    {"role": "user", "content": "Заверши работу вызовом инструмента submit."}
                )
                continue
            for call in calls:
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    args, result = {}, {"error": f"аргументы не являются JSON: {exc.msg}"}
                else:
                    result = None
                trace["tools"].append(name)
                if name == "submit" and result is None:
                    trace["attempts"] += 1
                    try:
                        pred = to_prediction(args, example)
                    except PlanError as exc:
                        trace["errors"].append(str(exc))
                        if getattr(exc, "partial", None) is not None:
                            partial = exc.partial
                            failed_fragments = getattr(exc, "failed_fragments", [])
                        fixes += 1
                        if fixes > self.max_fixes:
                            return self._finish(partial, failed_fragments, trace)
                        result = {"error": f"ответ не прошёл проверку: {exc}"}
                    else:
                        return {**pred, "trace": trace}
                elif result is None:
                    result = calendar.call(name, args)
                messages.append({
                    "role": "tool", "tool_call_id": call["id"],
                    "content": json.dumps(result, ensure_ascii=False),
                })  # fmt: skip
        trace["errors"].append("исчерпан лимит шагов")
        return self._finish(partial, failed_fragments, trace)

    @staticmethod
    def _finish(partial: dict | None, failed_fragments: list[str], trace: dict) -> dict:
        """Итог, если ответ так и не прошёл проверку.

        Args:
            partial: последний ответ, в котором часть элементов прошла проверку, или None.
            failed_fragments: фрагменты сообщения у элементов этого ответа с ошибками.
            trace: трасса агента, в неё дописывается `unparsed`.
        """
        if partial and partial.get("items"):
            return {**partial, "trace": {**trace, "unparsed": failed_fragments}}
        return {**FALLBACK, "trace": trace}
