"""Backend transport for one owned knowledge process; no API/SQLite work on the UI thread."""
import json
import subprocess
from collections import deque
from dataclasses import asdict
from threading import Condition, Thread
from uuid import uuid4

from ..events import Connection, Owner, Signal, Timer, WaitLoop
from ..process_platform import close_process_transport, start_worker, stop_worker
from ..runtime_paths import knowledge_python, python_environment, resource_root
from .lifecycle import KnowledgeState, import_operation


class KnowledgeClient(Owner):
    changed = Signal(dict)
    _received = Signal(str, dict)
    _closed = Signal(str)
    closed = Signal()
    closing_changed = Signal(bool)

    def __init__(self, parent=None, *, state=None):
        super().__init__(parent)
        self.state = state if state is not None else KnowledgeState()
        self.process = None
        self.worker_job = None
        self.epoch = ''
        self.identifier = ''
        self.operation = ''
        self.pending = deque()
        self.condition = Condition()
        self.threads = []
        self.closing = False
        self.close_job = None
        self.close_error = ''
        self.disconnected = False
        self._received.connect(self._deliver, Connection.Queued)
        self._closed.connect(self._finish_close, Connection.Queued)

    def _deliver(self, epoch, value):
        if epoch == self.epoch:
            self.state.receive(value)
            if value.get('operation'):
                self.operation = value['operation']
            if value['type'] == 'disconnected':
                self.disconnected = True
            self.changed.emit(value)

    @property
    def connected(self):
        return not self.disconnected and self.process is not None and self.process.poll() is None

    def report_disconnected(self):
        if self.disconnected:
            return
        self.disconnected = True
        self.state.receive({'type': 'disconnected', 'busy': False})
        self.changed.emit({'type': 'disconnected', 'message': '课程后台已停止，请重新连接；未保存的术语仍保留。',
                           'busy': False})

    def open(self, library, item, captions=None, *, directory_identity):
        if self.connected and self.identifier == item['id']:
            self.send('view')
            return
        if not self.close():
            return
        epoch = self.epoch = uuid4().hex
        self.state.reset()
        self.disconnected = False
        self.identifier = item['id']
        # Provider SDKs also accept environment-supplied Authorization, project and custom headers.
        # A registered endpoint must only receive credentials from its own connection.
        environment = {key: value for key, value in python_environment().items()
                       if not key.upper().startswith(('OPENAI_', 'DEEPSEEK_'))}
        self.process, self.worker_job = start_worker(
            knowledge_python(), 'linguaflow.knowledge.worker',
            cwd=resource_root(), env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1)
        process = self.process
        def read():
            try:
                for line in process.stdout:
                    if epoch != self.epoch:
                        break
                    if len(line) > 12 * 1024**2:
                        raise ValueError('课程显示数据过大，请拆分课程。')
                    self._received.emit(epoch, json.loads(line))
            except (OSError, ValueError):
                pass
            finally:
                if epoch == self.epoch:
                    self._received.emit(epoch, {'type': 'disconnected',
                        'message': '课程后台已停止，请重新连接；未保存的术语仍保留。', 'busy': False})
        def write():
            try:
                while True:
                    with self.condition:
                        self.condition.wait_for(lambda: self.pending or epoch != self.epoch)
                        if epoch != self.epoch:
                            return
                        value = self.pending.popleft()
                    process.stdin.write(json.dumps(value, ensure_ascii=False) + '\n')
                    process.stdin.flush()
            except (OSError, ValueError):
                self._received.emit(epoch, {'type': 'disconnected',
                    'message': '课程后台连接已中断，请重新连接；未保存的术语仍保留。', 'busy': False})
        self.threads = [Thread(target=read, daemon=True), Thread(target=write, daemon=True)]
        try:
            for thread in self.threads:
                thread.start()
        except RuntimeError:
            self.threads = [thread for thread in self.threads if thread.ident is not None]
            self.close()
            raise
        self.send('open', root=str(library.root), identifier=item['id'], folder_id=item['folder'], epoch=epoch,
                  directory_identity=directory_identity,
                  live=None if captions is None else [asdict(caption) for caption in captions])

    def send(self, operation, **value):
        if not self.connected:
            if operation not in ('caption', 'saved', 'view'):
                self.report_disconnected()
            return False
        if operation in ('import', 'preview', 'extract', 'notes', 'organize', 'question', 'chat'):
            self.operation = import_operation(value['path']) if operation == 'import' else operation
            self.state.receive({'type': 'status', 'busy': True})
        command = {'operation': operation, **value}
        with self.condition:
            if operation in ('caption', 'saved', 'view'):
                self.pending = deque(row for row in self.pending if not (
                    row['operation'] == operation and (operation != 'caption' or row['caption']['id'] == value['caption']['id'])))
            self.pending.append(command)
            self.condition.notify()
        return True

    def observe(self, caption):
        self.send('caption', caption=asdict(caption))

    def saved(self, captions, final=False):
        self.send('saved', captions=[asdict(caption) for caption in captions], final=final)

    def close(self):
        """Reap resources off the UI thread; dispatch backend events until safe to proceed.

        Return False on reentry/timeout/error so callers cannot mutate files
        while the old worker may still use them. Closing invalidates replies first.
        """
        if self.closing:
            return False
        process = self.process
        threads = self.threads
        job = self.worker_job
        with self.condition:
            self.epoch = self.identifier = self.operation = ''
            self.pending.clear()
            self.condition.notify_all()
        if process is None and not threads and job is None:
            self.state.reset()
            return True
        # Keep one resource owner throughout cleanup, including failures/retries.
        self.closing, self.close_error = True, ''
        # Closing invalidates the epoch, so the reader's eventual EOF cannot
        # notify editors still displaying this recording.
        self.report_disconnected()
        self.closing_changed.emit(True)
        def reap():
            error = ''
            try:
                stop_worker(process, job, threads, timeout=2, kill_timeout=5, force=True)
                close_process_transport(process, threads, timeout=1,
                    error='课程通信线程未退出，已保留资源，请稍后重试关闭。')
            except Exception as exc:
                error = f'课程后台清理失败：{exc}'
            finally:
                self._closed.emit(error)
        self.close_job = Thread(target=reap, daemon=True)
        loop, timer = WaitLoop(), Timer()
        timer.setSingleShot(True)
        self.closed.connect(loop.quit)
        timer.timeout.connect(loop.quit)
        timer.start(10000)
        try:
            try:
                self.close_job.start()
            except RuntimeError as exc:
                self.close_job, self.closing = None, False
                self.close_error = f'无法启动课程清理任务：{exc}'
                self.closing_changed.emit(False)
                return False
            loop.exec()
            return not self.closing and not self.close_error
        finally:
            timer.stop()
            self.closed.disconnect(loop.quit)

    def _finish_close(self, error):
        self.close_job.join()
        self.close_job = None
        self.closing, self.close_error = False, error
        if not error:
            self.state.reset()
            self.process, self.threads = None, []
            self.worker_job = None
        self.closing_changed.emit(False)
        if error:
            self.changed.emit({'type': 'error', 'message': error, 'busy': False})
        self.closed.emit()
