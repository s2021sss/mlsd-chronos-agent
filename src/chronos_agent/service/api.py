"""HTTP API сервиса. Запуск: `uvicorn chronos_agent.service.api:app`.

Ручки `/v1/*` вызывает Telegram-бот и нагрузочный тест, они требуют заголовок
`X-Api-Token`. `/oauth/callback` открывает браузер пользователя после входа в Google.
`/health` и `/metrics` нужны для проверки живости и мониторинга.

Ручки синхронные: FastAPI выполняет их в пуле потоков, а агент и клиент Google работают
синхронно. Размер пула задаёт `CHRONOS_WORKER_THREADS`, он ограничивает число сообщений,
которые обрабатываются одновременно (раздел 4.3).
"""

from __future__ import annotations

import hmac
import logging
import os
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated

import anyio
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field

from chronos_agent.agent.loop import Agent
from chronos_agent.common.llm import LLM
from chronos_agent.service.core import (
    BotReply,
    ChronosService,
    GoogleCalendars,
    MemoryCalendars,
    NotConnected,
)
from chronos_agent.service.google_api import OAuthClient
from chronos_agent.service.log_setup import configure_logging
from chronos_agent.service.settings import Settings
from chronos_agent.service.storage import Storage
from chronos_agent.service.stub_llm import LATENCY_SOURCE, StubLLM, load_latencies

DEFAULT_WORKER_THREADS = 40
TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_SEND_ATTEMPTS = 3
TELEGRAM_SEND_TIMEOUT_SECONDS = 5
TELEGRAM_RETRY_PAUSE_SECONDS = 1
STUB_SEED = 20261216
# Раздел 3.3: ограничения вычислений на одно сообщение. Самый длинный ответ модели с
# рассуждением на dev и test занял 3 620 токенов, лимит оставляет двукратный запас.
AGENT_MAX_OUTPUT_TOKENS = 8192
# Агент не начинает новый шаг после 60 с. Последний вызов может занять ещё до двух таймаутов
# по 30 с (вызов и повтор), поэтому бот ждёт API 150 с (`bot.API_TIMEOUT_SECONDS`).
AGENT_DEADLINE_SECONDS = 60

MESSAGES = Counter("chronos_messages_total", "Обработанные сообщения по исходу", ["kind"])
DECISIONS = Counter("chronos_decisions_total", "Решения по плану", ["action", "kind"])
MESSAGE_SECONDS = Histogram(
    "chronos_message_seconds",
    "Время обработки сообщения, включая агента и снимок календаря",
    buckets=(0.5, 1, 2, 4, 6, 8, 10, 12, 15, 20, 30, 60),
)

log = logging.getLogger("chronos.api")


class MessageIn(BaseModel):
    user_id: int
    text: str = Field(min_length=1, max_length=4000)


class DecisionIn(BaseModel):
    user_id: int


class MoveIn(BaseModel):
    user_id: int
    item_index: int = Field(ge=0)
    start: str


class ReplyOut(BaseModel):
    kind: str
    text: str
    plan_id: str | None
    url: str | None
    items: list[dict]
    moves: list[dict]


def _out(reply: BotReply) -> ReplyOut:
    return ReplyOut(
        kind=reply.kind,
        text=reply.text,
        plan_id=reply.plan_id,
        url=reply.url,
        items=reply.items,
        moves=reply.moves,
    )


def hashed_user(user_id: int, salt: str) -> str:
    """Идентификатор пользователя для логов: в логах не должно быть id Telegram (раздел 4.6).

    HMAC с секретом, а не просто хеш: id Telegram это число из небольшого диапазона, и хеш
    без секрета восстанавливается перебором.

    Args:
        user_id: id пользователя Telegram.
        salt: секрет сервиса, здесь `CHRONOS_API_TOKEN`.
    """
    return hmac.new(salt.encode(), str(user_id).encode(), sha256).hexdigest()[:12]


def current_service(request: Request) -> ChronosService:
    return request.app.state.service


ServiceDependency = Annotated[ChronosService, Depends(current_service)]


def build_service(settings: Settings, http: httpx.Client) -> ChronosService:
    storage = Storage(settings.database_path, settings.token_key)
    if settings.calendar_backend == "google":
        client = OAuthClient.from_file(
            settings.google_client_secret_file, settings.google_redirect_uri
        )
        calendars = GoogleCalendars(storage, client, http)
    else:
        calendars = MemoryCalendars(settings.memory_timezone)
    agent = Agent(
        model=settings.model,
        thinking=settings.thinking,
        max_output_tokens=AGENT_MAX_OUTPUT_TOKENS,
        deadline_seconds=AGENT_DEADLINE_SECONDS,
    )
    if settings.llm_backend == "stub":
        agent.llm = StubLLM(load_latencies(LATENCY_SOURCE), seed=STUB_SEED)
    else:
        agent.llm = LLM(
            settings.model,
            cache_dir=None,
            purpose="service",
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=1,
        )
    return ChronosService(storage, calendars, agent, clock=lambda: datetime.now(UTC))


