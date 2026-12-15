import asyncio
import sys
import unittest
from contextlib import nullcontext
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx

import learning_budget as budget


class LearningBudgetTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = NS(llm_base_url="http://relay/internal/private-acu/llm/v1/",
                         llm_api_key="fixture", llm_sdk="openai", mq_default_message_ttl_seconds=604800)
        self.client = NS(set=AsyncMock(return_value=True), get=AsyncMock(return_value=None))
        self.body = NS(session_id="session", task_id="task", project_id="project")
        self.enterContext(patch.dict(sys.modules, {
            "acontext_core.env": NS(DEFAULT_CORE_CONFIG=self.config),
            "acontext_core.infra.redis": NS(REDIS_CLIENT=NS(get_client_context=lambda: nullcontext(self.client))),
            "acontext_core.llm.prompt.acu_learning_prompts": NS(is_film_space=lambda space: space == "film"),
            "acontext_core.telemetry.log": NS(get_wide_event=dict),
        }))

    async def test_only_exact_policy_from_private_route(self):
        policy = dict(enabled=True, model=budget.MODEL, effort="high")
        for status, payload, expected in [(200, policy, True), (200, {"enabled": False}, False),
                                          (404, {}, False), (200, {**policy, "enabled": 1}, None),
                                          (200, {**policy, "model": "foreign"}, None)]:
            response = httpx.Response(status, json=payload, request=httpx.Request("POST", "http://relay"))
            with patch.object(httpx.AsyncClient, "post", return_value=response) as post:
                if expected is None:
                    with self.assertRaises(ValueError):
                        await budget.authorized(self.config, "s", "l")
                else:
                    self.assertIs(await budget.authorized(self.config, "s", "l"), expected)
                post.assert_awaited_once_with("http://relay/internal/private-acu/tapnow-session",
                                              headers={"Authorization": "Bearer fixture"},
                                              json={"sessionId": "s", "learningSpaceId": "l"})
        self.config.llm_base_url = "https://elsewhere/v1"
        with patch.object(httpx.AsyncClient, "post") as post:
            self.assertFalse(await budget.authorized(self.config, "s", "l"))
            post.assert_not_awaited()

    async def test_concurrent_users_keep_their_own_deadlines_model_and_attribution(self):
        async def handler(body, space):
            self.assertTrue(await budget.begin(body, space))
            await asyncio.sleep(0)
            delivery = budget._delivery.get()
            create = AsyncMock()
            await budget.complete(create, timeout=300, model="ordinary")
            create.assert_awaited_once_with(timeout=260 if space == "film" else 300, model="ordinary")
            selected = budget.usage_model("ordinary", {"model_id": budget.MODEL})
            self.assertEqual(selected, budget.MODEL if space == "film" else "ordinary")
            self.assertEqual(budget.usage_model("ordinary", {"model_id": "unverified"}), "ordinary")
            self.assertEqual(budget.usage_context({}), {"learning_space_id": "film"} if space == "film" else {})
            self.assertEqual(delivery.timer.when() - delivery.started, 330 if space == "film" else 96)

        config = NS(queue_name=budget.DISTILL, timeout=96, max_retries=1, handler=handler)
        with patch.object(budget, "authorized", return_value=True) as lookup:
            await asyncio.gather(*(budget.run_handler(config, self.body, space, 0) for space in ("film", "account")))
            lookup.assert_awaited_once()
        self.assertEqual(config.timeout, 96)
        self.assertFalse(budget.trusted())

    async def test_writer_reserves_full_call_and_receipt_and_does_not_retry(self):
        create = AsyncMock()

        async def handler(body, message):
            self.assertTrue(await budget.begin(body, "film"))
            delivery = budget._delivery.get()
            self.assertEqual(delivery.timer.when() - delivery.started, 840)
            self.assertGreater(budget.lock_ttl(240), 840)
            delivery.timer.reschedule(asyncio.get_running_loop().time() + 294)
            await budget.complete(create, timeout=300)

        config = NS(queue_name=budget.WRITER, timeout=600, handler=handler, max_retries=1)
        with patch.object(budget, "authorized", return_value=True), patch.object(budget, "terminal_failure") as failed:
            await budget.run_handler(config, self.body, None, 0)
            failed.assert_awaited_once()
            self.assertIsInstance(failed.await_args.args[-1], TimeoutError)
        self.assertEqual(config.timeout, 600)
        self.assertEqual(budget.lock_ttl(240), 240)
        create.assert_not_awaited()

    async def test_ordinary_timeout_only_fails_on_final_attempt(self):
        config = NS(queue_name=budget.DISTILL, timeout=.01, max_retries=1,
                    handler=AsyncMock(side_effect=TimeoutError))
        with patch.object(budget, "terminal_failure") as failed:
            for attempt in (0, 1):
                with self.assertRaises(TimeoutError):
                    await budget.run_handler(config, self.body, None, attempt)
                self.assertEqual(failed.await_count, attempt)

    async def test_redelivery_receipt_and_abandoned_claim_never_replay(self):
        self.client.set.return_value = False
        self.client.get.return_value = "done"
        async def handler(body, message):
            self.assertFalse(await budget.begin(body, "film"))

        config = NS(queue_name=budget.WRITER, timeout=600, max_retries=1, handler=handler)
        with patch.object(budget, "authorized", return_value=True), patch.object(budget, "terminal_failure") as failed:
            await budget.run_handler(config, self.body, NS(redelivered=True), 0)
            failed.assert_not_awaited()
            self.client.get.return_value = "10"
            await budget.run_handler(config, self.body, NS(redelivered=True), 0)
            failed.assert_awaited_once()
            self.assertIsInstance(failed.await_args.args[-1], TimeoutError)

    async def test_redelivery_on_rollback_and_disabled_session(self):
        paid = AsyncMock()

        async def handler(body, message):
            if await budget.begin(body, "film"):
                await budget.complete(paid, timeout=96)

        config = NS(queue_name=budget.DISTILL, timeout=96, max_retries=1, handler=handler)
        for status, payload in ((404, {}), (200, {"enabled": False})):
            response = httpx.Response(status, json=payload, request=httpx.Request("POST", "http://relay"))
            with self.subTest(status=status), patch.object(budget, "terminal_failure") as failed, \
                    patch.object(httpx.AsyncClient, "post", return_value=response):
                paid.reset_mock()
                for claim in ("done", "10"):
                    self.client.get.return_value = claim
                    await budget.run_handler(config, self.body, NS(redelivered=True), 0)
                    paid.assert_not_awaited()
                failed.assert_awaited_once()
                self.client.get.return_value = None
                await budget.run_handler(config, self.body, NS(redelivered=True), 0)
                paid.assert_awaited_once_with(timeout=96)

    async def test_writer_elapsed_579_961s_and_minimum_remaining(self):
        loop = asyncio.get_running_loop()
        now = loop.time()
        create = AsyncMock()
        delivery = budget.Delivery(budget.WRITER, asyncio.timeout_at(now + 840), now, trusted=True)
        token = budget._delivery.set(delivery)
        self.addCleanup(budget._delivery.reset, token)
        response = httpx.Response(200, request=httpx.Request("POST", "http://relay"), json={
            "enabled": True, "model": budget.MODEL, "effort": "high", "learningTimeoutHeader": True,
        })
        with patch.object(httpx.AsyncClient, "post", return_value=response):
            self.assertTrue(await budget.authorized(self.config, "session", "film"))
        with patch.object(loop, "time", return_value=now + 579.961):
            await budget.complete(create, timeout=300, extra_headers={"x-opencode-session": "session"})
            kwargs = create.await_args.kwargs
            self.assertEqual(kwargs["extra_headers"]["x-opencode-session"], "session")
            relay = int(kwargs["extra_headers"]["x-acu-learning-timeout-ms"])
            self.assertIn(relay, (205038, 205039))
            self.assertEqual(kwargs["timeout"], relay / 1000 + 20)
        with patch.object(loop, "time", return_value=now + 775.001), self.assertRaises(TimeoutError):
            await budget.complete(create, timeout=300)
        create.assert_awaited_once()
