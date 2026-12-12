from dataclasses import asdict, replace

import pytest

from linguaflow.core import Caption, Settings
from linguaflow.library import Library


@pytest.mark.p1
def test_resaving_legacy_draft_preserves_caption_schema_and_exports(tmp_path):
    import json

    library = Library(tmp_path)
    item = library.create('inbox', {})
    directory = library.directory(item['id'])
    path = directory / 'session.json'
    document = json.loads(path.read_text(encoding='utf-8-sig'))
    document['captions'] = [dict(id=1, start=0, end=2, source='原文', language='zh')]
    path.write_text(json.dumps(document), encoding='utf-8')
    _, (old,) = library.load(item)
    draft = replace(old, id=2, start=2, end=4, source='实时草稿', final=False, ready=True,
                    translation='draft', translation_phase='initial', revision=2)
    draft.display_only = '临时显示状态'
    library.save(item, [draft, old])
    saved, loaded = library.load(item)
    assert saved['captions'] == [asdict(old), asdict(draft)]
    assert loaded == [old, draft]
    for filename in ('定稿.srt', '定稿.txt'):
        exported = (directory / filename).read_text(encoding='utf-8-sig')
        assert old.source in exported and draft.source not in exported


@pytest.mark.p1
def test_unchanged_exports_are_not_replaced_and_partial_exports_are_repaired(tmp_path, monkeypatch):
    from pathlib import Path
    library = Library(tmp_path)
    item = library.create('inbox', {})
    caption = Caption(1, 0, 1, 'saved', 'en', translation='译文')
    library.save(item, [caption])
    directory = library.directory(item['id'])
    expected = {name: (directory / name).read_bytes() for name in ('定稿.srt', '定稿.txt')}
    replaced = []
    from linguaflow.storage_io import Directory
    original = Directory.rename
    def track(directory, path, target, **kwargs):
        replaced.append(Path(target).name)
        return original(directory, path, target, **kwargs)
    monkeypatch.setattr(Directory, 'rename', track)
    library.save(item, [caption, Caption(2, 1, 2, 'draft', 'en', final=False)])
    assert replaced == ['session.json']
    (directory / '定稿.srt').unlink()
    (directory / '定稿.txt').write_bytes(b'incomplete prior export')
    library.save(item, [caption])
    assert all((directory / name).read_bytes() == content for name, content in expected.items())


