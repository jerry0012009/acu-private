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
import time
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
from deployment import ConsumerLifecycle
from acontext_core.infra.db import DB_CLIENT, init_database
from acontext_core.infra.async_mq import MQ_CLIENT, publish_mq
from acontext_core.infra.s3 import S3_CLIENT
from acontext_core.schema import orm
from acontext_core.schema.mq.learning import SkillLearnTask
from acontext_core.service.skill_learner import EX, RK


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
    calls, events, usage = [], [], []
    started, resume, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    late, release_late, duplicate = asyncio.Event(), asyncio.Event(), asyncio.Event()
    mode = "success"
    attempts = 0
    requests = 0
    ordinary = False
    loop = asyncio.get_running_loop()
    offset = 0
    loop.time = lambda: time.monotonic() + offset

    async def download(key, **kwargs):
        return json.dumps([{"type": "text", "text": "fixture-feedback"}] + [
            {"type": "image", "meta": {"url": image}} for image in images
        ]).encode()

    async def upload(key, data, **kwargs):
        objects[key] = data
        return {"ETag": "fixture"}

    S3_CLIENT.download_object = download
    S3_CLIENT.upload_object = upload

    async def relay(request):
        nonlocal offset, attempts, requests
        assert request.headers["Authorization"] == "Bearer fixture"
        data = await request.json()
        if request.path.endswith("/tapnow-session"):
            assert data == {"sessionId": str(body.session_id),
                            "learningSpaceId": os.environ["ACU_FILM_LEARNING_SPACE_ID"]}
            attempts += 1
            if mode == "duplicate":
                duplicate.set()
            if mode == "lookup-failure":
                assert not events
                return web.json_response({}, status=503)
            if ordinary:
                assert "learning_failed" not in events
                return web.json_response({"enabled": False})
            return web.json_response({"enabled": True, "model": "gpt-6.2-sol", "effort": "high"})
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
        requests += 1
        if mode == "ordinary-timeout":
            offset += 97
            await lifecycle.channels[0].get_exchange(EX.learning_skill)
            return web.json_response({}, status=504)
        if not calls:
            parts = data["messages"][-1]["content"]
            assert [p["image_url"]["url"] for p in parts if p["type"] == "image_url"] == images
            assert "fixture-feedback" in parts[0]["text"]
            started.set()
            await resume.wait()
            # Keep RabbitMQ heartbeats live while advancing the SDK deadline.
            steps = (87, 87, 87) if mode == "late" else (76, 76.626)
            for step in () if ordinary else steps:
                offset += step
                await lifecycle.channels[0].get_exchange(EX.learning_skill)
            if mode == "late":
                await release_late.wait()
                late.set()
            claim = dict.fromkeys(("topic", "applies_when", "prefer", "avoid", "why", "example_ref"), "fixture")
            name, args = "report_film_learning_claims", {
                "experience_id": "fixture", "evidence_summary": "fixture", "claims": [claim]}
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
                "function": {"name": name, "arguments": json.dumps(args)}}]}}],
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
    assert len(usage) == requests == 4 and len(events) == 3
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
    for mode in ("late", "lookup-failure", "ordinary-timeout", "ordinary-success"):
        ordinary = mode.startswith("ordinary")
        attempts = requests = 0
        events.clear()
        usage.clear()
        calls.clear()
        done.clear()
        body = await seed()
        await lifecycle.activate()
        await publish_mq(EX.learning_skill, RK.learning_skill_distill, body.model_dump_json())
        await asyncio.wait_for(done.wait(), 330)
        if mode == "late":
            release_late.set()
            await asyncio.wait_for(late.wait(), 10)
        await lifecycle.drain()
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
