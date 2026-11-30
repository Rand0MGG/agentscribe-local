"""Small deterministic mixed-language retrieval, with original source IDs."""
import re
from collections import Counter

_FULLWIDTH_WORD = re.compile(r'[Ａ-Ｚａ-ｚ０-９＿]')


def fold_width(text):
    return _FULLWIDTH_WORD.sub(lambda match: chr(ord(match[0]) - 0xFEE0), text)


def tokens(text):
    words = re.findall(r'[a-zA-Z0-9_]+|[\u3400-\u9fff]+', fold_width(text).casefold())
    return Counter(token for word in words for token in (
        [word] if word.isascii() or len(word) == 1 else [word[i:i+2] for i in range(len(word)-1)]))


def rank_sources(query, sources):
    wanted = tokens(query)
    if not wanted:
        return []
    scores = {}
    for identifier, source in sources.items():
        found = tokens(source.get('title', '') + ' ' + source['text'])
        score = sum(min(weight, found.get(word, 0)) for word, weight in wanted.items())
        if score:
            scores[identifier] = score
    return sorted(scores, key=scores.__getitem__, reverse=True)


def visual_excerpt(source, query='', quotes=()):
    """Bound generated reading excerpts, retaining the full page image and original source ID."""
    text = source['text']
    if source.get('evidence_type') != 'visual' or len(text.encode('utf-8')) <= 2000:
        return source
    anchors = [text.find(quote) for quote in quotes if quote and quote in text]
    if not anchors:
        searchable = fold_width(text)  # one code point per original character
        anchors = [match.start() for word in tokens(query)
                   if (match := re.search(re.escape(word), searchable, re.IGNORECASE | re.ASCII))]
    start = max(0, min(anchors, default=0) - 80)
    excerpt = text[start:].encode('utf-8')[:2000].decode('utf-8', errors='ignore')
    return {**source, 'text': excerpt, 'text_excerpt': True, 'text_offset': start, 'total_chars': len(text)}


def markdown(view):
    rows = ['# 课堂笔记', '']
    for note in view['notes']:
        if not note.get('user_locked') and note['status'] != 'valid':
            continue
        label = '个人编辑' if note.get('user_locked') else ('课件内容' if note['origin'] == 'material' else '课堂讲述')
        rows.extend([f"## {note['section']}", '', f"{note['text']}\n\n来源：{label}"])
        if note['status'] != 'valid':
            rows.append('来源已变化，待核对；保留个人编辑。')
        for ref in note.get('refs', []):
            source = view['sources'].get(ref['id'], {})
            if source.get('kind') == 'caption':
                rows.append(f"- 录音约 {source.get('start', 0):.1f}–{source.get('end', 0):.1f} 秒：{ref['quote']}")
            else:
                reading = ' · 模型视觉解读' if source.get('evidence_type') == 'visual' else ''
                rows.append(f"- 课件第 {source.get('page', '?')} 页{reading}：{ref['quote']}")
        rows.append('')
    if len(rows) == 2:
        rows.append('暂无已核对的有效笔记。待处理或失效的 AI 内容未导出。')
    return '\n'.join(rows)
