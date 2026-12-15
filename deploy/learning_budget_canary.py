"""Run inside the candidate on an internal Docker network with disposable stores.

Only the object store and the private relay are fixtures. Exercise real Core MQ
deliveries, drain, tool execution, SQL storage, Redis claims and usage callbacks.
Use fresh pgvector/pgvector:pg16, redis:7.4 and rabbitmq:4-management with
network aliases tap139-private-pg, tap139-private-redis and tap139-private-mq2.
Use disposable trust auth for Postgres and fixture/fixture for RabbitMQ. Mount
the script read-only at /app/replay.py and run /app/.venv/bin/python replay.py.
"""
import asyncio
import base64
import json
import os
from pathlib import Path
from uuid import uuid4

os.environ.update(
    CONFIG_FILE_PATH="/dev/null", OTEL_ENABLED="false", LLM_API_KEY="fixture",
    LLM_BASE_URL="http://127.0.0.1:8086/internal/private-acu/llm/v1",
    LLM_RESPONSE_TIMEOUT="300", LLM_SIMPLE_MODEL="gpt-6.1-sol", LLM_SDK="openai",
    ACU_LEARNING_EVENT_URL="http://127.0.0.1:8086/events", ACU_LEARNING_EVENT_TOKEN="fixture",
    ACU_USAGE_REPORT_URL="http://127.0.0.1:8086/usage", ACU_USAGE_REPORT_TOKEN="fixture",
    REDIS_URL="redis://tap139-private-redis:6379",
    MQ_URL="amqp://fixture:fixture@tap139-private-mq2:5672/",
    DATABASE_URL="postgresql://postgres@tap139-private-pg:5432/postgres",
)

from aiohttp import web
from sqlalchemy import select, text

import usage_ledger
import learning_budget
from deployment import ConsumerLifecycle
from acontext_core.infra.db import DB_CLIENT, init_database
from acontext_core.infra.async_mq import MQ_CLIENT, publish_mq
from acontext_core.infra.s3 import S3_CLIENT
from acontext_core.schema import orm
from acontext_core.schema.mq.learning import SkillLearnTask
from acontext_core.service.skill_learner import EX, RK
from acontext_core.service.data.agent_skill import create_skill
from acontext_core.service.data.learning_space import add_skill_to_learning_space


# Measured Writer round intervals including tool and transport time. The ninth
# response was never requested in the incident and is synthetic in both cases.
WRITER_MS = (29260, 13606, 225404, 86564, 13334, 85655, 12219, 113919)
assert sum(WRITER_MS) == 579961
ORIGINAL = "---\nname: original\ndescription: Fixture\n---\nprevious-rule\n"


class ReplayClock:
    """Advance only Core's handler and SDK timers, keeping AMQP heartbeats real."""
    def __init__(self):
        self.now = 0
        self.timers = {}

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def get_running_loop(self):
        return self

    def time(self):
        return self.now

    def timeout_at(self, deadline):
        return self.Timer(self.timers, deadline)

    class Timer:
        def __init__(self, timers, deadline):
            self.timers, self.timer = timers, asyncio.timeout(None)
            self.reschedule(deadline)

        async def __aenter__(self):
            await self.timer.__aenter__()
            return self

        async def __aexit__(self, *exc):
            self.timers.pop(self.timer)
            return await self.timer.__aexit__(*exc)

        def when(self):
            return self.timers[self.timer]

        def reschedule(self, deadline):
            self.timers[self.timer] = deadline

    async def advance(self, seconds):
        self.now += seconds
        for timer, deadline in self.timers.items():
            if self.now >= deadline:
                timer.reschedule(0)
        await asyncio.sleep(0)


async def visible_files(body):
    async with DB_CLIENT.get_session_context() as db:
        rows = await db.execute(select(orm.AgentSkill.name, orm.Artifact.filename, orm.Artifact.asset_meta)
                                .join(orm.AgentSkill, orm.AgentSkill.disk_id == orm.Artifact.disk_id)
                                .where(orm.AgentSkill.project_id == body.project_id))
        return {(name, filename): meta["content"] for name, filename, meta in rows}


