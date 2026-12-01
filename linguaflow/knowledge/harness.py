"""Read-only course tools and validation for cited answers."""
import json

from .api import MAX_REQUEST_IMAGES
from .retrieval import rank_sources

READ_PAGE_BYTES = 5000


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _read_page(sources, ids, offset, limit, start=0, *, notes=False):
    if offset < 0 or limit <= 0 or start < 0:
        return _json({'error': 'Use a nonnegative offset and start, and a positive character limit.'})
    rows = {}
    result = {'notes': rows} if notes else rows
    # Reserve space for the cursor even when the page fills mid-record.
    remaining = READ_PAGE_BYTES - len(_json({**result, 'next_id_index': len(ids)}).encode()) - 1
    for index in range(start, len(ids)):
        key = ids[index]
        if key in rows:
            continue
        row = sources[key]
        text = row['text']
        begin = min(offset, len(text))
        fields = {k: row[k] for k in ('kind', 'start', 'end', 'page', 'evidence_type', 'origin', 'user_locked')
                  if k in row}
        if row.get('title'):
            fields['title'] = row['title'][:160]
        if 'refs' in row:
            fields['source_ids'] = list(dict.fromkeys(ref['id'] for ref in row['refs']))
        fields.update(offset=begin, total_chars=len(text))

        def entry(count):
            end = begin + count
            value = fields.copy()
            if end < len(text):
                value['next_offset'] = end
            value['text'] = text[begin:end]
            return value

        count = min(limit, len(text) - begin, READ_PAGE_BYTES)
        value = entry(count)
        header_bytes = len(_json(key).encode()) + 2  # key, colon and comma
        space = remaining - header_bytes
        length = len(_json(value).encode())
        if length > space:
            # JSON escaping and UTF-8 can take several bytes per character. Bisect
            # only the last entry and never serialize an entire long transcript.
            low, high = 0, count
            while low < high:
                middle = (low + high + 1) // 2
                if len(_json(entry(middle)).encode()) <= space:
                    low = middle
                else:
                    high = middle - 1
            if low == 0:
                result = {'next_id_index': index, **result}
                break
            value = entry(low)
            length = len(_json(value).encode())
        rows[key] = value
        remaining -= header_bytes + length
    return _json(result)


def course_tools(service, job):
    from langchain_core.tools import tool
    sources = job.sources
    pending_images = {}
    @tool
    def read_material_page(identifier: str) -> str:
        """Request a course page image by visual source ID. Request deferred IDs again after the queued images arrive."""
        if (not service.images_enabled or identifier not in sources
                or not sources[identifier].get('image_path')):
            raise ValueError('本页不属于已授权的课程图像。')
        if len(pending_images) >= MAX_REQUEST_IMAGES and identifier not in pending_images:
            return _json({'id': identifier, 'status': 'deferred',
                          'hint': 'Inspect the queued images first, then request this ID again if needed.'})
        pending_images[identifier] = sources[identifier]
        return json.dumps({'id': identifier, 'page': sources[identifier]['page'],
                           'image': 'The page image will be attached to your next user message.'}, ensure_ascii=False)
    @tool
    def search_course_materials(query: str, offset: int = 0) -> str:
        """Search frozen materials, or page through five IDs using an empty query and offset."""
        if offset < 0:
            raise ValueError('检索偏移无效。')
        material = {key: row for key, row in sources.items() if row['kind'] == 'block'}
        ids = rank_sources(query, material) if query.strip() else list(material)
        return json.dumps([{'id': key, 'title': material[key].get('title'), 'page': material[key].get('page')}
                           for key in ids[offset:offset+5]], ensure_ascii=False)
    @tool
    def search_transcript_spans(query: str, offset: int = 0) -> str:
        """Find saved speech, or list it ten spans at a time with an empty query.
        Each preview includes total_chars; read directly at any character offset, including near the end."""
        if offset < 0:
            raise ValueError('检索偏移无效。')
        speech = {key: row for key, row in sources.items() if row['kind'] == 'caption'}
        ids = rank_sources(query, speech) if query.strip() else sorted(speech, key=lambda key: speech[key].get('start', 0))
        return json.dumps({'total': len(ids), 'next_offset': offset+10,
            'spans': [{'id': key, 'start': speech[key].get('start'), 'total_chars': len(speech[key]['text']),
                       'preview': speech[key]['text'][:80]}
                      for key in ids[offset:offset+10]]}, ensure_ascii=False)
    def read(ids, kind, offset, limit):
        if any(key not in sources or sources[key]['kind'] != kind for key in ids):
            raise ValueError('工具引用超出当前任务范围。')
        return _read_page(sources, ids, offset, limit)
    @tool
    def read_material_blocks(ids: list[str], offset: int = 0, limit: int = READ_PAGE_BYTES) -> str:
        """Read selected material IDs. offset/limit measure characters per ID. For more text, read that ID at
        next_offset; for remaining requested IDs, resubmit the list from next_id_index (zero-based)."""
        return read(ids, 'block', offset, limit)
    @tool
    def read_transcript_spans(ids: list[str], offset: int = 0, limit: int = READ_PAGE_BYTES) -> str:
        """Read selected speech IDs at any character offset (use total_chars from search to jump to the end).
        limit is characters per ID. For more speech, read that ID at
        next_offset; for remaining requested IDs, resubmit the list from next_id_index (zero-based)."""
        return read(ids, 'caption', offset, limit)
    @tool
    def read_section_notes(section: str = '', start: int = 0, note_id: str = '', offset: int = 0) -> str:
        """List note sections with an empty section (continue at next_start). Read a section's notes from start
        (continue at next_id_index), or pass note_id and next_offset as offset to continue a single note."""
        if start < 0 or offset < 0:
            return _json({'error': 'Use a nonnegative start and offset.'})
        if not section:
            allowed = set(job.sections)
            names = list(dict.fromkeys(note['section'] for note in job.notes if note['section'] in allowed))
            result = {'sections': []}
            remaining = READ_PAGE_BYTES - len(_json({'sections': [], 'next_start': len(names)}).encode())
            for index in range(start, len(names)):
                size = len(_json(names[index]).encode()) + 1
                if size > remaining:
                    result = {'next_start': index, **result}
                    break
                result['sections'].append(names[index])
                remaining -= size
            return _json(result)
        if section not in job.sections:
            return _json({'notes': {}, 'hint': 'No accessible notes for this section. Use an empty section to list names.'})
        notes = {note['id']: note for note in job.notes if note['section'] == section}
        if note_id and note_id not in notes:
            raise ValueError('笔记不属于当前章节。')
        return _read_page(notes, [note_id] if note_id else list(notes), offset, READ_PAGE_BYTES,
                          0 if note_id else start, notes=True)
    read_tools = [search_course_materials, search_transcript_spans, read_material_blocks,
                  read_transcript_spans, read_section_notes]
    if service.images_enabled:
        read_tools.append(read_material_page)
    return read_tools, pending_images


def validate_references(response, job):
    for ref in response['refs']:
        if ref['id'] not in job.sources or ref['quote'] not in job.sources[ref['id']]['text']:
            raise ValueError('问答引用无效，结果未发布。')
