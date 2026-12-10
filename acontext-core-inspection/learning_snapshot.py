import asyncio
import hashlib
import json
from contextlib import contextmanager
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Response

from preference_controls import authorize

router = APIRouter()
MAX_ROWS = 4096
MAX_BYTES = 8 * 1024 * 1024
active_snapshots = {}


@contextmanager
def snapshot_scope(project_id, space_id, user_kek):
    reference = uuid4()
    active_snapshots[reference] = (UUID(str(project_id)), UUID(str(space_id)), user_kek)
    try:
        yield str(reference)
    finally:
        active_snapshots.pop(reference, None)


async def read_rows(project_id, space_id):
    from sqlalchemy import text
    from acontext_core.infra.db import DB_CLIENT

    async with DB_CLIENT.sessionmaker() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        await db.execute(text("SET LOCAL statement_timeout = '4s'"))
        rows = await db.execute(text("""
            WITH limited AS (
                SELECT skill.id, skill.name, skill.description, artifact.path, artifact.filename,
                       link.id IS NOT NULL AND disk.id IS NULL AS invalid_link,
                       artifact.asset_meta->>'mime' AS mime,
                       artifact.asset_meta->>'sha256' AS sha256,
                       CASE WHEN lower(artifact.filename) ~ '\\.(md|markdown)$'
                                  AND artifact.asset_meta->>'mime' IN ('text/markdown','text/plain')
                            THEN artifact.asset_meta->>'content' END AS content
                FROM learning_spaces space
                LEFT JOIN learning_space_skills link ON link.learning_space_id = space.id
                LEFT JOIN agent_skills skill ON skill.id = link.skill_id AND skill.project_id = space.project_id
                LEFT JOIN disks disk ON disk.id = skill.disk_id AND disk.project_id = space.project_id
                LEFT JOIN artifacts artifact ON artifact.disk_id = disk.id
                WHERE space.id = :space_id AND space.project_id = :project_id
                ORDER BY skill.id, artifact.path, artifact.filename
                LIMIT :row_limit
            ), sized AS (
                SELECT *, sum(octet_length(row_to_json(limited)::text)) OVER () AS bytes
                FROM limited
            )
            SELECT id, name, description, path, filename, mime, sha256, bytes, invalid_link, content
            FROM sized WHERE bytes <= :byte_limit
            UNION ALL
            SELECT NULL, NULL, NULL, NULL, NULL, NULL, NULL, max(bytes), false, NULL
            FROM sized HAVING max(bytes) > :byte_limit
            ORDER BY id, path, filename
        """), {
            "space_id": space_id, "project_id": project_id,
            "row_limit": MAX_ROWS + 1, "byte_limit": MAX_BYTES,
        })
        return rows.mappings().all()


def serialize_snapshot(rows, user_kek, decode_content):
    if not rows:
        raise HTTPException(404)
    if len(rows) > MAX_ROWS or rows[0]["bytes"] > MAX_BYTES:
        raise HTTPException(413, "Learning snapshot exceeds limit")
    skills = {}
    for row in rows:
        if row["invalid_link"]:
            raise ValueError("Invalid learning space link")
        if row["id"] is None:
            continue
        skill_id = str(row["id"])
        skill = skills.setdefault(skill_id, {
            "id": skill_id, "name": row["name"], "description": row["description"] or "", "files": [],
        })
        if row["filename"] is None:
            continue
        path = f'{row["path"].strip("/")}/{row["filename"]}'.lstrip("/")
        if not row["mime"] or not path:
            raise ValueError("Invalid artifact metadata")
        file = {"path": path, "mime": row["mime"]}
        if row["content"] is not None and row["sha256"]:
            content = decode_content(row["content"], user_kek)
            if hashlib.sha256(content.encode()).hexdigest() != row["sha256"]:
                raise ValueError("Invalid artifact digest")
            file["content"] = content
        skill["files"].append(file)
    result = json.dumps(list(skills.values()), ensure_ascii=False, separators=(",", ":")).encode()
    if len(result) > MAX_BYTES:
        raise HTTPException(413, "Learning snapshot exceeds limit")
    return result


@router.get("/internal/learning-snapshots/{space_id}")
async def snapshot(
    space_id: UUID,
    authorization: str | None = Header(default=None),
    snapshot_reference: str | None = Header(default=None),
):
    authorize(authorization)
    try:
        reference = UUID(snapshot_reference or "")
    except ValueError:
        raise HTTPException(404) from None
    scope = active_snapshots.get(reference)
    if scope is None or scope[1] != space_id:
        raise HTTPException(404)
    from acontext_core.service.data.artifact import decode_content

    try:
        async with asyncio.timeout(6):
            rows = await read_rows(scope[0], space_id)
            result = serialize_snapshot(rows, scope[2], decode_content)
            if active_snapshots.get(reference) is not scope:
                raise HTTPException(404)
            return Response(result, media_type="application/json", headers={"Cache-Control": "no-store"})
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Learning snapshot unavailable") from None
