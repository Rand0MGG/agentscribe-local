"""Shared desktop method contract; domain-specific checks stay with their owners."""
import json
import math
from pathlib import Path

CONTRACT = json.loads(Path(__file__).with_name('desktop_contract.json').read_text(encoding='utf-8'))
MAX_FRAME_BYTES = 16 * 1024 * 1024


def response_lines(value):
    """Keep each caption snapshot atomic for consumers, even across JSONL frames."""
    line = json.dumps(value, ensure_ascii=False, allow_nan=False)
    # Small messages cannot exceed the byte limit, even at four bytes per scalar.
    # Reserve CRLF for the Windows text stream.
    if len(line) * 4 + 2 <= MAX_FRAME_BYTES or len(line.encode('utf-8')) + 2 <= MAX_FRAME_BYTES:
        yield line
        return
    page = value.get('data') if value.get('event') == 'captions' else value.get('result')
    if isinstance(page, dict):
        page = page.get('captions', page.get('page', page))
    if not isinstance(page, dict) or 'generation' not in page or not isinstance(page.get('rows'), list):
        # Other messages remain subject to the bridge's ordinary frame limit.
        yield line
        return
    # The dispatcher writes one whole response before processing the next one.
    # Split at Unicode boundaries, including within exceptionally long rows.
    # Measure the envelope using the widest possible index and count. The
    # inner JSON has no raw control characters, so quoting it again costs at
    # most four UTF-8 bytes per character (two for quotes and backslashes).
    part = {'captionPart': len(line), 'count': len(line), 'request': value.get('id'),
            'generation': page['generation'], 'revision': page.get('revision'), 'text': ''}
    size = (MAX_FRAME_BYTES - len(json.dumps(part)) - 2) // 4
    part['count'] = (len(line) + size - 1) // size
    for index in range(part['count']):
        part.update(captionPart=index, text=line[index * size:(index + 1) * size])
        yield json.dumps(part, ensure_ascii=False)


def validate_params(method, params):
    spec = CONTRACT[method]
    fields = spec.get('backendParams', spec['params'])
    if not isinstance(params, dict) or params.keys() - fields.keys():
        raise ValueError('操作参数包含未知字段或不是对象。')
    for name, field in fields.items():
        if name not in params:
            if not field.get('optional'):
                raise ValueError(f'缺少操作参数：{name}')
            continue
        value = params[name]
        if value is None and field.get('nullable'):
            continue
        valid = {'string': lambda: isinstance(value, str),
                 'boolean': lambda: type(value) is bool,
                 'number': lambda: type(value) in (int, float) and math.isfinite(value),
                 'object': lambda: isinstance(value, dict)}[field['type']]()
        if not valid:
            raise ValueError(f'操作参数类型无效：{name}')
