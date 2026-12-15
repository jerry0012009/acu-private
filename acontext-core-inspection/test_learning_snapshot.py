import hashlib
import json
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from fastapi import HTTPException

from learning_snapshot import MAX_BYTES, MAX_ROWS, active_snapshots, serialize_snapshot, snapshot, snapshot_scope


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

    def test_json_checks_decrypted_bytes_and_preserves_original_format(self):
        raw = ' { "name": "\\u4e2d", "n": 2.00 }\n'
        row = {**self.row(raw), "filename": "Review.JSON", "path": "/evidence/",
               "mime": 'Application/JSON; charset="UTF-8"', "content": "encrypted"}
        decode = Mock(return_value=raw)
        files = json.loads(serialize_snapshot([row], b"key", decode))[0]["files"]
        self.assertEqual(files, [{"path": "evidence/Review.JSON", "mime": row["mime"], "content": raw}])
        decode.assert_called_once_with("encrypted", b"key")
        decode.return_value = raw.strip()
        with self.assertRaisesRegex(ValueError, "digest"):
            serialize_snapshot([row], b"key", decode)
        for value in ("", "{bad", "NaN", "[Infinity]", "{} {}"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                invalid = {**self.row(value), "filename": "review.json", "mime": "application/json"}
                serialize_snapshot([invalid], None, lambda text, key: text)

    def test_metadata_only_does_not_decode(self):
        decode = Mock(side_effect=AssertionError("unexpected cache access"))
        for override in ({"content": None}, {"sha256": None}, {"sha256": ""}):
            row = {**self.row("{}"), "filename": "review.json", "mime": "application/json", **override}
            files = json.loads(serialize_snapshot([row], None, decode))[0]["files"]
            self.assertEqual(files, [{"path": "review.json", "mime": "application/json"}])

    def test_row_and_serialized_byte_limits(self):
        row = self.row("small")
        with self.assertRaises(HTTPException) as error:
            serialize_snapshot([row] * (MAX_ROWS + 1), None, Mock())
        self.assertEqual(error.exception.status_code, 413)
        # JSON escaping can put the response over the limit even with small SQL metadata.
        row = self.row('"' * (MAX_BYTES // 2))
        with self.assertRaises(HTTPException) as error:
            serialize_snapshot([row], None, lambda text, key: text)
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