@pytest.mark.p1
def test_export_comparison_does_not_require_read_permission_for_replacement(tmp_path, monkeypatch):
    from pathlib import Path
    library = Library(tmp_path)
    item = library.create('inbox', {})
    library.save(item, [Caption(1, 0, 1, 'old', 'en')])
    original = Path.open
    def protected(path, mode='r', *args, **kwargs):
        if mode == 'rb' and path.suffix in ('.srt', '.txt'):
            raise PermissionError('comparison is unavailable')
        return original(path, mode, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', protected)
        library.save(item, [Caption(1, 0, 1, 'new', 'en')])
    directory = library.directory(item['id'])
    assert 'new' in (directory / '定稿.srt').read_text(encoding='utf-8-sig')
    assert (directory / '定稿.txt').read_text(encoding='utf-8-sig') == 'new'


@pytest.mark.p2
@pytest.mark.parametrize('name', ['restore.json', 'RESTORE.Json'])
@pytest.mark.parametrize('folder', [False, True])
def test_legal_name_cannot_collide_with_trash_receipt(tmp_path, name, folder):
    library = Library(tmp_path)
    item = library.folder(name) if folder else library.create('inbox', {}, name)
    path = library.directory(item['id'])
    (path / 'original').write_bytes(b'keep')
    token = library.trash(item)
    reopened = Library(tmp_path)
    entry, = reopened.deleted()
    assert entry['name'] == name and entry['token'] == token
    restored = reopened.restore_deleted(token)
    assert restored == path and (restored / 'original').read_bytes() == b'keep'
    assert not reopened.deleted()
    reopened.purge_deleted(reopened.trash(item))
    assert not reopened.deleted()


@pytest.mark.p2
def test_visible_trash_and_legacy_entries_coexist_without_migration(tmp_path):
    library = Library(tmp_path)
    old = library.create('inbox', {}, name='旧录音')
    library.save(old, [Caption(1, 0, 1, 'keep', 'en')])
    old_token = library.trash(old)
    (tmp_path / '垃圾桶').rename(tmp_path / '.最近删除')
    library = Library(tmp_path)
    new = library.create('inbox', {}, name='新录音')
    new_token = library.trash(new)
    assert {item['token'] for item in library.deleted()} == {old_token, new_token}
    assert all(item['name'] != '垃圾桶' for item in library.index['folders'])
    assert (tmp_path / '.最近删除' / old_token / '旧录音').is_dir()
    assert (tmp_path / '垃圾桶' / new_token / '新录音').is_dir()
    library.restore_deleted(old_token)
    assert library.load(old)[1][0].source == 'keep'
    library.purge_deleted(new_token)
    assert not library.deleted()


@pytest.mark.p0
def test_trash_reserves_name_and_protects_existing_foreign_directory(tmp_path):
    library = Library(tmp_path)
    with pytest.raises(ValueError, match='垃圾桶'):
        library.folder('垃圾桶')
    foreign = tmp_path / '垃圾桶'
    foreign.mkdir()
    (foreign / 'user.txt').write_text('keep')
    item = library.create('inbox', {})
    with pytest.raises(ValueError, match='不会覆盖'):
        library.trash(item)
    assert library.directory(item['id']).exists()
    assert (foreign / 'user.txt').read_text() == 'keep'
    library.refresh()
    assert any(item['name'] == '垃圾桶' for item in library.index['folders'])


@pytest.mark.p0
def test_duplicate_trash_token_never_restores_or_purges_wrong_entry(tmp_path):
    import shutil
    library = Library(tmp_path)
    item = library.create('inbox', {})
    token = library.trash(item)
    duplicate = tmp_path / '.最近删除' / token
    shutil.copytree(tmp_path / '垃圾桶' / token, duplicate)
    for action in (library.restore_deleted, library.purge_deleted):
        with pytest.raises(ValueError, match='重复'):
            action(token)
    assert duplicate.exists() and (tmp_path / '垃圾桶' / token).exists()


@pytest.mark.p1
def test_reopen_keeps_revisions_and_exports_only_final(tmp_path):
    library = Library(tmp_path)
    folder = library.folder("课程")
    item = library.create(folder["id"], asdict(Settings("fixture")))
    draft = Caption(1, 0, 2, "draft", "en", final=False)
    final = Caption(2, 2, 4, "hello", "en", "你好")
    library.save(item, [draft, final], "incomplete")
    reopened = Library(tmp_path)
    data, captions = reopened.load(reopened.index["sessions"][0])
    assert captions == [draft, final]
    assert data["settings"]["device_id"] == "fixture"
    output = (library.directory(item["id"]) / "定稿.srt").read_text(encoding="utf-8-sig")
    assert "draft" not in output and "你好" in output
    library.save(item, [replace(final, source="corrected", revision=2)], "complete")
    _, updated = Library(tmp_path).load(item)
    assert len(updated) == 1 and updated[0].source == "corrected"
    caption = Caption(1, 0, 1, 'correct source', 'en', translation='initial translation',
                      translation_phase='initial', translation_source='old source')
    library.save(item, [caption], state='incomplete')
    loaded = Library(tmp_path).load(item)[1][0]
    assert loaded.translation_source == 'old source' and loaded.translation_phase == 'initial'
    for name in ('定稿.txt', '定稿.srt'):
        assert '[初译] initial translation' in (library.directory(item['id']) / name).read_text(encoding='utf-8-sig')


@pytest.mark.p1
def test_default_recording_name_does_not_pass_chinese_through_locale_formatting(tmp_path, monkeypatch):
    from datetime import datetime

    import linguaflow.library as module

    class LocaleLimitedClock(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 10, 3, 9, 7)

        def strftime(self, format):
            format.encode('ascii')  # Reproduce Python 3.11 with an ASCII locale.
            return super().strftime(format)

    monkeypatch.setattr(module, 'datetime', LocaleLimitedClock)
    library = Library(tmp_path)
    assert library.create('inbox', {})['name'] == '录音 10月03日 09时07分'


@pytest.mark.p0
def test_failed_atomic_save_keeps_original(tmp_path, monkeypatch):
    library = Library(tmp_path)
    item = library.create("inbox", {})
    caption = Caption(1, 0, 1, "saved", "en")
    library.save(item, [caption])
    from linguaflow.storage_io import Directory
    original = Directory.rename

    def fail(directory, path, target, **kwargs):
        if target == "session.json":
            raise OSError("disk unavailable")
        return original(directory, path, target, **kwargs)

    monkeypatch.setattr(Directory, "rename", fail)
    with pytest.raises(OSError):
        library.save(item, [replace(caption, source="new")])
    assert library.load(item)[1][0].source == "saved"


@pytest.mark.p0
def test_session_path_cannot_escape_library(tmp_path):
    with pytest.raises(ValueError):
        Library(tmp_path).directory("../other")


@pytest.mark.p2
def test_readable_folders_external_rename_and_move(tmp_path):
    library = Library(tmp_path)
    folder = library.folder("课堂")
    child = library.folder("第一周", parent=folder["id"])
    item = library.create(child["id"], {}, name="线性代数")
    library.save(item, [Caption(1, 0, 1, "hello", "en", "你好")], "complete")
    original = tmp_path / "课堂" / "第一周" / "线性代数"
    assert library.directory(item["id"]) == original
    assert (original / "定稿.txt").exists()
    original.rename(original.with_name("矩阵入门"))
    library.refresh()
    assert library.index["sessions"][0]["name"] == "矩阵入门"
    library.move(library.index["sessions"][0], "inbox")
    assert library.directory(item["id"]) == tmp_path / "我的录音" / "矩阵入门"
    assert library.load(item)[1][0].translation == "你好"
    assert not (tmp_path / "library.json").exists()


@pytest.mark.p0
@pytest.mark.parametrize("name", ["", "..", ".hidden", "CON", "con.txt", "a/b", "a\\b", "a:", "test."])
def test_invalid_names_are_rejected_without_creating_files(tmp_path, name):
    library = Library(tmp_path)
    before = list((tmp_path / "我的录音").iterdir())
    with pytest.raises(ValueError):
        library.create("inbox", {}, name=name)
    assert list((tmp_path / "我的录音").iterdir()) == before


@pytest.mark.p0
@pytest.mark.parametrize(('original', 'equivalent'), [
    ('录音', '录音'), ('Café', 'Cafe\u0301'), ('Cafe\u0301', 'Café'),
])
def test_duplicates_and_restore_do_not_overwrite(tmp_path, original, equivalent):
    library = Library(tmp_path)
    first = library.create("inbox", {}, name=original)
    second = library.create("inbox", {}, name=equivalent)
    assert second["name"] == equivalent + " (2)"
    with pytest.raises(FileExistsError):
        library.rename(second, equivalent)
    library.save(first, [Caption(1, 0, 1, "original", "en")])
    token = library.trash(first)
    replacement = library.create("inbox", {}, name=equivalent)
    restored = library.restore_deleted(token)
    assert restored.name == original + " (3)"
    moved = library.create(library.folder("另一个课程")["id"], {}, name=original)
    library.move(moved, "inbox")
    library = Library(tmp_path)
    assert library.directory(moved["id"]).name == original + " (4)"
    assert library.load(first)[1][0].source == "original"
    assert library.load(replacement)[1] == []
    assert library.deleted() == []


@pytest.mark.p0
def test_folder_delete_restore_and_self_move(tmp_path):
    library = Library(tmp_path)
    folder = library.index["folders"][0]
    child = library.folder("子文件夹", parent=folder["id"])
    item = library.create(child["id"], {}, name="保留")
    with pytest.raises(ValueError):
        library.move(folder, child["id"])
    token = library.trash(folder)
    assert not library.index["sessions"]
    restarted = Library(tmp_path)
    restarted.restore_deleted(token)
    assert restarted.directory(item["id"]).is_dir()
    assert len(restarted.index["sessions"]) == 1


@pytest.mark.p0
def test_legacy_migration_is_repeatable_and_keeps_originals(tmp_path):
    import json
    from uuid import uuid4

    source = tmp_path / "legacy"
    source.mkdir()
    identifier = uuid4().hex
    directory = source / identifier
    directory.mkdir()
    original = {"settings": {}, "captions": [asdict(Caption(1, 0, 1, "retained", "en"))]}
    (directory / "session.json").write_text(json.dumps(original), encoding="utf-8")
    (directory / "录音.wav").write_bytes(b"fixture")
    (source / "library.json").write_text(json.dumps({"folders": [{"id": "inbox", "name": "我的录音"}],
        "sessions": [{"id": identifier, "name": "旧录音: 01", "folder": "inbox",
                      "created": "2026-09-14", "state": "complete"}]}), encoding="utf-8")
    library = Library(tmp_path / "new")
    assert library.import_legacy(source) == 1
    assert library.import_legacy(source) == 0
    assert (directory / "session.json").exists()
    assert library.directory(identifier).name == "旧录音- 01"
    assert library.load(library.index["sessions"][0])[1][0].source == "retained"


@pytest.mark.p0
@pytest.mark.parametrize("change", ["retry", "during_import"])
def test_legacy_import_publishes_only_current_source(tmp_path, monkeypatch, change):
    identifier = "a" * 32
    source = tmp_path / "old"
    recording = source / identifier
    recording.mkdir(parents=True)
    item = {"id": identifier, "name": "旧录音", "folder": "inbox",
            "created": "2026-09-14", "state": "complete"}
    Library._write(source / "library.json", {
        "folders": [{"id": "inbox", "name": "我的录音"}], "sessions": [item],
    })
    Library._write(recording / "session.json", {"captions": [], "settings": {}})
    original = (recording / "session.json").read_bytes()
    audio = recording / "片段.wav"
    audio.write_bytes(b"old")
    library = Library(tmp_path / "new")
    marker = library.root / ".legacy-imported.json"
    write = library._write

    def interrupt(path, data):
        if path.name == "session.json":
            if change == "retry":
                raise OSError("模拟转换失败")
            audio.write_bytes(b"new")
        write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(library, "_write", interrupt)
        with pytest.raises(OSError):
            library.import_legacy(source)
    assert not marker.exists()
    reopened = Library(library.root)
    assert identifier not in reopened.paths
    if change == "retry":
        audio.unlink()
    assert reopened.import_legacy(source) == 1
    imported_audio = reopened.directory(identifier) / audio.name
    if change == "retry":
        assert not imported_audio.exists()
    else:
        assert imported_audio.read_bytes() == audio.read_bytes() == b"new"
    assert (recording / "session.json").read_bytes() == original
    assert Library._read(marker) == [str(source.resolve())]
    assert reopened.import_legacy(source) == 0


@pytest.mark.p0
def test_begin_never_overwrites_existing_recording(tmp_path):
    library = Library(tmp_path)
    item = library.create("inbox", {}, name="已有录音")
    (library.directory(item["id"]) / "录音.wav").write_bytes(b"important")
    with pytest.raises(ValueError):
        library.begin(item, {})
    assert (library.directory(item["id"]) / "录音.wav").read_bytes() == b"important"


@pytest.mark.p0
def test_permanent_delete_is_confined_to_trash(tmp_path):
    library = Library(tmp_path)
    retained = library.create("inbox", {}, name="保留")
    removed = library.create("inbox", {}, name="删除")
    token = library.trash(removed)
    with pytest.raises(ValueError):
        library.purge_deleted("../我的录音")
    library.purge_deleted(token)
    assert library.directory(retained["id"]).is_dir()
    assert not library.deleted()



@pytest.mark.p0
def test_deferred_title_survives_save_reload_and_conflict_without_moving_audio(tmp_path):
    library = Library(tmp_path)
    item = library.create('inbox', {}, name='原始路径')
    original = library.directory(item['id'])
    audio = original / '录音.wav'
    audio.write_bytes(b'keep audio')
    library.rename(item, '新名称', defer_directory=True)
    library.save(item, [Caption(1, 0, 1, 'keep caption', 'en')], 'recording')
    reopened = Library(tmp_path)
    restored = next(i for i in reopened.index['sessions'] if i['id'] == item['id'])
    assert restored['name'] == '新名称'
    assert reopened.directory(item['id']) == original
    collision = library.create('inbox', {}, name='新名称')
    with pytest.raises(FileExistsError):
        reopened.rename(restored, restored['pending_name'])
    assert audio.read_bytes() == b'keep audio'
    assert reopened.load(restored)[1][0].source == 'keep caption'
    library.trash(collision)
    reopened.rename(restored, restored['pending_name'])
    assert reopened.directory(item['id']).name == '新名称'
    assert (reopened.directory(item['id']) / '录音.wav').read_bytes() == b'keep audio'
    assert 'pending_name' not in reopened.load(restored)[0]['session']


@pytest.mark.p1
def test_failed_create_never_indexes_an_empty_folder(tmp_path, monkeypatch):
    library = Library(tmp_path)
    def disk_full(*args):
        raise OSError('disk full')
    with monkeypatch.context() as patch:
        patch.setattr(library, '_write', disk_full)
        with pytest.raises(OSError, match='disk full'):
            library.create('inbox', {}, '讲座')
    assert {p.name for p in library.directory('inbox').iterdir()} == {Library.folder_file}
    assert Library(tmp_path).create('inbox', {}, '讲座')['name'] == '讲座'


@pytest.mark.p1
@pytest.mark.parametrize(('before', 'after'), [
    ('Lecture', 'lecture'), ('Café', 'Cafe\u0301'), ('Cafe\u0301', 'Café'),
])
def test_spelling_only_rename_persists_after_reopen(tmp_path, before, after):
    library = Library(tmp_path)
    item = library.create('inbox', {}, before)
    library.rename(item, after)
    assert Library(tmp_path).directory(item['id']).name == after


@pytest.mark.p0
@pytest.mark.parametrize('previously_marked', [False, True])
def test_legacy_import_requires_indexable_metadata_and_allows_repair(tmp_path, previously_marked):
    source = tmp_path / '旧库'
    library = Library(tmp_path / '新库')
    marker = library.root / '.legacy-imported.json'
    item = {'id': 'a' * 32, 'folder': 'inbox', 'name': '讲座', 'state': 'complete'}
    catalog = {'folders': [{'id': 'inbox', 'name': '录音'}], 'sessions': [item]}
    metadata = {'captions': [], 'settings': {}}
    original = source / item['id']
    original.mkdir(parents=True)
    Library._write(original / 'session.json', metadata)
    Library._write(source / 'library.json', catalog)
    if previously_marked:
        damaged = library.directory('inbox') / item['name']
        damaged.mkdir()
        Library._write(damaged / 'session.json', {**metadata, 'version': 2, 'session': item})
        (damaged / '保留.wav').write_bytes(b'fixture')
        Library._write(marker, [str(source.resolve())])
        library = Library(library.root)
        assert library.import_legacy(source) == 0
        assert library.warnings
    else:
        with pytest.raises(ValueError, match='元数据'):
            library.import_legacy(source)
        assert not marker.exists()
        assert {p.name for p in library.directory('inbox').iterdir()} == {Library.folder_file}
    item['created'] = '2026-09-01'
    Library._write(source / 'library.json', catalog)
    assert library.import_legacy(source) == 1
    assert Library(library.root).load(item)[0]['session']['created'] == item['created']
    if previously_marked:
        assert (damaged / '保留.wav').read_bytes() == b'fixture'
    assert library.import_legacy(source) == 0
    assert Library._read(original / 'session.json') == metadata


@pytest.mark.p1
@pytest.mark.parametrize('legacy', [False, True])
def test_restore_tracks_parent_identity_after_rename_or_replacement(tmp_path, legacy):
    import json
    lib = Library(tmp_path)
    folder = lib.folder('原文件夹', parent='inbox')
    item = lib.create(folder['id'], {}, '独立录音')
    payload = (lib.directory(item['id']) / 'session.json').read_bytes()
    token = lib.trash(item)
    if legacy:
        receipt = tmp_path / lib.trash_name / token / 'restore.json'
        data = json.loads(receipt.read_bytes())
        data.pop('parent_id', None)
        receipt.write_text(json.dumps(data), encoding='utf-8')
    lib.rename(folder, '新名字')
    lib.create('inbox', {}, '原文件夹')
    restarted = Library(tmp_path)
    restored = restarted.restore_deleted(token)
    assert restored.parent == restarted.directory(folder['id'])
    assert (restored / 'session.json').read_bytes() == payload
    assert restarted.directory(item['id']) == restored


@pytest.mark.p1
def test_restore_waits_for_missing_parent_despite_same_named_folder(tmp_path):
    lib = Library(tmp_path)
    parent = lib.folder('课程', parent='inbox')
    item = lib.create(parent['id'], {}, '课堂')
    token = lib.trash(item)
    folder_token = lib.trash(parent)
    other = lib.folder('课程', parent='inbox')
    with pytest.raises(ValueError, match='原文件夹'):
        lib.restore_deleted(token)
    assert {r['token'] for r in lib.deleted()} == {token, folder_token}
    assert not (lib.directory(other['id']) / '课堂').exists()
    lib.restore_deleted(folder_token)
    assert lib.restore_deleted(token).parent == lib.directory(parent['id'])


@pytest.mark.p1
def test_legacy_moved_recording_with_conflicting_parent_stays_in_trash(tmp_path):
    import json
    lib = Library(tmp_path)
    created_in = lib.folder('旧课程')
    moved_to = lib.folder('正确课程')
    item = lib.create(created_in['id'], {}, '移动过的录音')
    lib.move(item, moved_to['id'])
    token = lib.trash(item)
    box = tmp_path / lib.trash_name / token
    receipt = box / 'restore.json'
    data = json.loads(receipt.read_bytes())
    data.pop('parent_id')
    receipt.write_text(json.dumps(data), encoding='utf-8')
    before = (box / item['name'] / 'session.json').read_bytes()
    with pytest.raises(ValueError, match='旧回执.*不一致'):
        lib.restore_deleted(token)
    assert (box / item['name'] / 'session.json').read_bytes() == before
    assert lib.deleted()[0]['token'] == token


@pytest.mark.p1
def test_legacy_folder_without_parent_identity_returns_at_library_level(tmp_path):
    import json
    lib = Library(tmp_path)
    parent = lib.folder('课程')
    child = lib.folder('已删除文件夹', parent=parent['id'])
    lesson = lib.create(child['id'], {}, '保留')
    token = lib.trash(child)
    receipt = tmp_path / lib.trash_name / token / 'restore.json'
    legacy = json.loads(receipt.read_bytes())
    legacy.pop('parent_id')
    receipt.write_text(json.dumps(legacy), encoding='utf-8')
    lib.rename(parent, '已移动课程')
    other = lib.folder('课程')
    restored = lib.restore_deleted(token)
    assert restored.parent == lib.root and lib.directory(lesson['id']).parent == restored
    assert not (lib.directory(other['id']) / child['name']).exists()


@pytest.mark.p1
@pytest.mark.parametrize('copy_name', ['A 副本', 'Z 副本'])
@pytest.mark.parametrize('whole_folder', [False, True])
def test_restore_duplicate_recording_retains_both_and_allows_retry(tmp_path, copy_name, whole_folder):
    from shutil import copytree

    library = Library(tmp_path / 'library')
    folder = library.folder('课程')
    item = library.create(folder['id'], {}, 'M 录音')
    original = library.directory(item['id'])
    copy = copytree(original, library.directory('inbox' if whole_folder else folder['id']) / copy_name)
    library.save(item, [Caption(1, 0, 1, '新版', 'zh')])
    expected = (original / 'session.json').read_bytes()
    old = (copy / 'session.json').read_bytes()
    token = library.trash(folder if whole_folder else item)
    with pytest.raises(ValueError, match='标识重复'):
        library.restore_deleted(token)
    assert [row['token'] for row in library.deleted()] == [token]
    assert (copy / 'session.json').read_bytes() == old
    assert library.directory(item['id']) == copy
    copy.rename(tmp_path / 'outside')
    library.restore_deleted(token)
    assert library.directory(item['id']) == original
    assert (original / 'session.json').read_bytes() == expected
    assert not library.deleted()


@pytest.mark.p1
def test_restore_rolls_back_if_copy_appears_during_move(tmp_path, monkeypatch):
    from pathlib import Path
    from shutil import copytree

    library = Library(tmp_path)
    item = library.create('inbox', {}, 'A')
    original = library.directory(item['id'])
    token = library.trash(item)
    rename = Path.rename

    def concurrent_copy(source, target):
        if target == original:
            copytree(source, original.with_name('Z'))
        return rename(source, target)

    monkeypatch.setattr(Path, 'rename', concurrent_copy)
    with pytest.raises(ValueError, match='仍在最近删除'):
        library.restore_deleted(token)
    assert library.deleted()[0]['token'] == token
    assert not original.exists() and library.directory(item['id']) == original.with_name('Z')
