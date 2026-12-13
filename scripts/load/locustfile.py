"""Нагрузочный тест API (раздел 4.4).

Виртуальный пользователь отправляет сообщение из test и в 80 % случаев подтверждает
полученный план, как участник пилота. Каждое сообщение идёт от нового id: фразы test не
связаны между собой, и ответ на уточняющий вопрос был бы склеен с чужой фразой.

Тексты test привязаны к ноябрю 2026, а сервис работает по настоящему времени. При
`LOAD_RELATIVE_DATES_ONLY=1` фразы с явной датой («26.11», «14 ноября») отбрасываются, иначе
настоящая модель законно отвечает на них вопросом о прошедшей дате.

Нагрузка растёт ступенями из `LOAD_STAGES`, каждая длится `LOAD_STAGE_SECONDS` секунд. Если
задан `LOAD_REQUEST_LOG`, каждый запрос дописывается туда строкой JSON: по этому файлу
`report.py` считает перцентили по ступеням.

    CHRONOS_API_TOKEN=... LOAD_STAGES=1,5,10,25,50 LOAD_STAGE_SECONDS=60 \\
        uv run --group load locust -f scripts/load/locustfile.py --host http://localhost:8000 \\
        --headless --csv reports/load/stub --csv-full-history
"""

from __future__ import annotations

import itertools
import json
import os
import random
import re
import time
from pathlib import Path

from locust import HttpUser, LoadTestShape, between, events, task

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ["synthetic.jsonl", "synthetic_wave2.jsonl", "imitated_user.jsonl", "seed.jsonl"]
CONFIRM_SHARE = 0.8
MONTHS = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
EXPLICIT_DATE = re.compile(rf"\b\d{{1,2}}[./]\d{{1,2}}\b|\b\d{{1,2}}(-?го)?\s+({MONTHS})", re.I)
USER_IDS = itertools.count(10_000_000)


def test_texts(relative_dates_only: bool) -> list[str]:
    texts = []
    for name in SOURCES:
        for line in (ROOT / "data" / "processed" / name).read_text(encoding="utf-8").splitlines():
            example = json.loads(line)
            if example["split"] != "test":
                continue
            if relative_dates_only and EXPLICIT_DATE.search(example["text"]):
                continue
            texts.append(example["text"])
    return texts


TEXTS = test_texts(os.environ.get("LOAD_RELATIVE_DATES_ONLY") == "1")
REQUEST_LOG = os.environ.get("LOAD_REQUEST_LOG")


@events.request.add_listener
def log_request(
    request_type, name, response_time, response_length, exception, context, **kwargs
) -> None:
    if REQUEST_LOG is None:
        return
    started = time.time() - response_time / 1000
    record = {
        "start": round(started, 3),
        "name": name,
        "ms": round(response_time, 1),
        "ok": exception is None,
    }
    with open(REQUEST_LOG, "a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")


class ChronosUser(HttpUser):
    wait_time = between(1, 3)

    def on_start(self) -> None:
        self.client.headers["X-Api-Token"] = os.environ["CHRONOS_API_TOKEN"]

    @task
    def send_message(self) -> None:
        user_id = next(USER_IDS)
        payload = {"user_id": user_id, "text": random.choice(TEXTS)}
        with self.client.post("/v1/messages", json=payload, catch_response=True) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")
                return
            reply = response.json()
            if reply["kind"] == "error":
                response.failure("модель или календарь не ответили")
                return
        if reply["kind"] == "plan" and random.random() < CONFIRM_SHARE:
            self.client.post(
                f"/v1/plans/{reply['plan_id']}/confirm",
                json={"user_id": user_id},
                name="/v1/plans/[id]/confirm",
            )


class StepShape(LoadTestShape):
    """Ступени нагрузки: число одновременных пользователей и длительность каждой ступени."""

    stages = tuple(int(users) for users in os.environ.get("LOAD_STAGES", "1,5,10,25,50").split(","))
    stage_seconds = int(os.environ.get("LOAD_STAGE_SECONDS", "60"))

    def tick(self) -> tuple[int, float] | None:
        stage = int(self.get_run_time() // self.stage_seconds)
        if stage >= len(self.stages):
            return None
        users = self.stages[stage]
        return users, users
