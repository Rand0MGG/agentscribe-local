"""Ordinary directories are the source of truth; JSON only accompanies recordings."""

import json
import os
import re
import shutil
import stat
import unicodedata
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5

from .core import Caption, export_srt, export_txt
from .file_lock import FileLock
from .recording_document import read_recording_document
from .storage_io import Directory, atomic_write, file_digest, identity

_CAPTION_FIELDS = tuple(field.name for field in fields(Caption))


@dataclass(frozen=True)
class RecordingTarget:
    """The selected directory and its owned lock outlive index refreshes."""
    info: os.stat_result
    lock: FileLock | None

    def check(self, directory):
        if not os.path.samestat(self.info, directory.info) or not os.path.samestat(self.info, directory.path.stat()):
            raise ValueError('录音目录已被替换，请恢复原目录后重试保存或备份全部文字。')
        if self.lock is not None:
            try:
                owner = directory.stat(self.lock.path.name)
            except FileNotFoundError as exc:
                raise ValueError('录音锁已丢失，请备份全部文字后核对原目录。') from exc
            if not stat.S_ISREG(owner.st_mode) or owner.st_ino != self.lock.identity:
                raise ValueError('录音锁已变化，请核对原目录后重试保存或备份全部文字。')


def default_recording_name(now: datetime | None = None) -> str:
    """Keep Chinese literals outside locale-dependent strftime on Python 3.11."""
    now = datetime.now() if now is None else now
    return f'录音 {now.month:02d}月{now.day:02d}日 {now.hour:02d}时{now.minute:02d}分'


def _export_matches(path, encoded):
    # Comparison is an optional write-saving step, not a new read-permission
    # requirement. An unreadable/missing export still follows atomic replacement.
    try:
        with path.open('rb') as stream:
            view = memoryview(encoded)
            for offset in range(0, len(view), 65536):
                if stream.read(65536) != view[offset:offset + 65536]:
                    return False
            return not stream.read(1)
    except (FileNotFoundError, PermissionError):
        return False


def _legacy_manifest(root):
    """Include empty directories and hash original-format files before conversion."""
    entries = {}

    def visit(path):
        with Directory(path) as directory:
            for child in path.iterdir():
                info = child.lstat()
                relative = child.relative_to(root)
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("旧录音目录包含外部映射")
                if stat.S_ISDIR(info.st_mode):
                    entries[relative] = None
                    visit(child)
                elif stat.S_ISREG(info.st_mode):
                    entries[relative] = file_digest(directory, child.name)[1]
                else:
                    raise ValueError("旧录音目录包含非普通文件，请检查后重试。")

    visit(root)
    return entries


