"""Owned temporary writes and directory-bound storage operations."""
import ctypes
import errno
import hashlib
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


def identity(info):
    return [info.st_dev, info.st_ino]


def _version(info):
    # Renaming changes ctime on POSIX. These fields survive a name exchange.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)


def _file_version(info):
    # On Windows 3.12+ stat(path) reports creation time as ctime, but
    # fstat(fd) can report NT change time. Use the same clock for both.
    stamp = (getattr(info, 'st_birthtime_ns', info.st_ctime_ns)
             if os.name == 'nt' else info.st_ctime_ns)
    return (*_version(info), stamp)


class Directory:
    """Pin an unmapped directory; POSIX operations stay relative to its fd.

    Windows directory handles exclude delete sharing, preventing ancestor moves
    while path-based operations are in progress. Reparse points are rejected.
    """
    def __init__(self, path, *, outside=None):
        self.path = Path(path).absolute()
        self.fd = None
        self.handles = []
        try:
            if os.name == 'nt':
                from ctypes import wintypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                create = kernel.CreateFileW
                create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
                create.restype = wintypes.HANDLE
                self.create_file = create
                self.set_file_info = kernel.SetFileInformationByHandle
                self.set_file_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
                self.set_file_info.restype = wintypes.BOOL
                self.close_handle = kernel.CloseHandle
                self.close_handle.argtypes = [wintypes.HANDLE]
                for p in reversed([self.path, *self.path.parents]):
                    # Attribute-only handles do not enforce delete sharing.
                    # FILE_LIST_DIRECTORY makes the no-delete share effective.
                    handle = create(str(p), 0x81, 3, None, 3, 0x02200000, None)
                    if handle == ctypes.c_void_p(-1).value:
                        raise ctypes.WinError(ctypes.get_last_error())
                    self.handles.append(handle)
                    info = p.lstat()
                    self._check_outside(info, outside)
                    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                        raise OSError('保存目录包含快捷映射或已被替换。')
                self.info = self.path.stat()
            else:
                self.fd = os.open(self.path.anchor, os.O_RDONLY | os.O_DIRECTORY)
                if outside is not None:
                    self._check_outside(os.fstat(self.fd), outside)
                for part in self.path.parts[1:]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
                    os.close(self.fd)
                    self.fd = child
                    if outside is not None:
                        self._check_outside(os.fstat(child), outside)
                self.info = os.fstat(self.fd)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _check_outside(info, excluded):
        if excluded is not None and identity(info) == excluded:
            raise ValueError('请导出到录音库之外，避免覆盖录音或课程原件。')

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        for handle in reversed(self.handles):
            self.close_handle(handle)
        self.handles = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def name(self, name):
        if Path(name).name != str(name) or name in ('.', '..', ''):
            raise ValueError('无效的存储文件名')
        return self.path / name if self.fd is None else name

    def kwargs(self):
        return {} if self.fd is None else {'dir_fd': self.fd}

    def stat(self, name):
        return os.stat(self.name(name), follow_symlinks=False, **self.kwargs())

    def file_version(self, name):
        """Snapshot a selected regular file; an empty tuple means the name was free."""
        try:
            info = self.stat(name)
        except FileNotFoundError:
            return ()
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise OSError('请选择普通文件或新文件名导出。')
        return _file_version(info)

    def open(self, name, flags, mode=0o600):
        if self.fd is None:
            try:
                info = self.stat(name)
                if getattr(info, 'st_file_attributes', 0) & 0x400:
                    raise OSError('不通过快捷映射操作文件。')
            except FileNotFoundError:
                pass
        return os.open(self.name(name), flags | getattr(os, 'O_NOFOLLOW', 0), mode, **self.kwargs())

    def unlink(self, name, directory=False):
        (os.rmdir if directory else os.unlink)(self.name(name), **self.kwargs())

    def create_temporary(self, name):
        """Keep the export object owned through publication, not just its name."""
        if self.fd is not None:
            return self.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL)
        import msvcrt
        # READ | WRITE | DELETE, sharing reads only. Other handles cannot modify,
        # rename or delete this object before its owned handle publishes it.
        handle = self.create_file(str(self.name(name)), 0xC0010000, 1, None, 1, 0x80, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        except BaseException:
            self.close_handle(handle)
            raise

    @contextmanager
    def publish(self, source, target, stream, *, expected_file):
        """Retain the displaced file until the caller validates the published receipt."""
        if self.file_version(target) != expected_file:
            raise OSError('目标文件已变化，请重新选择导出位置。')
        owned = identity(os.fstat(stream.fileno()))
        if identity(self.stat(source)) != owned:
            raise OSError('临时文件已变化，导出未完成。')
        if not expected_file:
            if self.fd is None:
                self._rename_handle_exclusive(target, stream.fileno())
                stream.close()  # Open the published name for receipt verification.
            else:
                self.rename(source, target, exclusive=True)
            yield None
            return

        backup = source
        if self.fd is None:
            # ReplaceFileW opens its replacement with no sharing. Keep the writer
            # locked until here, then verify both objects left by the native call.
            backup = '.agentscribe-previous-' + uuid4().hex + '.tmp'
            stream.close()
            self._replace_windows(target, source, backup, expected_file)
        else:
            self.exchange(source, target)

        published = displaced = None
        try:
            published = _file_version(self.stat(target))
            displaced_info = self.stat(backup)
            displaced = _version(displaced_info)
            if displaced != expected_file[:-1]:
                raise OSError('目标文件已变化，请重新选择导出位置。')
            if list(published[:2]) != owned:
                raise OSError('发布文件已变化，请重新选择导出位置。')
            yield backup
            if self.file_version(target) != published:
                raise OSError('目标文件在核验期间发生变化，请重新选择导出位置。')
            if self.file_version(backup) != _file_version(displaced_info):
                raise OSError('原文件在导出期间发生变化，请重新选择导出位置。')
        except BaseException:
            try:
                if self.fd is None:
                    # A subsequent writer owns any different object at the public name.
                    self._restore_windows(backup, target, source, displaced or expected_file[:-1], published, owned)
                else:
                    if displaced is not None and tuple(identity(self.stat(backup))) != displaced[:2]:
                        raise OSError('保留的文件已被替换。')
                    try:
                        current = _file_version(self.stat(target))
                    except FileNotFoundError:
                        self.rename(backup, target, exclusive=True)
                    else:
                        if published is not None and current != published:
                            raise OSError('目标文件再次变化。')
                        self.exchange(backup, target)
            except OSError as exc:
                raise OSError(f'导出未完成，请检查目标文件和保留项：{self.path / backup}') from exc
            raise

    def _replace_windows(self, target, source, backup, expected):
        from ctypes import wintypes
        replace = ctypes.WinDLL('kernel32', use_last_error=True).ReplaceFileW
        replace.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                            wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
        replace.restype = wintypes.BOOL
        if replace(str(self.name(target)), str(self.name(source)), str(self.name(backup)), 0, None, None):
            return
        error = ctypes.get_last_error()
        if error == 1177:  # ERROR_UNABLE_TO_MOVE_REPLACEMENT_2: original already moved to backup.
            try:
                with self._movable_windows(backup) as previous:
                    if _version(os.fstat(previous.fileno())) != expected[:-1]:
                        raise OSError('保留的文件已变化。')
                    self._rename_handle_exclusive(target, previous.fileno())
            except OSError as exc:
                raise OSError(f'导出未完成，请检查保留项：{self.path / backup}') from exc
        if error in (1, 50, 120):  # INVALID_FUNCTION, NOT_SUPPORTED, CALL_NOT_IMPLEMENTED
            raise OSError('此文件系统不支持安全替换已有文件，请换一个新文件名导出。') from ctypes.WinError(error)
        raise ctypes.WinError(error)

    def _movable_windows(self, name):
        import msvcrt
        # READ | DELETE, share READ only, OPEN_EXISTING | OPEN_REPARSE_POINT.
        # Verify and rename through this same handle, excluding writers and renames.
        handle = self.create_file(str(self.name(name)), 0x80010000, 1, None, 3, 0x00200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            self.close_handle(handle)
            raise
        return os.fdopen(fd, 'rb')

    def _restore_windows(self, backup, target, source, displaced, published, owned):
        with self._movable_windows(backup) as previous:
            if tuple(identity(os.fstat(previous.fileno()))) != displaced[:2]:
                raise OSError('保留的文件已被替换。')
            try:
                current = self._movable_windows(target)
            except FileNotFoundError:
                pass
            else:
                with current:
                    info = os.fstat(current.fileno())
                    if identity(info) != owned or _file_version(info) != published:
                        raise OSError('目标文件再次变化。')
                    self._rename_handle_exclusive(source, current.fileno())
            # A file created during recovery must keep its name and contents.
            self._rename_handle_exclusive(target, previous.fileno())

    def _rename_handle_exclusive(self, target, fd):
        import msvcrt
        from ctypes import wintypes
        # FileRenameInfo renames the still-open object, avoiding a second source
        # path lookup. Filename length is UTF-16 bytes (including surrogate pairs).
        encoded = str(self.name(target)).encode('utf-16-le')
        class RenameInfo(ctypes.Structure):
            _fields_ = [('ReplaceIfExists', ctypes.c_ubyte), ('RootDirectory', wintypes.HANDLE),
                        ('FileNameLength', wintypes.DWORD), ('FileName', ctypes.c_byte * (len(encoded) + 2))]
        info = RenameInfo()
        info.ReplaceIfExists = 0
        info.FileNameLength = len(encoded)
        ctypes.memmove(ctypes.addressof(info) + RenameInfo.FileName.offset, encoded, len(encoded))
        if not self.set_file_info(msvcrt.get_osfhandle(fd), 3, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())

    def rename(self, source, target, *, exclusive=False):
        a, b = self.name(source), self.name(target)
        if self.fd is None:
            (os.rename if exclusive else os.replace)(a, b)
        elif not exclusive:
            os.replace(a, b, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        else:
            self._rename_with_flags(a, b, 4 if sys.platform == 'darwin' else 1)

    def exchange(self, source, target):
        try:
            # RENAME_SWAP on Darwin, RENAME_EXCHANGE on Linux.
            self._rename_with_flags(self.name(source), self.name(target), 2)
        except OSError as exc:
            if exc.errno in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
                raise OSError('此文件系统不支持安全替换已有文件，请换一个新文件名导出。') from exc
            raise

    def _rename_with_flags(self, source, target, flags):
        libc = ctypes.CDLL(None, use_errno=True)
        name = 'renameatx_np' if sys.platform == 'darwin' else 'renameat2'
        fn = getattr(libc, name, None)
        if fn is None:
            raise OSError(errno.ENOSYS, '此平台不支持安全发布文件。')
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        if fn(self.fd, os.fsencode(source), self.fd, os.fsencode(target), flags):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(self.path / target))


def file_digest(directory, name):
    with os.fdopen(directory.open(name, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0)), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise OSError('不是普通文件。')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise OSError('文件在读取时发生变化。')
        return identity(after), digest


def remove_owned(directory, name, expected, digest=None, is_directory=False, validate=None, *, version=None):
    """Quarantine before checking ownership; never unlink a raced-in object."""
    try:
        if identity(directory.stat(name)) != expected:
            return False
    except FileNotFoundError:
        return True
    quarantine = '.agentscribe-clean-' + uuid4().hex
    directory.rename(name, quarantine, exclusive=True)
    try:
        info = directory.stat(quarantine)
        if identity(info) != expected or stat.S_ISDIR(info.st_mode) != is_directory:
            raise OSError('文件归属已变化')
        if version is not None and _version(info) != version:
            raise OSError('文件内容已变化')
        if digest is not None and file_digest(directory, quarantine) != (expected, digest):
            raise OSError('文件内容已变化')
        if validate is not None:
            validate()
        directory.unlink(quarantine, directory=is_directory)
        return True
    except OSError:
        # Atomic no-replace restore cannot overwrite a concurrent new entry.
        try:
            directory.rename(quarantine, name, exclusive=True)
        except OSError as exc:
            raise OSError(f'未删除变化的文件，请检查保留项：{directory.path / quarantine}') from exc
        return False


def atomic_write(path, content, *, exclusive=False, expected_parent=None, expected_file=None, verify=None, outside=None,
                 check_directory=None):
    path = Path(path)
    with Directory(path.parent, outside=outside) as directory:
        if expected_parent is not None and identity(directory.info) != expected_parent:
            raise OSError('目标目录已变化，请重新选择保存位置。')
        if expected_parent is not None and expected_file is None:
            expected_file = directory.file_version(path.name)
        if exclusive and expected_file:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
        temporary = '.agentscribe-write-' + uuid4().hex + '.tmp'
        cleanup_name = temporary
        cleanup_id = cleanup_version = cleanup_digest = None
        try:
            fd = (directory.create_temporary(temporary) if expected_parent is not None
                  else directory.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
            with os.fdopen(fd, 'w+b' if expected_parent is not None else 'wb') as stream:
                owned = cleanup_id = identity(os.fstat(stream.fileno()))
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                if expected_parent is not None:
                    stream.seek(0)
                    digest = hashlib.sha256(content).hexdigest()
                    if directory.fd is None:
                        # The Windows write timestamp can change when the handle closes.
                        cleanup_digest = digest
                    else:
                        cleanup_version = _version(os.fstat(stream.fileno()))
                    if (identity(directory.stat(temporary)) != owned
                            or hashlib.file_digest(stream, 'sha256').hexdigest() != digest):
                        raise OSError('临时文件已变化，导出未完成。')
                    with directory.publish(temporary, path.name, stream, expected_file=expected_file) as backup:
                        if verify is not None:
                            result = verify(owned)
                        else:
                            if file_digest(directory, path.name) != (owned, digest):
                                raise OSError('文件内容已变化，导出未完成。')
                            result = owned
                    if backup is not None:
                        cleanup_name, cleanup_digest = backup, None
                        cleanup_id, cleanup_version = list(expected_file[:2]), expected_file[:-1]
                    return result
            if identity(directory.stat(temporary)) != owned:
                raise OSError('临时文件已被替换，保存未完成。')
            if check_directory is not None:
                check_directory(directory)
            directory.rename(temporary, path.name, exclusive=exclusive)
            return owned
        finally:
            if cleanup_id is not None:
                try:
                    if not remove_owned(directory, cleanup_name, cleanup_id, digest=cleanup_digest, version=cleanup_version):
                        raise OSError('临时文件变化或无法清理，已保留。')
                except OSError as exc:
                    from . import diagnostic_log as diag
                    diag.exception('storage_temporary_cleanup_failed', exc)


@contextmanager
def checked_parent(root, relative, directories):
    root, relative = Path(root), Path(relative)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('迁移记录无效')
    # Opening each level without following mappings also pins the final parent.
    with Directory(root) as base:
        if identity(base.info) != directories['.']:
            raise OSError('迁移根目录已被替换')
        with Directory(root / relative.parent) as parent:
            if identity(parent.info) != directories.get(str(relative.parent)):
                raise OSError('迁移目录已被替换')
            for ancestor in [relative.parent, *relative.parent.parents]:
                if str(ancestor) not in directories:
                    raise OSError('迁移目录未记录')
                with Directory(root / ancestor) as current:
                    if identity(current.info) != directories[str(ancestor)]:
                        raise OSError('迁移目录已被替换')
            yield parent
