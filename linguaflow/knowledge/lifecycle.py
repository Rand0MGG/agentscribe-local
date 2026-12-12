"""Course attachment and cancellation shared by both desktop clients."""
from pathlib import Path

from .rendering import NATIVE_SUFFIXES
from .session import has_notes_grant, read_manifest


class KnowledgeState:
    """Current worker state, including status events between partial views."""
    def __init__(self):
        self.view = {}
        self.busy = False

    def reset(self):
        self.view.clear()
        self.busy = False

    def receive(self, value):
        if isinstance(value.get('busy'), bool):
            self.busy = value['busy']
            self.view['busy'] = self.busy
        if value.get('type') in ('disconnected', 'idle'):
            self.busy = False
            self.view['busy'] = False
        if value.get('type') == 'view':
            self.view.update(value)
            return dict(self.view)
        return value


def should_attach(library, item, *, enabled, force=False):
    return bool(enabled and item and (force or has_notes_grant(read_manifest(library, item['id']))))


def import_operation(path):
    return 'native_import' if Path(path).suffix.lower() in NATIVE_SUFFIXES else 'import'


def cancel_task(client, operation):
    # Renderer imports still need owned process-tree cleanup. Native imports
    # can consume cancel on the worker loop and acknowledge after the parser exits.
    if operation == 'import':
        if not client.close():
            raise ValueError('课程后台仍在退出，请稍后重试。')
        client.report_disconnected()
        return True
    return client.send('cancel')
