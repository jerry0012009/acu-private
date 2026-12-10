from pathlib import Path


def patch(path, marker, replacement):
    source = path.read_text()
    if source.count(marker) != 1:
        raise RuntimeError(f"Unexpected learning snapshot source in {path.name}")
    path.write_text(source.replace(marker, replacement, 1))


service = Path("/app/acontext_core/service/skill_learner.py")
patch(
    service,
    'task_id=body.task_id,\n        )\n        r = await SLC.run_skill_agent(',
    'task_id=body.task_id,\n            snapshot_context=(body.project_id, user_kek_bytes),\n'
    '        )\n        r = await SLC.run_skill_agent(',
)
patch(
    service,
    'task_id=body.task_id,\n                payload={"session_ids": [str(s) for s in all_session_ids]},',
    'task_id=body.task_id,\n                snapshot_context=(body.project_id, user_kek_bytes),\n'
    '                payload={"session_ids": [str(s) for s in all_session_ids]},',
)