class Library:
    folder_file = ".folder.json"
    trash_name = "垃圾桶"
    legacy_trash_name = ".最近删除"
    trash_marker = '.agentscribe-trash.json'

    def __init__(self, root, *, require_existing=False):
        self.root = Path(root).resolve()
        if require_existing and not self.root.is_dir():
            raise ValueError('请选择已有录音库的目录。')
        self.root.mkdir(parents=True, exist_ok=True)
        probe = self.root / (".write-check-" + uuid4().hex)
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        self.index, self.paths, self.warnings = {}, {}, []
        self.refresh()
        if (self.root / "library.json").is_file():
            self.import_legacy(self.root)
        elif (require_existing and not self.index['sessions'] and not self.deleted()
              and not any((self.paths[row['id']] / self.folder_file).is_file() for row in self.index['folders'])):
            raise ValueError('所选目录没有可识别的录音库，请选择原录音库的顶层目录。')
        self.ensure_default_folder()

    def ensure_default_folder(self):
        """Reuse a live folder, or create one without reusing a deleted folder's ID."""
        if self.index['folders']:
            return self.index['folders'][0]
        identifier = None if any(d['id'] == 'inbox' for d in self.deleted()) else 'inbox'
        return self.folder('我的录音', identifier=identifier)

    @staticmethod
    def _read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    @staticmethod
    def _write(path, value, *, check_directory=None):
        return atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8'),
                            check_directory=check_directory)

    @staticmethod
    def validate_name(name):
        name = name.strip()
        if not name or name in {".", ".."}:
            raise ValueError("请输入名称。")
        if len(name) > 64:
            raise ValueError("名称最多 64 个字符。")
        if name.startswith(".") or name.endswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
            raise ValueError('名称不能包含 < > : " / \\ | ? *，也不能以点开头或结尾。')
        if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", name.split(".")[0], re.I):
            raise ValueError("这个名称被系统保留，请换一个名称。")
        return name

    @classmethod
    def validate_stored_name(cls, name):
        # Older versions appended a collision suffix after checking the limit.
        if isinstance(name, str) and len(name) > 64:
            match = re.fullmatch(r"(.{1,64}) \(([0-9]+)\)", name)
            if match and int(match[2]) >= 2:
                cls.validate_name(name.rsplit(' (', 1)[0])
                return name
        return cls.validate_name(name)

    def _safe(self, path):
        path = Path(path)
        resolved = path.resolve()
        if resolved == self.root or self.root not in resolved.parents:
            raise ValueError("操作必须位于录音目录内。")
        cursor = path
        while cursor != self.root:
            if cursor.is_symlink() or (hasattr(cursor, "is_junction") and cursor.is_junction()):
                raise ValueError("不通过快捷映射操作录音文件。")
            cursor = cursor.parent
        return resolved

    def recording_locks(self, item):
        """Expose checked lock paths without exposing filesystem safety internals."""
        for path in self.directory(item['id']).rglob('.recording.lock'):
            yield self._safe(path)

    def refresh(self):
        folders, sessions, paths, warnings = [], [], {}, []
        incomplete_imports = {}
        duplicates = set()

        def scan(directory, parent=None):
            try:
                children = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
            except OSError as exc:
                warnings.append(f"无法读取 {directory.name}：{exc}")
                return
            for child in children:
                if child.name.startswith(".") or not child.is_dir():
                    continue
                if directory == self.root and child.name == self.trash_name and (child / self.trash_marker).is_file():
                    continue
                try:
                    self._safe(child)
                    metadata = child / "session.json"
                    if metadata.is_file():
                        self._safe(metadata)
                        data = self._read(metadata)
                        if "session" not in data:
                            continue  # v1 files are migrated separately.
                        item = dict(data["session"])
                        if any(not isinstance(item.get(key), str) for key in ('created', 'state')):
                            # Older v1 imports could mark this copy complete before indexing it.
                            if (data.get('version') == 2 and isinstance(item.get('id'), str)
                                    and item.get('folder') == parent and item.get('name') == child.name):
                                incomplete_imports.setdefault((item['id'], parent), []).append(metadata)
                            raise ValueError('录音创建时间或状态格式无效')
                        identifier = item["id"]
                        if parent is None:
                            warnings.append(f"请把 {child.name} 放入一个文件夹。")
                            continue
                        item.update(name=self.validate_name(item['pending_name']) if 'pending_name' in item else child.name,
                                    folder=parent)
                        target = sessions
                    else:
                        marker = child / self.folder_file
                        self._safe(marker)
                        if (not marker.exists() and (child / '.recording.lock.guard').is_file()
                                and all(p.name == '.recording.lock.guard' for p in child.iterdir())):
                            # A migration may leave a persistent lock sidecar at the old path.
                            continue
                        identifier = self._read(marker)["id"] if marker.exists() else uuid5(NAMESPACE_URL, str(child)).hex
                        item = {"id": identifier, "name": child.name, "parent": parent}
                        target = folders
                    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}|inbox", identifier):
                        raise ValueError("无效的文件标识")
                    if identifier in paths:
                        duplicates.add(identifier)
                        warnings.append(f"{child.name} 的标识重复，未载入副本；原文件不受影响。")
                        continue
                    paths[identifier] = child
                    target.append(item)
                    if target is folders:
                        scan(child, identifier)
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    warnings.append(f"未载入 {child.name}：{exc}")

        scan(self.root)
        self.index = {"folders": folders, "sessions": sorted(sessions, key=lambda x: x.get("created", ""), reverse=True)}
        self.paths, self.warnings = paths, warnings
        self._incomplete_imports = incomplete_imports
        self._duplicate_ids = duplicates

    def directory(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}|inbox", identifier):
            raise ValueError("无效的录音标识")
        path = self.paths.get(identifier)
        if path is None or not path.is_dir():
            self.refresh()
            path = self.paths.get(identifier)
        if path is None:
            raise FileNotFoundError("文件已被移动或删除，请刷新文件列表。")
        return self._safe(path)

    def folder_label(self, identifier):
        return str(self.directory(identifier).relative_to(self.root))

    def _destination(self, parent, name, unique=False, source=None):
        name = self.validate_name(name)
        if parent == self.root and name == self.trash_name:
            raise ValueError('“垃圾桶”用于保存最近删除，请使用其他文件夹名称。')
        candidate = parent / name
        # Compare canonical spellings without changing the user's displayed name.
        def key(value):
            return unicodedata.normalize('NFC', value).casefold()

        entries = {key(p.name) for p in parent.iterdir() if p != source}
        number = 2
        while key(candidate.name) in entries:
            if not unique:
                raise FileExistsError("此处已有同名文件或文件夹，请使用其他名称。")
            suffix = f" ({number})"
            candidate = parent / (name[:64-len(suffix)].rstrip() + suffix)
            number += 1
        self._safe(candidate)
        return candidate

    def folder(self, name, parent=None, identifier=None):
        base = self.directory(parent) if parent else self.root
        path = self._destination(base, name, unique=True)
        path.mkdir()
        identifier = identifier or uuid4().hex
        self._write(path / self.folder_file, {"id": identifier})
        self.refresh()
        return next(f for f in self.index["folders"] if f["id"] == identifier)

    def create(self, folder_id, settings, name=None):
        base = self.directory(folder_id)
        name = default_recording_name() if name is None else name
        directory = self._destination(base, name, unique=True)
        item = {"id": uuid4().hex, "folder": folder_id, "name": directory.name,
                "created": datetime.now().isoformat(), "state": "draft"}
        with TemporaryDirectory(dir=base, prefix=".new-recording-") as staging:
            self._write(Path(staging) / "session.json", {"version": 2, "session": item, "settings": settings, "captions": []})
            with Directory(base) as parent:
                parent.rename(Path(staging).name, directory.name, exclusive=True)
        self.refresh()
        return next(i for i in self.index["sessions"] if i["id"] == item["id"])

    def _recording_for_write(self, item, target):
        path = (self._safe(target.lock.path.parent) if target and target.lock is not None
                else self.directory(item["id"]))
        with Directory(path) as directory:
            if target:
                target.check(directory)
            version = directory.file_version('session.json')
            data = self._read(self._safe(path / 'session.json'))
            if data['session']['id'] != item['id']:
                raise ValueError('录音标识已变化，请核对原目录后重试保存或备份全部文字。')

        def check_before_replace(current):
            if target:
                target.check(current)
            if current.file_version('session.json') != version:
                raise ValueError('保存期间录音信息已变化，请核对原目录后重试保存或备份全部文字。')

        return path, data, check_before_replace

    def begin(self, item, settings, target=None):
        path, data, check = self._recording_for_write(item, target)
        if data["session"]["state"] != "draft" or (path / "录音.wav").exists():
            raise ValueError("已有录音不能被覆盖，请新建录音。")
        data["settings"] = settings
        data["session"]["state"] = "recording"
        self._write(path / "session.json", data, check_directory=check)
        item["state"] = "recording"

    def save(self, item, captions, state=None, target=None):
        directory, data, check = self._recording_for_write(item, target)
        ordered = sorted(captions, key=lambda c: (c.start, c.id))
        data["captions"] = [{name: getattr(caption, name) for name in _CAPTION_FIELDS}
                            for caption in ordered]
        data["session"].update(state=state or data["session"]["state"],
                               name=data['session'].get('pending_name', directory.name))
        published = self._write(directory / "session.json", data, check_directory=check)

        def check_snapshot(current):
            if target:
                target.check(current)
            if identity(current.stat('session.json')) != published:
                raise ValueError('保存期间录音已被替换，请核对原目录后重试保存或备份全部文字。')

        final = [c for c in ordered if c.final and c.source]
        for filename, render in [("定稿.srt", export_srt), ("定稿.txt", export_txt)]:
            path = directory / filename
            text = render(final)
            # The JSON remains the durable snapshot. Check actual export bytes,
            # so a previous partial failure or an external edit is repaired.
            encoded = text.replace('\n', os.linesep).encode('utf-8-sig')
            if _export_matches(path, encoded):
                continue
            atomic_write(path, encoded, check_directory=check_snapshot)
        if target:
            with Directory(directory) as saved:
                check_snapshot(saved)
        item["state"] = data["session"]["state"]

    def load(self, item):
        data = self._read(self.directory(item["id"]) / "session.json")
        return read_recording_document(data)

    def rename(self, item, name, *, defer_directory=False):
        source = self.directory(item["id"])
        destination = self._destination(source.parent, name, source=source)
        if defer_directory:
            # Keep the capture writer and its lock at their original paths.
            data = self._read(source / 'session.json')
            data['session'].update(name=destination.name, pending_name=destination.name)
            self._write(source / 'session.json', data)
            item.update(name=destination.name, pending_name=destination.name)
            self.refresh()
            return
        if source.name != destination.name:
            source.rename(destination)
        if 'pending_name' in item:
            data = self._read(destination / 'session.json')
            data['session'].pop('pending_name', None)
            data['session']['name'] = destination.name
            self._write(destination / 'session.json', data)
            item.pop('pending_name', None)
        item["name"] = destination.name
        self.refresh()

    def move(self, item, folder_id):
        source = self.directory(item["id"])
        base = self.directory(folder_id)
        if source == base or source in base.parents:
            raise ValueError("不能把文件夹移动到自身或它的子文件夹。")
        if source.parent != base:
            destination = self._destination(base, source.name, unique=True)
            source.rename(destination)
            item["name"] = destination.name
        item["folder" if "folder" in item else "parent"] = folder_id
        self.refresh()

    def trash(self, item):
        source = self.directory(item["id"])
        trash = self._safe(self.root / self.trash_name)
        if trash.exists() and not (trash / self.trash_marker).is_file():
            raise ValueError('保存目录已有同名“垃圾桶”文件夹，请先为它改名；不会覆盖其中的文件。')
        if not trash.exists():
            trash.mkdir()
            self._write(trash / self.trash_marker, {'version': 1})
        parent_id = None
        if source.parent != self.root:
            parent_id = next(folder['id'] for folder in self.index['folders']
                             if self.paths[folder['id']] == source.parent)
            marker = self._safe(source.parent / self.folder_file)
            if not marker.exists():
                atomic_write(marker, json.dumps({'id': parent_id}).encode(), exclusive=True)
            elif self._read(marker)['id'] != parent_id:
                raise ValueError('原文件夹已变化，请刷新后重试。')
        token = uuid4().hex
        box = self._safe(trash / token)
        box.mkdir()
        # A legal user name may collide with the legacy receipt on folding filesystems.
        receipt = '.restore.json' if source.name.casefold() == 'restore.json' else 'restore.json'
        self._write(box / receipt, {"original": str(source.relative_to(self.root)),
                    "name": source.name, "deleted": datetime.now().isoformat(), "id": item["id"], "parent_id": parent_id})
        source.rename(self._safe(box / source.name))
        self.refresh()
        return token

    def _read_receipt(self, box):
        hidden = self._safe(box / '.restore.json')
        return self._read(hidden if hidden.is_file() else self._safe(box / 'restore.json'))

    def deleted(self):
        result = []
        for trash in self._trash_roots():
            if not trash.exists():
                continue
            self._safe(trash)
            for box in trash.iterdir():
                try:
                    if not re.fullmatch(r'[0-9a-f]{32}', box.name):
                        continue
                    self._safe(box)
                    data = self._read_receipt(box)
                    self.validate_stored_name(data['name'])
                    if not isinstance(data['deleted'], str):
                        continue
                    data["token"] = box.name
                    if self._safe(box / data["name"]).is_dir():
                        result.append(data)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        return sorted(result, key=lambda x: x["deleted"], reverse=True)

    def _trash_roots(self):
        # Old deleted recordings stay in place; compatibility does not migrate user files.
        roots = [self.root / self.legacy_trash_name]
        current = self.root / self.trash_name
        if (current / self.trash_marker).is_file():
            roots.insert(0, current)
        return roots

    def _deleted_box(self, token):
        if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token):
            raise ValueError('无效的最近删除标识')
        boxes = [self._safe(root / token) for root in self._trash_roots() if (root / token).is_dir()]
        if len(boxes) != 1:
            raise ValueError('最近删除条目已变化或标识重复，请刷新后重试。')
        return boxes[0]

    def _restore_targets(self, source, destination):
        """Check persisted IDs throughout the deleted tree before moving any files."""
        targets = {}

        def visit(directory, target):
            metadata = self._safe(directory / 'session.json')
            recording = metadata.is_file()
            marker = metadata if recording else self._safe(directory / self.folder_file)
            if marker.is_file():
                data = self._read(marker)
                item = data.get('session') if recording else data
                identifier = item.get('id') if isinstance(item, dict) else None
                if not isinstance(identifier, str) or not re.fullmatch(r'[0-9a-f]{32}|inbox', identifier):
                    raise ValueError(f'“{directory.name}”的标识无效，请核对最近删除中的原件后重试。')
                if identifier in self.paths or identifier in targets:
                    raise ValueError(f'“{directory.name}”的标识重复，条目仍在最近删除。请先移出重复副本，再重试恢复。')
                targets[identifier] = target
            if not recording:
                for child in directory.iterdir():
                    if not child.name.startswith('.') and child.is_dir():
                        visit(self._safe(child), target / child.name)

        visit(source, destination)
        return targets

    def restore_deleted(self, token):
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("无效的恢复标识")
        box = self._deleted_box(token)
        data = self._read_receipt(box)
        self.validate_stored_name(data["name"])
        source = self._safe(box / data["name"])
        original = self._safe(self.root / data["original"])
        if any(root == original or root in original.parents for root in
               (self.root / self.trash_name, self.root / self.legacy_trash_name)):
            raise ValueError("无效的恢复位置")
        self.refresh()
        parent = original.parent
        if parent != self.root:
            folders = {folder['id']: self.paths[folder['id']] for folder in self.index['folders']}
            if 'parent_id' in data:
                parent = folders.get(data['parent_id'])
                if parent is not None and not self._safe(parent / self.folder_file).is_file():
                    parent = None
            elif (source / 'session.json').is_file():
                # Older recording receipts lack a parent ID. The saved recording may still identify it.
                saved_id = self._read(self._safe(source / 'session.json'))['session'].get('folder')
                if saved_id and parent in folders.values() and folders.get(saved_id) != parent:
                    raise ValueError(f'旧回执的路径与录音记载的原文件夹不一致。条目保留在 {source}，请核对恢复位置。')
                parent = folders.get(saved_id)
            else:
                # A legacy folder has no persisted parent ID. Recover it visibly at library level.
                parent = self.root
            if parent != self.root and parent not in folders.values():
                raise ValueError('找不到原文件夹，请先恢复原文件夹，再恢复其中的条目。')
        destination = self._destination(parent, original.name[:64].rstrip(" ."), unique=True)
        targets = self._restore_targets(source, destination)
        before = source.stat()
        source.rename(destination)
        self.refresh()
        if any(identifier in self._duplicate_ids or self.paths.get(identifier) != path
               for identifier, path in targets.items()):
            # A conflicting copy may have appeared between the scan and the move.
            if source.exists() or not os.path.samestat(before, self._safe(destination).stat()):
                raise ValueError(f'恢复期间目录已变化，请核对 {destination} 和 {source}。')
            destination.rename(source)
            self.refresh()
            raise ValueError('恢复后无法确认录音或文件夹位置，条目仍在最近删除。请核对重复副本后重试。')
        return destination

    def purge_deleted(self, token):
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("无效的删除标识")
        box = self._deleted_box(token)
        if box.parent not in self._trash_roots():
            raise ValueError("只能清理最近删除内的条目")
        self._check_course_references(box)
        # The absolute target is checked before recursive removal.
        shutil.rmtree(box)

    def _check_course_references(self, box):
        """Do not destroy shared materials still referenced outside this exact deletion scope."""
        courses = set()
        for path in box.rglob('course.json'):
            if path.parent.name == '.agentscribe':
                courses.add(self._read(self._safe(path))['id'])
        if not courses:
            return
        for path in self.root.rglob('manifest.json'):
            if path.parent.name != 'knowledge' or box in path.parents:
                continue
            data = self._read(self._safe(path))
            if data.get('course_id') in courses:
                raise ValueError('这份课程资料仍被其他录音引用，请恢复课程资料；不会连带删除其他录音。')

    def import_legacy(self, source):
        """Copy v1 once and retain originals, including after a partial migration."""
        source = Path(source).resolve()
        marker = self.root / ".legacy-imported.json"
        done = self._read(marker) if marker.exists() else []
        completed = str(source) in done
        if (completed and not self._incomplete_imports) or not (source / "library.json").exists():
            return 0
        old = self._read(source / "library.json")
        if completed:
            # The previous importer published v2 metadata without validating these index fields.
            # Repair only the matching copy, preserving its captions, settings, audio and directory.
            repaired = 0
            for item in old["sessions"]:
                paths = self._incomplete_imports.get((item["id"], item["folder"]), [])
                if not paths or item["id"] in self.paths:
                    continue
                if len(paths) != 1 or any(not isinstance(item.get(k), str) for k in ('created', 'state')):
                    continue  # refresh already reports the invalid entry; other recordings remain available.
                path = self._safe(paths[0])
                data = self._read(path)
                session = data["session"]
                if (session.get("id"), session.get("folder"), session.get("name")) != (
                        item["id"], item["folder"], path.parent.name):
                    continue
                for key in ("created", "state"):
                    if not isinstance(session.get(key), str):
                        session[key] = item[key]
                try:
                    read_recording_document(data)
                except ValueError:
                    continue  # Other damage requires manual recovery; never partially repair a document.
                self._write(path, data)
                self._index_import(item["id"], path.parent)
                repaired += 1
            return repaired
        mapping, copied = {}, 0
        for folder in old["folders"]:
            existing = next((f for f in self.index["folders"] if f["id"] == folder["id"]), None)
            mapping[folder["id"]] = existing or self.folder(folder["name"], identifier=folder["id"])
        for item in old["sessions"]:
            if item["id"] in self.paths:
                self.load(item)  # An existing folder or unreadable recording cannot satisfy this entry.
                continue
            if not re.fullmatch(r"[0-9a-f]{32}", item["id"]):
                raise ValueError("旧录音标识无效")
            origin = source / item["id"]
            if origin.resolve().parent != source or origin.is_symlink():
                raise ValueError("旧录音目录包含外部映射")
            if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()) for p in origin.rglob("*")):
                raise ValueError("旧录音目录包含外部映射")
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', item["name"]).strip('. ')[:64] or "导入录音"
            destination = self._destination(self.directory(mapping[item["folder"]]["id"]), name, unique=True)
            with TemporaryDirectory(dir=destination.parent, prefix=".import-") as staging:
                temporary = Path(staging) / "recording"
                shutil.copytree(origin, temporary, symlinks=True)
                copied_files = _legacy_manifest(temporary)
                data = self._read(temporary / "session.json")
                data.update(version=2, session={**item, "name": destination.name})
                read_recording_document(data)
                self._write(temporary / "session.json", data)
                if _legacy_manifest(origin) != copied_files:
                    raise OSError("导入期间旧录音已变化，原件已保留；请在文件停止变化后重试。")
                temporary.rename(destination)
            self._index_import(item["id"], destination)
            copied += 1
        self._write(marker, done + [str(source)])
        return copied

    def _index_import(self, identifier, directory):
        self.refresh()
        if self.paths.get(identifier) != directory:
            raise OSError("导入的录音未能载入，请检查录音目录后重试。")
