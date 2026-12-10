import hashlib
import json
import unittest
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException

from learning_snapshot import active_snapshots, serialize_snapshot, snapshot, snapshot_scope


class LearningSnapshotTest(unittest.IsolatedAsyncioTestCase):
    def row(self, content):
        return {
            "id": "skill", "name": "Example", "description": "", "path": "/",
            "filename": "SKILL.md", "mime": "text/markdown", "content": content,
            "sha256": hashlib.sha256(content.encode()).hexdigest(), "bytes": 100,
            "invalid_link": False,
        }

    def test_verified_cache_and_fallback(self):
        row = self.row("original")
        decode = lambda content, key: content
        files = lambda record: json.loads(serialize_snapshot([record], None, decode))[0]["files"]
        self.assertEqual(files(row), [{"path": "SKILL.md", "mime": "text/markdown", "content": "original"}])
        self.assertEqual(files({**row, "content": None}), [{"path": "SKILL.md", "mime": "text/markdown"}])
        with self.assertRaises(ValueError):
            files({**row, "content": "changed"})
        with self.assertRaises(ValueError):
            files({**row, "invalid_link": True})
        with self.assertRaises(HTTPException) as error:
            files({**row, "bytes": 9 * 1024 * 1024})
        self.assertEqual(error.exception.status_code, 413)

    async def test_reference_requires_auth_and_bound_space_and_expires(self):
        space = UUID(int=1)
        other = UUID(int=2)
        project = UUID(int=3)
        with patch.dict("os.environ", {"ACU_LEARNING_EVENT_TOKEN": "fixture"}):
            with snapshot_scope(project, space, b"key") as reference:
                self.assertEqual(active_snapshots[UUID(reference)], (project, space, b"key"))
                for requested, auth, code in ((space, None, 403), (other, "Bearer fixture", 404)):
                    with self.assertRaises(HTTPException) as error:
                        await snapshot(requested, auth, reference)
                    self.assertEqual(error.exception.status_code, code)
            with self.assertRaises(HTTPException) as error:
                await snapshot(space, "Bearer fixture", reference)
            self.assertEqual(error.exception.status_code, 404)
