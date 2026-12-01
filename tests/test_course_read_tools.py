"""Bounded tool receipts preserve all authorized source text and citation positions."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from linguaflow.knowledge.harness import course_tools


def read_tool(name, sources):
    pytest.importorskip('langchain_core')
    tools, _ = course_tools(SimpleNamespace(images_enabled=False), SimpleNamespace(sources=sources))
    return next(tool for tool in tools if tool.name == name)


@pytest.mark.p2
def test_six_short_spans_fit_even_with_large_requested_length():
    sources = {f'caption:{i}': {'kind': 'caption', 'text': f'句子 {i}', 'start': i, 'end': i + 1}
               for i in range(6)}
    reader = read_tool('read_transcript_spans', sources)
    result = json.loads(reader.invoke({'ids': list(sources), 'limit': 4000}))
    assert list(result) == list(sources)
    for key, row in result.items():
        assert row['text'] == sources[key]['text']
        assert row['start'] == sources[key]['start'] and row['end'] == sources[key]['end']
        assert 'next_offset' not in row


@pytest.mark.p2
def test_read_remaining_ids_and_offsets_roundtrip_without_skips():
    fragment = '原文💡"\n\\'
    sources = {f'block:{i}': {'kind': 'block', 'text': fragment * (1100 if i == 0 else 12),
                              'page': i + 1, 'evidence_type': 'native',
                              'image_path': 'private/image', 'image_hash': 'private hash'}
               for i in range(55)}
    reader = read_tool('read_material_blocks', sources)
    pending = [(list(sources), 0)]
    read = {key: '' for key in sources}
    calls = 0
    while pending:
        ids, offset = pending.pop()
        raw = reader.invoke({'ids': ids, 'offset': offset, 'limit': 1000000000})
        assert len(raw.encode('utf-8')) <= 5000 and 'private' not in raw
        result = json.loads(raw)
        calls += 1
        assert calls < 100
        if 'next_id_index' in result:
            assert next(iter(result)) == 'next_id_index'
            index = result.pop('next_id_index')
            assert 0 < index < len(ids)
            pending.append((ids[index:], offset))
        assert result
        for key, row in result.items():
            assert row['page'] == sources[key]['page'] and row['evidence_type'] == 'native'
            assert row['offset'] == len(read[key])
            read[key] += row['text']
            if 'next_offset' in row:
                assert list(row).index('next_offset') < list(row).index('text')
                assert row['next_offset'] == len(read[key]) > offset
                pending.append(([key], row['next_offset']))
    assert calls > 1
    assert read == {key: row['text'] for key, row in sources.items()}


@pytest.mark.p0
def test_unread_ids_still_checked_before_returning_first_page():
    sources = {'caption:1': {'kind': 'caption', 'text': '文字' * 5000},
               'block:1': {'kind': 'block', 'text': '课件'}}
    reader = read_tool('read_transcript_spans', sources)
    for outside in ('caption:other_course', 'block:1'):
        with pytest.raises(ValueError, match='范围'):
            reader.invoke({'ids': ['caption:1', outside]})


@pytest.mark.p2
def test_third_visual_page_is_deferred_until_first_two_are_sent():
    pytest.importorskip('langchain_core')
    images = {f'block:{i}': {'kind': 'block', 'page': i, 'image_path': f'image-{i}'} for i in range(1, 4)}
    service = SimpleNamespace(images_enabled=True)
    tools, pending = course_tools(service, SimpleNamespace(sources=images))
    reader = next(tool for tool in tools if tool.name == 'read_material_page')

    def read(key):
        return json.loads(reader.invoke({'identifier': key}))

    assert read('block:1')['page'] == 1 and read('block:2')['page'] == 2
    assert read('block:1')['page'] == 1
    deferred = read('block:3')
    assert deferred['id'] == 'block:3' and deferred['status'] == 'deferred'
    assert list(pending) == ['block:1', 'block:2']
    with pytest.raises(ValueError, match='授权'):
        read('block:unavailable')
    pending.clear()  # The model dispatcher consumes these two pages.
    assert read('block:3')['page'] == 3 and list(pending) == ['block:3']
    service.images_enabled = False
    with pytest.raises(ValueError, match='授权'):
        read('block:1')


@pytest.mark.p2
def test_requested_character_window_handles_empty_text_end_and_duplicates():
    sources = {'caption:1': {'kind': 'caption', 'text': '甲乙丙丁'},
               'caption:2': {'kind': 'caption', 'text': ''}}
    reader = read_tool('read_transcript_spans', sources)
    result = json.loads(reader.invoke({'ids': ['caption:1', 'caption:1', 'caption:2'], 'offset': 1, 'limit': 2}))
    assert result['caption:1']['text'] == '乙丙' and result['caption:1']['next_offset'] == 3
    assert result['caption:2']['text'] == '' and 'next_offset' not in result['caption:2']
    end = json.loads(reader.invoke({'ids': ['caption:1'], 'offset': 10}))
    assert end['caption:1']['text'] == '' and 'next_offset' not in end['caption:1']
    assert 'error' in json.loads(reader.invoke({'ids': ['caption:1'], 'offset': -1}))
    assert json.loads(reader.invoke({'ids': []})) == {}


@pytest.mark.p2
def test_search_preview_can_locate_end_of_long_utterance_in_one_read():
    text = '前段\n' * 1800 + '末尾记号'
    sources = {'caption:14': {'kind': 'caption', 'start': 28, 'end': 59, 'text': text}}
    search = read_tool('search_transcript_spans', sources)
    preview = json.loads(search.invoke({'query': ''}))['spans'][0]
    assert len(preview['preview']) == 80 and '记号' not in preview['preview']
    reader = read_tool('read_transcript_spans', sources)
    args = {'ids': [preview['id']], 'offset': preview['total_chars'] - 4}
    row = json.loads(reader.invoke(args))['caption:14']
    assert row['text'] == '末尾记号' and 'next_offset' not in row


@pytest.mark.p2
def test_note_directory_and_long_notes_can_be_continued():
    pytest.importorskip('langchain_core')
    sections = tuple(f'{i}-' + '节' * 100 for i in range(60))
    notes = [{'id': f'n{i}', 'section': section, 'text': 'e' * 9,
              'refs': [{'id': 'caption:1', 'quote': 'source'}]} for i, section in enumerate(sections)]
    notes[0]['text'] = '长📝' * 1500
    notes.append({'id': 'next_id_index', 'section': sections[0], 'text': '最后一句。', 'refs': []})
    job = SimpleNamespace(sources={}, sections=sections, notes=notes)
    tools, _ = course_tools(SimpleNamespace(images_enabled=False), job)
    reader = next(tool for tool in tools if tool.name == 'read_section_notes')
    start = 0
    seen = []
    while start < len(sections):
        raw = reader.invoke({'start': start})
        directory = json.loads(raw)
        assert 0 < len(raw.encode()) <= 5000
        seen.extend(directory['sections'])
        following = directory.get('next_start', len(sections))
        assert following > start
        start = following
    assert seen == list(sections)
    assert json.loads(reader.invoke({'section': '不存在的章节'}))['notes'] == {}
    args = {'section': sections[0]}
    first = json.loads(reader.invoke(args))
    assert first['next_id_index'] == 1
    assert first['notes']['n0']['source_ids'] == ['caption:1']
    assert json.loads(reader.invoke({**args, 'start': 1}))['notes']['next_id_index']['text'] == '最后一句。'
    row = first['notes']['n0']
    text = row['text']
    while 'next_offset' in row:
        assert row['next_offset'] == len(text) > 0
        row = json.loads(reader.invoke({**args, 'note_id': 'n0', 'offset': row['next_offset']}))['notes']['n0']
        text += row['text']
    assert text == notes[0]['text']
    with pytest.raises(ValueError, match='章节'):
        reader.invoke({**args, 'note_id': 'n10'})


@pytest.mark.p2
def test_general_answer_can_ignore_matching_page_with_unavailable_image(tmp_path, dsh_runtime):
    pytest.importorskip('langchain_deepseek')
    from langchain_core.messages import AIMessage
    from test_knowledge_api import ScriptedModel

    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.dsh_chat import run_course_agent
    from linguaflow.knowledge.schemas import NoteJob

    model = ScriptedModel(responses=[AIMessage(content=json.dumps({'answer': '三角形有三条边。', 'refs': []}))])
    service = CourseModelService(model=model, images_enabled=True)
    source = {'kind': 'block', 'text': 'triangle', 'page': 1, 'title': 'triangle', 'evidence_type': 'visual',
              'image_path': str(tmp_path / 'missing.png'), 'image_hash': 'unavailable'}
    job = NoteJob('job', 'epoch', 0, {'block:demo:1:visual': source}, ('geometry',),
                  question='What is a triangle?', mode='question')
    result = asyncio.run(run_course_agent(service, job))
    assert result['answer'] == '三角形有三条边。' and service.budget.calls == 1