def create_app(
    settings_loader: Callable[[], Settings],
    service_builder: Callable[[Settings, httpx.Client], ChronosService],
) -> FastAPI:
    """Приложение FastAPI. Настройки и сервис создаются при старте, тесты подменяют оба."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = settings_loader()
        threads = int(os.environ.get("CHRONOS_WORKER_THREADS", DEFAULT_WORKER_THREADS))
        anyio.to_thread.current_default_thread_limiter().total_tokens = threads
        http = httpx.Client(timeout=20)
        app.state.settings = settings
        app.state.http = http
        app.state.service = service_builder(settings, http)
        yield
        http.close()

    app = FastAPI(title="Chronos Agent", lifespan=lifespan)

    def user_tag(user_id: int) -> str:
        return hashed_user(user_id, app.state.settings.api_token)

    def check_token(request: Request, x_api_token: str = Header(default="")) -> None:
        if x_api_token != request.app.state.settings.api_token:
            raise HTTPException(status_code=401, detail="неверный X-Api-Token")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/messages", dependencies=[Depends(check_token)])
    def post_message(body: MessageIn, chronos: ServiceDependency) -> ReplyOut:
        started = time.perf_counter()
        reply = chronos.handle_message(body.user_id, body.text)
        elapsed = time.perf_counter() - started
        MESSAGE_SECONDS.observe(elapsed)
        MESSAGES.labels(reply.kind).inc()
        log.info(
            "message user=%s kind=%s seconds=%.2f", user_tag(body.user_id), reply.kind, elapsed
        )
        return _out(reply)

    @app.post("/v1/users/{user_id}/connect", dependencies=[Depends(check_token)])
    def connect(user_id: int, chronos: ServiceDependency) -> ReplyOut:
        url = chronos.calendars.connect_url(user_id)
        if url is None:
            return ReplyOut(
                kind="status",
                text="Календарь уже подключён.",
                plan_id=None,
                url=None,
                items=[],
                moves=[],
            )
        return ReplyOut(
            kind="connect",
            text="Подключите Google Calendar по ссылке:",
            plan_id=None,
            url=url,
            items=[],
            moves=[],
        )

    def decision(action: str):
        def handler(plan_id: str, body: DecisionIn, chronos: ServiceDependency):
            reply = getattr(chronos, action)(body.user_id, plan_id)
            DECISIONS.labels(action, reply.kind).inc()
            log.info(
                "%s user=%s plan=%s kind=%s", action, user_tag(body.user_id), plan_id, reply.kind
            )
            return _out(reply)

        return handler

    for action in ("confirm", "cancel", "edit"):
        app.post(
            f"/v1/plans/{{plan_id}}/{action}",
            dependencies=[Depends(check_token)],
            response_model=ReplyOut,
        )(decision(action))

    @app.post("/v1/plans/{plan_id}/move", dependencies=[Depends(check_token)])
    def move_plan(plan_id: str, body: MoveIn, chronos: ServiceDependency) -> ReplyOut:
        reply = chronos.move(body.user_id, plan_id, body.item_index, body.start)
        DECISIONS.labels("move", reply.kind).inc()
        log.info("move user=%s plan=%s kind=%s", user_tag(body.user_id), plan_id, reply.kind)
        return _out(reply)

    @app.post("/v1/reminders/claim", dependencies=[Depends(check_token)])
    def claim_reminders(chronos: ServiceDependency) -> list[dict]:
        return chronos.claim_due_reminders()

    @app.get("/oauth/callback", response_class=HTMLResponse)
    def oauth_callback(
        request: Request, state: str = "", code: str = "", error: str = ""
    ) -> HTMLResponse:
        chronos: ChronosService = request.app.state.service
        if error or not code or not isinstance(chronos.calendars, GoogleCalendars):
            return HTMLResponse(
                "<p>Вход не выполнен. Вернитесь в Telegram и нажмите /start.</p>", status_code=400
            )
        try:
            user_id = chronos.calendars.finish_connect(state, code)
        except NotConnected as exc:
            return HTMLResponse(f"<p>{exc}</p>", status_code=400)
        notified = _notify(
            request.app.state.settings.telegram_bot_token,
            request.app.state.http,
            user_id,
            user_tag(user_id),
            "Google Calendar подключён. Напишите, что запланировать.",
        )
        log.info("connected user=%s notified=%s", user_tag(user_id), notified)
        return HTMLResponse("<p>Готово, Google Calendar подключён. Вернитесь в Telegram.</p>")

    return app


def _notify(
    bot_token: str | None, http: httpx.Client, user_id: int, user_log_tag: str, text: str
) -> bool:
    """Отправляет пользователю сообщение от имени бота, повторяя попытку при сетевой ошибке.

    Args:
        user_log_tag: идентификатор пользователя для лога из `hashed_user`.

    Returns:
        True, если Telegram принял сообщение. Ошибка не пробрасывается: страница OAuth
        должна открыться, даже если Telegram недоступен.
    """
    if bot_token is None:
        return False
    for attempt in range(1, TELEGRAM_SEND_ATTEMPTS + 1):
        try:
            response = http.post(
                f"{TELEGRAM_API}/bot{bot_token}/sendMessage",
                json={"chat_id": user_id, "text": text},
                timeout=TELEGRAM_SEND_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            return True
        except httpx.HTTPError as exc:
            log.warning(
                "не удалось отправить сообщение в Telegram user=%s попытка=%d ошибка=%s",
                user_log_tag,
                attempt,
                type(exc).__name__,
            )
            if attempt < TELEGRAM_SEND_ATTEMPTS:
                time.sleep(TELEGRAM_RETRY_PAUSE_SECONDS)
    return False


def _settings_from_environment() -> Settings:
    configure_logging()
    return Settings.from_env(os.environ)


app = create_app(_settings_from_environment, build_service)
