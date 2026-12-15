"""Keep trusted Writer edits private across model turns without holding a DB connection."""
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

from learning_budget import _delivery, trusted


_preview = ContextVar("writer_preview", default=False)
_uploads = ContextVar("writer_uploads", default=None)


async def upload(client, key, content, **kwargs):
    if _preview.get():
        return key, {}
    uploads = _uploads.get()
    if uploads is not None:
        # Never overwrite or clean up another transaction's content-addressed key.
        prefix, filename = key.rsplit("/", 1)
        key = f"{prefix}/{uuid4().hex}-{filename}"
        uploads.append((client, key))
    return key, await client.upload_object(key, content, **kwargs)


class WriterEdits:
    def __init__(self):
        self.active = trusted()
        self.initial = None
        self.history = []

    @asynccontextmanager
    async def turn(self, database):
        if not self.active:
            async with database.get_session_context() as session:
                yield session
            return
        # Closing this session rolls back all previews. Never wait for an LLM
        # while holding a row lock, a connection, or an open transaction.
        token = _preview.set(True)
        try:
            async with database.sessionmaker() as session:
                yield session
        finally:
            _preview.reset(token)

    async def context(self, ctx):
        if not self.active:
            return ctx
        if self.initial is None:
            self.initial = replace(ctx, db_session=None)
        return await self._replay(ctx.db_session)

    async def _replay(self, session):
        ctx = deepcopy(self.initial)
        ctx.db_session = session
        for handler, arguments, expected in self.history:
            result = await handler(ctx, arguments)
            actual, error = result.unpack()
            if error or actual != expected:
                raise RuntimeError("Writer tool result changed before commit")
        return ctx

    async def call(self, tool, ctx, arguments):
        result = await tool.handler(ctx, arguments)
        if self.active:
            value, error = result.unpack()
            if not error:
                self.history.append((tool.handler, arguments, value))
        return result

    async def commit(self, database, session_id):
        if not self.active:
            return
        from acontext_core.env import LOG
        from acontext_core.schema.session.learning_space import SessionStatus
        from acontext_core.service.data import learning_space as LS

        uploads = []
        token = _uploads.set(uploads)
        try:
            async with database.sessionmaker() as session:
                async with session.begin():
                    await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                    try:
                        if self.history:
                            await self._replay(session)
                        status = await LS.update_session_status(session, session_id, SessionStatus.COMPLETED)
                        status.raise_error()
                        await session.flush()
                    except BaseException:
                        # Only remove private uploads before COMMIT starts. An
                        # ambiguous commit must never lose a referenced object.
                        try:
                            async with asyncio.timeout(5):
                                for client, key in uploads:
                                    await client.delete_object(key)
                        except Exception:
                            LOG.warning("acu.writer_upload_cleanup_failed")
                        raise
                _delivery.get().writer_committed = True
        finally:
            _uploads.reset(token)
