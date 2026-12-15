"""Run as /app/check.py in the Core image on an internal Docker network.

Use a disposable pgvector/pgvector:pg16 with alias snapshot-pg and trust auth.
Only synthetic files are created. An optional empty /snapshots mount receives
the two synthetic responses for offline Router contract tests.
"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter
from uuid import uuid4

os.environ.update(
    CONFIG_FILE_PATH="/dev/null", LLM_API_KEY="fixture", OTEL_ENABLED="false",
    DATABASE_URL="postgresql://postgres@snapshot-pg:5432/postgres",
    ACU_LEARNING_EVENT_TOKEN="fixture",
)

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from acontext_core.infra.db import DB_CLIENT, init_database
from acontext_core.schema import orm
from acontext_core.service.data.artifact import encode_content
from learning_snapshot import MAX_BYTES, MAX_ROWS, router, snapshot_scope


def metadata(mime, content, key=None):
    return {"mime": mime, "content": encode_content(content, key),
            "sha256": hashlib.sha256(content.encode()).hexdigest()}


async def main():
    await init_database()
    key = os.urandom(32)
    expected = {}
    async with DB_CLIENT.get_session_context() as db:
        project = orm.Project(secret_key_hmac=uuid4().hex, secret_key_hash_phc="fixture")
        db.add(project)
        await db.flush()
        space = orm.LearningSpace(project_id=project.id)
        disks = [orm.Disk(project_id=project.id) for _ in range(73)]
        db.add_all([space, *disks])
        await db.flush()
        skills = [orm.AgentSkill(project_id=project.id, disk_id=disk.id,
                                 name=f"fixture-{i}", description=f"summary {i}")
                  for i, disk in enumerate(disks)]
        db.add_all(skills)
        await db.flush()
        for skill in skills:
            db.add(orm.LearningSpaceSkill(learning_space_id=space.id, skill_id=skill.id))

        def add(i, name, mime, content, encrypted=False):
            expected[skills[i].name, name] = (mime, content)
            db.add(orm.Artifact(disk_id=disks[i].id, path="/", filename=name,
                                asset_meta=metadata(mime, content, key if encrypted else None)))

        for i in range(73):
            add(i, "SKILL.md", "text/markdown", f"# Skill {i}\n" + "m" * 4096)
        for i in range(67):
            add(i, "evidence.md", "text/markdown; charset=utf-8", f"# Evidence {i}\n" + "e" * 4096, i == 0)
        for i in range(235):
            content = json.dumps({"index": i, "data": "\u4e2d" * 4680}, ensure_ascii=False)
            add(i % 73, f"review-{i}.json", "application/json", content, i == 0)

    app = FastAPI()
    app.include_router(router)
    url = f"/internal/learning-snapshots/{space.id}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        async def read(kek, project_id=project.id):
            with snapshot_scope(project_id, space.id, kek) as ref:
                headers = {"authorization": "Bearer fixture", "snapshot-reference": ref}
                response = await client.get(url, headers=headers)
            assert (await client.get(url, headers=headers)).status_code == 404
            return response

        assert (await read(key, uuid4())).status_code == 404
        mismatches = []
        for stage in ("before", "after"):
            if stage == "after":
                async with DB_CLIENT.get_session_context() as db:
                    for i in range(3):
                        file = await db.scalar(select(orm.Artifact).where(
                            orm.Artifact.disk_id == disks[i].id, orm.Artifact.filename == "SKILL.md"))
                        mime, original = expected[skills[i].name, "SKILL.md"]
                        updated = original + "\nrevision"
                        file.asset_meta = metadata(mime, updated)
                        expected[skills[i].name, "SKILL.md"] = (mime, updated)
            start = perf_counter()
            response = await read(key)
            elapsed = round(1000 * (perf_counter() - start))
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            assert len(response.content) <= MAX_BYTES
            skills_out = response.json()
            files = {(s["name"], f["path"]): (f["mime"], f.get("content"))
                     for s in skills_out for f in s["files"]}
            assert len(skills_out) == 73 and len(files) == 375
            assert all(s["description"] == "summary " + s["name"].split("-")[1] for s in skills_out)
            missing = sum(value is None for _, value in files.values())
            print(json.dumps(dict(stage=stage, files=len(files), missing=missing,
                                  bytes=len(response.content), elapsedMs=elapsed)), flush=True)
            if Path("/snapshots").is_dir():
                with Path(f"/snapshots/{stage}.json").open("xb") as output:
                    output.write(response.content)
            if files != expected:
                mismatches.append(stage)
        assert not mismatches, f"Snapshot text or MIME mismatch in {mismatches}"

        for wrong in (None, os.urandom(32)):
            result = await read(wrong)
            assert result.status_code == 503 and result.json() == {"detail": "Learning snapshot unavailable"}

        # Exercise the actual SQL predicate, including cached strings that must
        # not be sent to Router. Keep these out of the measured snapshots.
        supported = {
            "quoted.JSON": 'Application/JSON; CHARSET = "UTF-8"',
            "upper.MARKDOWN": "Text/Markdown;Charset=UTF-8",
            "plain.md": "text/plain",
        }
        fallback = {
            "wrong.json": "text/markdown", "wrong.md": "application/json",
            "binary.md": "application/octet-stream", "other.png": "application/json",
            "suffix.json": "application/jsonp", "vendor.json": "application/example+json",
            "unknown.md": "text/markdown; charset=unknown",
            "legacy.json": "application/json; charset=iso-8859-1",
            "double.md": "text/markdown; charset=utf-8; charset=utf-16",
            "extra.json": "application/json; charset=utf-8; extra=yes",
            "no-hash.json": "application/json", "object.json": "application/json",
        }
        async with DB_CLIENT.get_session_context() as db:
            for name, mime in (supported | fallback).items():
                meta = metadata(mime, "{}")
                if name == "no-hash.json":
                    del meta["sha256"]
                if name == "object.json":
                    meta["content"] = {}
                db.add(orm.Artifact(disk_id=disks[0].id, path="/nested/", filename=name, asset_meta=meta))
        result = await read(key)
        assert result.status_code == 200
        nested = {file["path"]: file for skill in result.json() for file in skill["files"]
                  if file["path"].startswith("nested/")}
        for name, mime in (supported | fallback).items():
            path = "nested/" + name
            want = {"path": path, "mime": mime}
            if name in supported:
                want["content"] = "{}"
            assert nested[path] == want, name

        for content, digest, status in (("{}", "0" * 64, 503), ("{", None, 503),
                                        (json.dumps("x" * MAX_BYTES), None, 413)):
            async with DB_CLIENT.get_session_context() as db:
                file = await db.scalar(select(orm.Artifact).where(
                    orm.Artifact.disk_id == disks[0].id, orm.Artifact.filename == "quoted.JSON"))
                meta = metadata(supported["quoted.JSON"], content)
                if digest:
                    meta["sha256"] = digest
                file.asset_meta = meta
            result = await read(key)
            assert result.status_code == status, result.status_code
            if status == 503:
                assert result.json() == {"detail": "Learning snapshot unavailable"}

        async with DB_CLIENT.get_session_context() as db:
            file = await db.scalar(select(orm.Artifact).where(
                orm.Artifact.disk_id == disks[0].id, orm.Artifact.filename == "quoted.JSON"))
            file.asset_meta = metadata(supported["quoted.JSON"], "{}")
            padding = MAX_ROWS - len(expected) - len(nested)
            db.add_all([orm.Artifact(disk_id=disks[0].id, path="/padding/", filename=f"{i}.bin",
                                     asset_meta={"mime": "application/octet-stream"}) for i in range(padding)])
        assert (await read(key)).status_code == 200
        async with DB_CLIENT.get_session_context() as db:
            db.add(orm.Artifact(disk_id=disks[0].id, path="/padding/", filename="extra.bin",
                                asset_meta={"mime": "application/octet-stream"}))
        assert (await read(key)).status_code == 413
    await DB_CLIENT.close()
    print("Snapshot checks passed")


if __name__ == "__main__":
    asyncio.run(main())
