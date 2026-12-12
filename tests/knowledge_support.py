"""Course command payloads, mirroring the single-purpose checkbox contract."""

from linguaflow.knowledge.permissions import LEGACY_RECIPIENT


def permission(worker, *, model_target=LEGACY_RECIPIENT, **change):
    return dict(operation='permission', model_target=model_target, session_id=worker.item['id'],
                course_id=worker.manifest['course_id'], **change)
