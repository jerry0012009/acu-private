"""Install the learning-only policy in both tracing branches of the pinned Core."""
from pathlib import Path


ROOT = Path("/app/acontext_core")


def patch(filename, changes):
    path = ROOT / filename
    source = path.read_text()
    for old, new in changes:
        if source.count(old) != 1:
            raise RuntimeError(f"Unexpected {filename} marker: {old[:80]!r}")
        source = source.replace(old, new, 1)
    source = "import learning_budget as budget\n" + source
    compile(source, str(path), "exec")
    path.write_text(source)


def dispatch(indent):
    return (
        f"await asyncio.wait_for(\n{indent}    config.handler(validated_body, message),\n"
        f"{indent}    timeout=config.timeout,\n{indent})",
        "await budget.run_handler(config, validated_body, message, retry_count)",
    )


patch("infra/async_mq.py", [dispatch(" " * 40), dispatch(" " * 36)])
patch("service/skill_learner.py", [
    ("        await LS.update_session_status(db_session, body.session_id, SessionStatus.DISTILLING)",
     "    if not await budget.begin(body, ls_session.learning_space_id):\n"
     "        return\n"
     "    async with DB_CLIENT.get_session_context() as db_session:\n"
     "        await LS.update_session_status(db_session, body.session_id, SessionStatus.DISTILLING)"),
    ('    lock_key = f"skill_learn.{body.learning_space_id}"',
     '    if not await budget.begin(body, body.learning_space_id):\n'
     '        return\n'
     '    lock_key = f"skill_learn.{body.learning_space_id}"'),
    ("    _l = await check_redis_lock_or_set(\n",
     "    _l = await budget.acquire_lock(\n        check_redis_lock_or_set,\n"),
    ("        ttl_seconds=DEFAULT_CORE_CONFIG.skill_learn_lock_ttl_seconds,",
     "        ttl_seconds=budget.lock_ttl(DEFAULT_CORE_CONFIG.skill_learn_lock_ttl_seconds),"),
    ("lock_ttl_seconds=DEFAULT_CORE_CONFIG.skill_learn_lock_ttl_seconds,",
     "lock_ttl_seconds=budget.lock_ttl(DEFAULT_CORE_CONFIG.skill_learn_lock_ttl_seconds),"),
    ('            async with DB_CLIENT.get_session_context() as db_session:\n                for sid in all_session_ids:',
     '            if budget.writer_committed():\n                return\n'
     '            async with DB_CLIENT.get_session_context() as db_session:\n                for sid in all_session_ids:'),
    ('        wide["agent_outcome"] = "error"',
     '        if budget.writer_committed():\n            raise\n        wide["agent_outcome"] = "error"'),
])
patch("llm/agent/skill_learner.py", [
    ("max_contexts = DEFAULT_CORE_CONFIG.skill_learn_max_contexts_per_agent_run",
     "max_contexts = 0 if budget.trusted() else DEFAULT_CORE_CONFIG.skill_learn_max_contexts_per_agent_run"),
    ("        while already_iterations < max_iterations:",
     "        from learning_writer import WriterEdits\n        edits = WriterEdits()\n"
     "        while already_iterations < max_iterations:"),
    ("            async with DB_CLIENT.get_session_context() as db_session:",
     "            async with edits.turn(DB_CLIENT) as db_session:"),
    ("                for tool_call in use_tools:",
     "                ctx = await edits.context(ctx)\n                for tool_call in use_tools:"),
    ("await tool.handler(ctx, tool_arguments)", "await edits.call(tool, ctx, tool_arguments)"),
    ("    except BaseException as e:",
     '        await edits.commit(DB_CLIENT, wide.get("session_id"))\n    except BaseException as e:'),
])
patch("service/data/artifact.py", [
    ("    response = await S3_CLIENT.upload_object(\n        s3_key, content_bytes,",
     "    from learning_writer import upload\n"
     "    s3_key, response = await upload(\n        S3_CLIENT, s3_key, content_bytes,"),
])
patch("llm/complete/openai_sdk.py", [
    ("await openai_async_client.chat.completions.create(",
     "await budget.complete(\n        openai_async_client.chat.completions.create,"),
    ('        model=model,\n        cached_tokens=',
     '        model=budget.usage_model(model, _acu_profile),\n        cached_tokens='),
])
if "max_retries=0," not in (ROOT / "llm/complete/clients.py").read_text().split("AsyncAnthropic(")[0]:
    raise RuntimeError("Private relay requires single-shot OpenAI calls")
