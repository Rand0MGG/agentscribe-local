"""Atomic JSON preferences, with read-only migration of the former Qt stores."""
import base64
import configparser
import json
import os
import plistlib
import sys
from contextlib import contextmanager
from enum import IntEnum
from pathlib import Path


class InvalidPreferences(ValueError):
    def __init__(self, source, destination, original):
        super().__init__(f'偏好文件格式无效：{source}。请选择原录音库以备份损坏文件并恢复设置。')
        self.source, self.destination, self.original = source, destination, original

    def recover(self, library):
        from hashlib import sha256

        from .file_lock import FileLock
        from .storage_io import atomic_write

        path = self.destination
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(path) + '.lock')
        if not lock.tryLock(2000):
            raise OSError('偏好文件正由另一个进程使用，请稍后重试。')
        try:
            if self.source.read_bytes() != self.original or (path != self.source and path.exists()):
                raise ValueError('偏好文件已变化，请重新打开应用再检查。')
            if path == self.source:
                backup = path.with_name(f'{path.name}.{sha256(self.original).hexdigest()[:16]}.bak')
                try:
                    atomic_write(backup, self.original, exclusive=True)
                except FileExistsError:
                    if backup.is_symlink() or backup.read_bytes() != self.original:
                        raise OSError(f'备份位置已有其他内容，请检查 {backup} 后重试。') from None
            content = json.dumps({'library_directory': str(library)}, ensure_ascii=False).encode('utf-8')
            atomic_write(path, content, exclusive=(path != self.source))
        finally:
            lock.unlock()


