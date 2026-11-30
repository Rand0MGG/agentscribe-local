"""Exclusive file ownership; understand live legacy QLockFile owners on upgrade."""
import errno
import os
import socket
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import psutil

from .os_lock import exclusive_lock
from .storage_io import Directory, identity, remove_owned


class _GuardBusy(BlockingIOError):
    pass


class FileLock:
    def __init__(self, path):
        self.path = Path(path)
        self.identity = None

    def setStaleLockTime(self, _milliseconds):
        # Age alone never revokes an active recording or a slow migration.
        pass

    @contextmanager
    def _guard(self, wait=0):
        # A persistent OS-locked sidecar serializes reclaim/create/unlink. Never
        # unlink this inode: waiters must continue to share the same lock.
        with self.path.with_name(self.path.name + ".guard").open("a+b") as stream, ExitStack() as guard:
            deadline = time.monotonic() + wait
            while True:
                try:
                    guard.enter_context(exclusive_lock(stream))
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise _GuardBusy(*exc.args) from exc
                    time.sleep(.005)
            yield

    def _acquire(self):
        try:
            stream = self.path.open("xb")
        except FileExistsError:
            # Unknown, incomplete and foreign-host locks are deliberately retained.
            try:
                stat = self.path.stat()
                rows = self.path.read_text().splitlines()
                if len(rows) < 3 or rows[2] != socket.gethostname() or int(rows[0]) <= 0:
                    return False
                if psutil.pid_exists(int(rows[0])) or self.path.stat().st_ino != stat.st_ino:
                    return False
                self.path.unlink()
            except (OSError, ValueError, UnicodeError):
                return False
            return self._acquire()
        created = None
        try:
            with stream:
                created = os.fstat(stream.fileno())
                stream.write(f"{os.getpid()}\n{psutil.Process().name()}\n{socket.gethostname()}\n".encode())
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            # The guard is still held. A failure closing the stream is also a failed acquisition.
            if created is not None:
                with Directory(self.path.parent) as directory:
                    remove_owned(directory, self.path.name, identity(created))
            raise
        self.identity = created.st_ino
        return True

    def tryLock(self, milliseconds=0):
        if self.identity is not None:
            return False
        deadline = time.monotonic() + milliseconds / 1000
        while True:
            try:
                with self._guard():
                    if self._acquire():
                        return True
            except _GuardBusy:
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(.01)

    @property
    def locked(self):
        return self.identity is not None

    def unlock(self):
        if self.identity is not None:
            # Readers also take the guard: do not delete while another process
            # inspects the owner with a Windows handle that denies deletion.
            # Only guard contention is retried, briefly; real unlink errors
            # still retain ownership and propagate to the recovery workflow.
            try:
                with self._guard(wait=.25):
                    if self.path.stat().st_ino == self.identity:
                        self.path.unlink()
            except FileNotFoundError:
                pass
            self.identity = None

    def __del__(self):
        self.unlock()