async def seed():
    async with DB_CLIENT.get_session_context() as db:
        project = orm.Project(secret_key_hmac=uuid4().hex, secret_key_hash_phc="fixture")
        db.add(project)
        await db.flush()
        space = orm.LearningSpace(project_id=project.id)
        session = orm.Session(project_id=project.id)
        db.add_all([space, session])
        await db.flush()
        task = orm.Task(session_id=session.id, project_id=project.id, order=1,
                        data={"task_description": "fixture"}, status="success")
        db.add_all([task, orm.LearningSpaceSession(learning_space_id=space.id, session_id=session.id)])
        await db.flush()
        db.add(orm.Message(session_id=session.id, task_id=task.id, role="user", parts_asset_meta={
            "bucket": "fixture", "s3_key": "fixture", "etag": "fixture", "sha256": "fixture",
            "mime": "application/json", "size_b": 1,
        }))
        os.environ["ACU_FILM_LEARNING_SPACE_ID"] = str(space.id)
        return SkillLearnTask(project_id=project.id, session_id=session.id, task_id=task.id)


async def main():
    await init_database()
    await usage_ledger.install()
    body = await seed()
    images = ["data:image/png;base64," + base64.b64encode(bytes([i]) * n).decode()
              for i, n in enumerate((131071, 102847))]
    artifact = "---\nname: tapnow-replay\ndescription: Synthetic fixture\n---\nfixture-rule\n"
    objects = {}
    initial_files = {("original", "SKILL.md"): ORIGINAL}
    short_calls = []
    think = ("report_thinking", {"thinking": "fixture"})
    get = ("get_skill_file", {"skill_name": "original", "file_path": "SKILL.md"})
    rounds = [
        [think], [get],
        [("create_skill", {"skill_md_content": artifact}),
         ("create_skill_file", {"skill_name": "tapnow-replay", "file_path": "learning-review.json", "content": "{}"})],
        [("get_skill_file", {"skill_name": "tapnow-replay", "file_path": "SKILL.md"})], [think],
        [("str_replace_skill_file", {"skill_name": skill, "file_path": "SKILL.md", "old_string": old,
                                    "new_string": "updated-rule"})
         for skill, old in (("original", "previous-rule"), ("tapnow-replay", "fixture-rule"))],
        [think], [get], [("finish", {})],
    ]
    calls, events, usage = [], [], []
    started, resume, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    late, release_late, duplicate = asyncio.Event(), asyncio.Event(), asyncio.Event()
    mode = "success"
    attempts = 0
    requests = 0
    ordinary = False
    clock = ReplayClock()
    learning_budget.asyncio = clock

    async def download(key, **kwargs):
        return json.dumps([{"type": "text", "text": "fixture-feedback"}] + [
            {"type": "image", "meta": {"url": image}} for image in images
        ]).encode()

    async def upload(key, data, **kwargs):
        objects[key] = data
        if mode == "writer-upload-failure" and len(objects) == 3:
            raise RuntimeError("Injected object store failure")
        return {"ETag": "fixture"}

    async def delete(key):
        objects.pop(key, None)

    S3_CLIENT.download_object = download
    S3_CLIENT.upload_object = upload
    S3_CLIENT.delete_object = delete
    process = MQ_CLIENT._process_message_with_tracing

    async def observe_ack(config, message):
        await process(config, message)
        if mode == "duplicate":
            duplicate.set()

    MQ_CLIENT._process_message_with_tracing = observe_ack

    async def relay(request):
        nonlocal attempts, requests
        assert request.headers["Authorization"] == "Bearer fixture"
        data = await request.json()
        if request.path.endswith("/tapnow-session"):
            assert data == {"sessionId": str(body.session_id),
                            "learningSpaceId": os.environ["ACU_FILM_LEARNING_SPACE_ID"]}
            attempts += 1
            if mode == "lookup-failure":
                assert not events
                return web.json_response({}, status=503)
            if ordinary:
                assert "learning_failed" not in events
                return web.json_response({"enabled": False})
            return web.json_response({"enabled": True, "model": "gpt-6.2-sol", "effort": "high",
                                      "learningTimeoutHeader": mode != "writer-legacy"})
        if request.path == "/usage":
            usage.append(data)
            return web.json_response({})
        if request.path == "/events":
            events.append(data["event_type"])
            if events[-1] in ("learning_failed", "skill_write_completed"):
                done.set()
            return web.json_response({})
        assert request.path.endswith("/chat/completions")
        assert request.headers["x-opencode-session"] == str(body.session_id)
        assert data["model"] == "gpt-6.1-sol"
        from acontext_core.llm.prompt import acu_learning_prompts as prompts
        system = data["messages"][0]
        template = prompts.FILM_SKILL_LEARNER_PROMPT if calls else prompts.FILM_DISTILLATION_PROMPT
        assert system["role"] == "system"
        if ordinary:
            assert system["content"] == template
        else:
            assert "transfer_test" in system["content"] and "counter_condition" in system["content"]
            assert all(block not in system["content"] for block in (
                prompts._FILM_REVIEW_EXAMPLE, prompts._FILM_DECISION_EXAMPLES, prompts._FILM_WRITER_EXAMPLES))
        if mode == "success" and len(calls) <= 1 and Path("/templates").is_dir():
            name = "writer.txt" if calls else "distill.txt"
            with (Path("/templates") / name).open("x") as output:
                output.write(system["content"])
        requests += 1
        batch = None
        if mode == "ordinary-timeout":
            await clock.advance(97)
            return web.json_response({}, status=504)
        if not calls:
            parts = data["messages"][-1]["content"]
            assert [p["image_url"]["url"] for p in parts if p["type"] == "image_url"] == images
            assert "fixture-feedback" in parts[0]["text"]
            started.set()
            await resume.wait()
            if not ordinary:
                await clock.advance(238.760 if mode.startswith("writer-") else 261 if mode == "late" else 152.626)
            if mode == "late":
                await release_late.wait()
                late.set()
            claim = dict.fromkeys(("topic", "applies_when", "prefer", "avoid", "why", "example_ref"), "fixture")
            name, args = "report_film_learning_claims", {
                "experience_id": "fixture", "evidence_summary": "fixture", "claims": [claim]}
        elif mode.startswith("writer-"):
            index = len(calls) - 1
            assert await visible_files(body) == initial_files
            assert len(objects) == 1
            if index < len(WRITER_MS):
                assert "x-acu-learning-timeout-ms" not in request.headers
                await clock.advance(WRITER_MS[index] / 1000)
            else:
                assert index == 8 and "updated-rule" in data["messages"][-1]["content"]
                limit = int(request.headers["x-acu-learning-timeout-ms"])
                assert limit in (205038, 205039)
                short_calls.append(limit)
                if mode == "writer-timeout":
                    await clock.advance(limit / 1000)
                    return web.json_response({}, status=504)
                await clock.advance(10)
            batch = rounds[index]
            name, args = batch[0]
        else:
            name, args = [("report_thinking", {"thinking": "fixture"}),
                          ("create_skill", {"skill_md_content": artifact}), ("finish", {})][len(calls)-1]
        calls.append(name)
        return web.json_response({
            "id": str(uuid4()), "created": 1, "model": "fixture-alias", "object": "chat.completion",
            "acu_profile": {"model_id": "gpt-6.2-sol", "execution_profile_id": "fixture-profile"},
            "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10},
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "tool_calls": [{"type": "function", "id": str(uuid4()),
                "function": {"name": action, "arguments": json.dumps(params)}}
                for action, params in batch or [(name, args)]]}}],
        })

    app = web.Application()
    app.router.add_post("/{path:.*}", relay)
    server = web.AppRunner(app)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", 8086).start()
    lifecycle = ConsumerLifecycle(MQ_CLIENT, usage_ledger.ledger)
    await lifecycle.activate()
    await publish_mq(EX.learning_skill, RK.learning_skill_distill, body.model_dump_json())
    await asyncio.wait_for(started.wait(), 30)
    drain = asyncio.create_task(lifecycle.drain())
    while lifecycle.accepting:
        await asyncio.sleep(.01)
    assert not drain.done()
    resume.set()
    await drain
    assert events == ["distillation_completed"] and len(usage) == 1, (events, len(usage))
    await lifecycle.activate()
    await asyncio.wait_for(done.wait(), 30)
    await lifecycle.drain()
    assert events == ["distillation_completed", "skill_write_started", "skill_write_completed"], events
    assert len(usage) == len(calls) == len({u["ledger_id"] for u in usage}) == 4
    assert all(u["model"] == "gpt-6.2-sol" and u["execution_profile_id"] == "fixture-profile"
               and u["learning_space_id"] == os.environ["ACU_FILM_LEARNING_SPACE_ID"]
               and u["session_id"] == str(body.session_id) for u in usage)
    mode = "duplicate"
    await lifecycle.activate()
    await publish_mq(EX.learning_skill, RK.learning_skill_distill, body.model_dump_json())
    await asyncio.wait_for(duplicate.wait(), 30)
    await lifecycle.drain()
    assert len(usage) == requests == 4 and len(events) == 3 and attempts == 2
    async with DB_CLIENT.get_session_context() as db:
        status = await db.scalar(select(orm.LearningSpaceSession.status).where(
            orm.LearningSpaceSession.session_id == body.session_id))
        assert status == "completed", status
        saved = (await db.scalars(select(orm.Artifact.asset_meta).join(
            orm.AgentSkill, orm.AgentSkill.disk_id == orm.Artifact.disk_id).where(
            orm.AgentSkill.project_id == body.project_id))).one()
        assert saved["content"] == artifact and objects[saved["s3_key"]] == artifact.encode()
        assert await db.scalar(text("SELECT count(*) FROM acontext_llm_usage_ledger WHERE session_id=:id"),
                               {"id": str(body.session_id)}) == 4
    success = dict(events=list(events), calls=list(calls), usage=len(usage), rules=1,
                   latencyMs=152626, images=len(images), duplicateCalls=requests-4)
    for mode in ("late", "lookup-failure", "ordinary-timeout", "ordinary-success",
                 "writer-legacy", "writer-timeout", "writer-upload-failure", "writer-success"):
        ordinary = mode.startswith("ordinary")
        attempts = requests = 0
        events.clear()
        usage.clear()
        calls.clear()
        done.clear()
        body = await seed()
        if mode.startswith("writer-"):
            short_calls.clear()
            objects.clear()
            async with DB_CLIENT.get_session_context() as db:
                skill, err = (await create_skill(db, body.project_id, ORIGINAL)).unpack()
                assert not err
                await add_skill_to_learning_space(db, os.environ["ACU_FILM_LEARNING_SPACE_ID"], skill.id)
        await lifecycle.activate()
        await publish_mq(EX.learning_skill, RK.learning_skill_distill, body.model_dump_json())
        await asyncio.wait_for(done.wait(), 90)
        if mode == "late":
            release_late.set()
            await asyncio.wait_for(late.wait(), 10)
        await lifecycle.drain()
        if mode.startswith("writer-"):
            ok = mode == "writer-success"
            assert events == success["events"][:2] + ["skill_write_completed" if ok else "learning_failed"], events
            assert requests == (9 if mode == "writer-legacy" else 10), (mode, requests)
            assert len(short_calls) == requests - 9
            assert len(usage) == len({u["ledger_id"] for u in usage}) == requests - int(mode == "writer-timeout")
            files = await visible_files(body)
            if ok:
                assert files == {("original", "SKILL.md"): ORIGINAL.replace("previous-rule", "updated-rule"),
                                 ("tapnow-replay", "SKILL.md"): artifact.replace("fixture-rule", "updated-rule"),
                                 ("tapnow-replay", "learning-review.json"): "{}"}
            else:
                assert files == initial_files and len(objects) == 1, (mode, len(files), len(objects))
            async with DB_CLIENT.get_session_context() as db:
                status = await db.scalar(select(orm.LearningSpaceSession.status).where(
                    orm.LearningSpaceSession.session_id == body.session_id))
                assert status == ("completed" if ok else "failed")
            success[mode] = dict(status=status, files=len(files), usage=len(usage), relayMs=list(short_calls))
            continue
        if mode == "ordinary-success":
            assert events == success["events"] and requests == len(usage) == 4, (events, requests, len(usage))
            assert all(u["model"] == "gpt-6.1-sol" for u in usage)
            success[mode] = dict(events=list(events), usage=len(usage), model=usage[0]["model"])
            continue
        assert events == ["learning_failed"] and not usage, (events, len(usage))
        expected = {"late": (1, 1), "lookup-failure": (2, 0), "ordinary-timeout": (2, 2)}
        assert (attempts, requests) == expected[mode], (attempts, requests)
        async with DB_CLIENT.get_session_context() as db:
            status = await db.scalar(select(orm.LearningSpaceSession.status).where(
                orm.LearningSpaceSession.session_id == body.session_id))
            assert status == "failed", status
            assert not await db.scalar(select(orm.AgentSkill.id).where(orm.AgentSkill.project_id == body.project_id))
        success[mode] = dict(status=status, events=list(events), probes=attempts, requests=requests, usage=len(usage))
    await lifecycle.stop()
    await usage_ledger.ledger.close()
    await server.cleanup()
    print(json.dumps({**success, **lifecycle.snapshot()}))


if __name__ == "__main__":
    asyncio.run(main())
