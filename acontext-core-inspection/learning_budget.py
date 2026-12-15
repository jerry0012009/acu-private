"""Per-delivery learning deadlines. Only the private relay can opt a session in."""
import asyncio
import time
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx


DISTILL = "learning.skill.distill.entry"
WRITER = "learning.skill.agent.entry"
LIMITS = {DISTILL: 330, WRITER: 840}
SDK_SECONDS = 260  # Private relay terminates at 240s.
RELAY_MARGIN = 20
MIN_RELAY_MS = 10_000
RECEIPT_SECONDS = 35  # 20s learning callback, DB commit and MQ publish/unlock.
MODEL = "gpt-6.2-sol"


@dataclass
class Delivery:
    queue: str
    timer: asyncio.Timeout
    started: float
    space: object = None
    trusted: bool = False
    claim: str | None = None
    redelivered: bool = False
    timeout_header: bool = False
    writer_committed: bool = False


_delivery = ContextVar("learning_delivery", default=None)


def trusted():
    delivery = _delivery.get()
    return bool(delivery and delivery.trusted)


async def authorized(config, session, space):
    base = urlsplit(config.llm_base_url or "")
    if (config.llm_sdk != "openai" or not config.llm_api_key or
            base.path.rstrip("/") != "/internal/private-acu/llm/v1"):
        return False
    url = base._replace(path="/internal/private-acu/tapnow-session", query="", fragment="").geturl()
    async with asyncio.timeout(5), httpx.AsyncClient(timeout=5, trust_env=False) as client:
        response = await client.post(
            url, headers={"Authorization": f"Bearer {config.llm_api_key}"},
            json={"sessionId": str(session), "learningSpaceId": str(space)},
        )
        if response.status_code == 404:  # Previous Router release.
            return False
        response.raise_for_status()
        policy = response.json()
        if isinstance(policy, dict) and policy.get("enabled") is False:
            return False
        if (isinstance(policy, dict) and policy.get("enabled") is True and
                policy.get("model") == MODEL and policy.get("effort") == "high"):
            delivery = _delivery.get()
            if delivery is not None:
                delivery.timeout_header = policy.get("learningTimeoutHeader") is True
            return True
        raise ValueError("Invalid private learning policy")


async def begin(body, space):
    from acontext_core.env import DEFAULT_CORE_CONFIG as config
    from acontext_core.infra.redis import REDIS_CLIENT
    from acontext_core.llm.prompt.acu_learning_prompts import is_film_space
    from acontext_core.telemetry.log import get_wide_event

    delivery = _delivery.get()
    if delivery is None:
        return True
    delivery.space = space
    key = f"acu.tapnow.{delivery.queue}.{body.project_id}.{space}.{body.session_id}.{body.task_id}"
    # A previous claim survives policy changes, a Router rollback and even a
    # change of configured film space. It can suppress work, never grant it.
    if delivery.redelivered or is_film_space(space):
        async with REDIS_CLIENT.get_client_context() as client:
            previous = await client.get(key)
            if previous is not None:
                if delivery.redelivered:
                    return await wait_for_receipt(delivery, client, key, previous)
                get_wide_event()["tapnow_claimed"] = False
                return False
    if not is_film_space(space) or not await authorized(config, body.session_id, space):
        return True

    # Never extend a shared consumer config. The clock includes lookup time.
    async with REDIS_CLIENT.get_client_context() as client:
        until = int(time.time()) + LIMITS[delivery.queue] + RECEIPT_SECONDS
        if await client.set(key, str(until), nx=True, ex=config.mq_default_message_ttl_seconds):
            delivery.claim = key
            delivery.trusted = True
            delivery.timer.reschedule(delivery.started + LIMITS[delivery.queue])
        elif delivery.redelivered:
            return await wait_for_receipt(delivery, client, key, await client.get(key))
    get_wide_event()["tapnow_claimed"] = bool(delivery.claim)
    return bool(delivery.claim)


async def wait_for_receipt(delivery, client, key, previous):
    delivery.timer.reschedule(delivery.started + LIMITS[delivery.queue] + RECEIPT_SECONDS + 5)
    while previous != "done":
        if previous is None or int(previous) <= time.time():
            raise InterruptedDelivery("Interrupted learning delivery")
        await asyncio.sleep(1)
        previous = await client.get(key)
    return False


class InterruptedDelivery(TimeoutError):
    pass