class SettingsStore:
    class Format(IntEnum):
        NativeFormat = 0
        IniFormat = 1

    class Status(IntEnum):
        NoError = 0
        AccessError = 1
        FormatError = 2

    def __init__(self, path='LinguaFlow', format='LocalCaptions'):
        self._status = self.Status.NoError
        self.dirty = {}
        self.removed = set()
        self.batching = 0
        registry = str(path).strip('\\').casefold() == r'HKEY_CURRENT_USER\Software\LinguaFlow\LocalCaptions'.casefold()
        if isinstance(format, str) or (sys.platform == 'win32' and format == 0 and registry):
            from .runtime_paths import user_data_root
            home = Path.home()
            self.path = user_data_root() / 'preferences.json'
            legacy = home / 'Library/Preferences/com.LinguaFlow.LocalCaptions.plist'
            # Read the former default once when the unified root differs (e.g.
            # Windows without LOCALAPPDATA, or Linux with XDG_DATA_HOME). Never
            # alter that source; subsequent writes go to the canonical path.
            previous = (home / 'Library/Application Support/AgentScribe' if sys.platform == 'darwin' else
                        Path(os.environ.get('LOCALAPPDATA', home / '.local/share')) / 'AgentScribe') / 'preferences.json'
            self.values = (self._read_json() if self.path.exists() else self._read_json(previous)
                           if previous != self.path and previous.is_file() else self._native_legacy(legacy))
        else:
            original = Path(path).expanduser()
            self.path = original if original.suffix == '.json' else original.with_name(original.name + '.backend.json')
            if self.path.exists():
                self.values = self._read_json()
            elif original.is_file():
                self.values = self._read_legacy(original)
            else:
                self.values = {}

    def _read_json(self, path=None):
        source = path or self.path
        original = source.read_bytes()
        try:
            value = json.loads(original.decode('utf-8'), object_hook=self._decode)
            if not isinstance(value, dict):
                raise ValueError('配置根节点应为对象')
        except (ValueError, TypeError) as exc:
            raise InvalidPreferences(source, self.path, original) from exc
        return value

    @staticmethod
    def _decode(value):
        if set(value) == {'$bytes'}:
            return base64.b64decode(value['$bytes'], validate=True)
        return value

    @staticmethod
    def _encode(value):
        if isinstance(value, bytes):
            return {'$bytes': base64.b64encode(value).decode('ascii')}
        raise TypeError('Unsupported preference value')

    @staticmethod
    def _native_legacy(path):
        if sys.platform == 'darwin':
            return plistlib.loads(path.read_bytes()) if path.is_file() else {}
        if sys.platform == 'win32':
            import winreg
            result = {}
            try:
                def read(key, prefix=''):
                    groups, count, _ = winreg.QueryInfoKey(key)
                    for index in range(count):
                        name, value, kind = winreg.EnumValue(key, index)
                        if kind in (winreg.REG_BINARY, winreg.REG_NONE):
                            value = value.decode('utf-16-le')
                        result[prefix + name] = SettingsStore._qt_value(value)
                    for index in range(groups):
                        name = winreg.EnumKey(key, index)
                        with winreg.OpenKey(key, name) as child:
                            read(child, prefix + name + '/')
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\LinguaFlow\LocalCaptions') as key:
                    read(key)
            except FileNotFoundError:
                pass
            return result
        legacy = Path.home() / '.config/LinguaFlow/LocalCaptions.conf'
        return SettingsStore._read_legacy(legacy) if legacy.is_file() else {}

    @staticmethod
    def _qt_value(value):
        if isinstance(value, list):
            return [SettingsStore._qt_value(item) for item in value]
        if isinstance(value, str):
            if value.startswith('@ByteArray(') and value.endswith(')'):
                return value[11:-1].encode('latin1')
            if value.startswith('@String(') and value.endswith(')'):
                return value[8:-1]
            if value.startswith('@@'):
                return value[1:]
        return value

    @staticmethod
    def _read_legacy(path):
        if path.suffix == '.plist':
            return plistlib.loads(path.read_bytes())
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str
        parser.read_string(path.read_text(encoding='utf-8-sig'))
        result = {}
        for section in parser.sections():
            for key, value in parser.items(section):
                if value.startswith('"') and value.endswith('"'):
                    value = value[1:-1]
                # QSettings INI escapes backslashes, newlines, and binary geometry.
                import re
                def unescape(match):
                    token = match[1]
                    return chr(int(token[1:], 16)) if token.startswith('x') else {
                        'n': '\n', 'r': '\r', 't': '\t', '0': '\0'}.get(token, token)
                value = re.sub(r'\\(x[0-9a-fA-F]{1,2}|.)', unescape, value)
                value = SettingsStore._qt_value(value)
                result[key if section == 'General' else section + '/' + key] = value
        return result

    def value(self, key, default=None, *, type=None):
        value = self.values.get(key, default)
        if type is bool:
            return value if isinstance(value, bool) else str(value).lower() in ('true', '1')
        return type(value) if type and value is not None else value

    def contains(self, key):
        return key in self.values

    def setValue(self, key, value):
        self.values[key] = value
        self.dirty[key] = value
        self.removed.discard(key)
        if not self.batching:
            self.sync()

    def commit_value(self, key, value):
        """One durable write; a failed replace leaves the old disk and memory value."""
        return self.commit_values({key: value})

    def commit_values(self, values):
        previous = dict(self.values), dict(self.dirty), set(self.removed)
        self.values.update(values)
        self.dirty.update(values)
        self.removed.difference_update(values)
        try:
            self.sync()
        except Exception:
            self.values, self.dirty, self.removed = previous
            raise
        if self.status() != self.Status.NoError:
            self.values, self.dirty, self.removed = previous
            return False
        return True

    def remove(self, key):
        self.values.pop(key, None)
        self.dirty.pop(key, None)
        self.removed.add(key)
        if not self.batching:
            self.sync()

    @contextmanager
    def batch(self):
        self.batching += 1
        try:
            yield self
        finally:
            self.batching -= 1
            if not self.batching:
                self.sync()

    def sync(self):
        from .file_lock import FileLock
        from .storage_io import atomic_write
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock = FileLock(str(self.path) + '.lock')
            if not lock.tryLock(2000):
                raise OSError('设置正在被另一个进程保存')
            try:
                merged = self._read_json() if self.path.exists() else dict(self.values)
                merged.update(self.dirty)
                for key in self.removed:
                    merged.pop(key, None)
                atomic_write(self.path, json.dumps(merged, ensure_ascii=False, default=self._encode).encode('utf-8'))
                self.values, self.dirty, self.removed = merged, {}, set()
                self._status = self.Status.NoError
            finally:
                try:
                    lock.unlock()
                except OSError as exc:
                    from . import diagnostic_log as diag
                    diag.exception('preferences_lock_cleanup_failed', exc)
        except (OSError, ValueError, TypeError):
            self._status = self.Status.AccessError

    def status(self):
        return self._status

    def fileName(self):
        return str(self.path)

    def format(self):
        return self.Format.IniFormat
