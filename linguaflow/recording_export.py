"""Recording export formats and atomic publication, shared by desktop platforms."""
import hashlib
from dataclasses import dataclass, replace
from pathlib import Path

from .core import export_md, export_srt, export_txt, source_is_final, srt_time
from .recording_save import RecordingSaver
from .storage_io import Directory, atomic_write, file_digest, identity

FORMATS = {'srt': ('SubRip 字幕 (*.srt)', export_srt),
           'txt': ('纯文本 (*.txt)', export_txt),
           'md': ('Markdown 文档 (*.md)', export_md)}


@dataclass(frozen=True)
class ExportReceipt:
    parent: tuple[int, int]
    file: tuple[int, int]
    digest: str
    version: tuple = ()


def check_export(path, receipt, *, outside=None):
    """Read in bounded chunks, and reject replaced directories/files or mappings."""
    path = Path(path)
    with Directory(path.parent, outside=outside) as directory:
        if tuple(identity(directory.info)) != receipt.parent:
            raise OSError('备份目录已变化，请重新备份再关闭。')
        version = directory.file_version(path.name)
        file_id, digest = file_digest(directory, path.name)
    with Directory(path.parent, outside=outside) as current:
        if tuple(identity(current.info)) != receipt.parent:
            raise OSError('备份目录已变化，请重新备份再关闭。')
        if (tuple(file_id) != receipt.file or digest != receipt.digest or version[:2] != receipt.file
                or current.file_version(path.name) != version):
            raise ValueError('备份已被修改，请重新备份再关闭。')
        return version


def export_target(path, selected_filter):
    """Honor an explicit supported suffix; otherwise append the selected format suffix."""
    path = Path(path)
    kind = path.suffix.lower().lstrip('.')
    if kind not in FORMATS:
        kind = next((key for key, (label, _) in FORMATS.items() if label == selected_filter), 'srt')
        path = Path(str(path) + '.' + kind)
    return path, kind


def write_export(item, captions, state=None):
    """RecordingSaver callback: publish only a complete UTF-8 document; raise on failure."""
    text = FORMATS[item['format']][1](captions)
    return _write_text(Path(item['path']), text, item.get('parent_identity'), item.get('target_version'),
                       outside=item.get('library_identity'))


def write_recovery(item, captions, state=None):
    """Preserve every recognized word without giving drafts ordinary export status."""
    rows = ['录音文字恢复备份', '包含草稿和未完成译文，请对照原录音核对。',
            '不包含音频，也不表示原录音已成功保存。', '录音：' + item.get('name', ''), '']
    for caption in sorted(captions, key=lambda c: (c.start, c.id)):
        rows += [f'[{srt_time(caption.start)} → {srt_time(caption.end)}] '
                 + ('定稿原文' if source_is_final(caption) else '草稿原文'), caption.source]
        if caption.translation:
            label = ('过期译文，原文已更新' if caption.translation_source and caption.translation_source != caption.source
                     else '初译，未完成' if caption.translation_phase == 'initial' or not source_is_final(caption)
                     else '已有译文')
            rows += [label, caption.translation]
        if caption.error:
            rows.append('未完成说明：' + caption.error)
        rows.append('')
    return _write_text(Path(item['path']), '\n'.join(rows), item.get('parent_identity'), item.get('target_version'),
                       outside=item.get('library_identity'))


def _write_text(path, text, expected_parent=None, expected_file=None, *, outside=None):
    if expected_parent is None:
        with Directory(path.parent, outside=outside) as directory:
            expected_parent = identity(directory.info)
            expected_file = directory.file_version(path.name)
    content = text.encode('utf-8-sig')
    digest = hashlib.sha256(content).hexdigest()
    def verify(owned):
        receipt = ExportReceipt(tuple(expected_parent), tuple(owned), digest)
        return replace(receipt, version=check_export(path, receipt, outside=outside))
    return atomic_write(path, content, expected_parent=expected_parent, expected_file=expected_file, verify=verify, outside=outside)


class ExportQueue(RecordingSaver):
    """Serial explicit exports. A verified write may advance the next write to that same name."""
    def __init__(self, parent):
        super().__init__(parent)
        self.sequence = 0
        self.recovery_receipt = None
        self.completed.connect(self._published)
        self.completion_failed.connect(self._completion_failed)

    def enqueue(self, path, library_root, item, revision, captions):
        selected = Path(path)
        target = selected.parent.resolve(strict=True) / selected.name
        excluded = identity(library_root.stat())
        with Directory(target.parent, outside=excluded) as directory:
            item = {**item, 'path': str(target), 'parent_identity': identity(directory.info),
                    'library_identity': excluded, 'target_version': directory.file_version(target.name)}
        self.sequence += 1
        self.submit(write_recovery if item['recovery'] else write_export, (-self.sequence, str(target)),
                    revision, item, captions)

    @staticmethod
    def _same_destination(candidate, written):
        """Ask the volume about aliases. Distinct hard links remain distinct destinations."""
        if candidate.get('parent_identity') != written.item['parent_identity']:
            return False
        other, path = Path(candidate['path']), Path(written.item['path'])
        if other.name == path.name:
            return True
        try:
            info = other.lstat()
            return (info.st_nlink == 1 and tuple(identity(info)) == written.result.file
                    and tuple(identity(path.lstat())) == written.result.file)
        except OSError:
            return False

    def _published(self, snapshot, _state, error):
        if error or not isinstance(snapshot.result, ExportReceipt):
            return
        if snapshot.item.get('recovery'):
            self.recovery_receipt = (snapshot, snapshot.result)
        elif self.recovery_receipt and self._same_destination(self.recovery_receipt[0].item, snapshot):
            self.recovery_receipt = None
        for index, (write, pending) in enumerate(self.pending):
            if (pending.item.get('target_version') == snapshot.item['target_version']
                    and self._same_destination(pending.item, snapshot)):
                item = {**pending.item, 'target_version': snapshot.result.version}
                self.pending[index] = write, replace(pending, item=item)

    def _completion_failed(self, snapshot, _error):
        if self.recovery_receipt and self.recovery_receipt[0].token == snapshot.token:
            self.recovery_receipt = None