async def run_handler(config, body, message, attempt):
    if config.queue_name not in LIMITS:
        return await asyncio.wait_for(config.handler(body, message), timeout=config.timeout)

    from acontext_core.telemetry.log import get_wide_event

    started = asyncio.get_running_loop().time()
    timer = asyncio.timeout_at(started + config.timeout)
    delivery = Delivery(config.queue_name, timer, started,
                        redelivered=getattr(message, "redelivered", False))
    token = _delivery.set(delivery)
    try:
        async with timer:
            await config.handler(body, message)
    except Exception as error:
        # A paid request or a committed tool may already exist. Never replay it.
        exhausted = delivery.trusted or isinstance(error, InterruptedDelivery)
        if not exhausted and attempt < config.max_retries:
            raise
        await terminal_failure(body, delivery, error)
        if not exhausted:
            raise
        get_wide_event()["learning_terminal_failure"] = type(error).__name__
    finally:
        _delivery.reset(token)
    if delivery.claim:
        from acontext_core.infra.redis import REDIS_CLIENT

        try:
            async with REDIS_CLIENT.get_client_context() as client:
                await client.set(delivery.claim, "done", xx=True, keepttl=True)
        except Exception:
            get_wide_event()["learning_receipt_missing"] = True


async def terminal_failure(body, delivery, error):
    from acontext_core.env import LOG
    from acontext_core.infra.db import DB_CLIENT
    from acontext_core.schema.session.learning_space import SessionStatus, TERMINAL_STATUSES
    from acontext_core.service.data import learning_space as LS
    from acontext_core.service.learning_events import report_learning_event

    stage = "distillation" if delivery.queue == DISTILL else "skill_write"
    space = delivery.space
    try:
        async with asyncio.timeout(10), DB_CLIENT.get_session_context() as db:
            row, _ = (await LS.get_learning_space_for_session(db, body.session_id)).unpack()
            if not row or row.status in TERMINAL_STATUSES:
                return
            if (delivery.redelivered and not delivery.claim and delivery.queue == DISTILL and
                    row.status in (SessionStatus.SKILL_WRITING, SessionStatus.QUEUED)):
                return
            if space is not None and row.learning_space_id != space:
                return
            space = row.learning_space_id
            await LS.update_session_status(db, body.session_id, SessionStatus.FAILED)
    except Exception:
        LOG.error("acu.learning_status_failed", session_id=str(body.session_id), stage=stage)
    if space is not None:
        await report_learning_event(
            "learning_failed", body.session_id, space, task_id=body.task_id,
            payload={"stage": stage, "error": type(error).__name__},
        )


async def complete(create, *, timeout, **kwargs):
    if not trusted():
        return await create(timeout=timeout, **kwargs)
    # Only a Router advertising the shorter single-shot deadline may receive a
    # partial round. The SDK wall clock always covers the relay plus transport.
    loop = asyncio.get_running_loop()
    delivery = _delivery.get()
    now = loop.time()
    remaining = delivery.timer.when() - now - RECEIPT_SECONDS
    seconds = SDK_SECONDS
    if remaining < SDK_SECONDS:
        relay_ms = int((remaining - RELAY_MARGIN) * 1000)
        if delivery.queue != WRITER or not delivery.timeout_header or relay_ms < MIN_RELAY_MS:
            raise TimeoutError("Insufficient learning budget for another relay call")
        kwargs["extra_headers"] = {**(kwargs.get("extra_headers") or {}),
                                   "x-acu-learning-timeout-ms": str(relay_ms)}
        seconds = relay_ms / 1000 + RELAY_MARGIN
    deadline = now + seconds
    async with asyncio.timeout_at(deadline):
        response = await create(timeout=seconds, **kwargs)
    if loop.time() >= deadline:
        raise TimeoutError("Late learning response")
    return response


def usage_model(requested, profile):
    if trusted() and profile.get("model_id") == MODEL:
        return MODEL
    return requested


def usage_context(context):
    if trusted():
        return {**context, "learning_space_id": str(_delivery.get().space)}
    return context


def writer_committed():
    delivery = _delivery.get()
    return bool(delivery and delivery.writer_committed)


def lock_ttl(default):
    return LIMITS[WRITER] + RECEIPT_SECONDS if trusted() else default


async def acquire_lock(acquire, *args, **kwargs):
    # Wait here instead of giving a privileged payload to another writer's
    # pending batch. The MQ timer bounds contention as well as the agent loop.
    while True:
        acquired = await acquire(*args, **kwargs)
        if acquired or not trusted():
            return acquired
        await asyncio.sleep(1)
