"""Local model boundary for the native course chat probe. No provider or credential access."""
import asyncio
import json
from dataclasses import replace

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_deepseek import ChatDeepSeek

from linguaflow.api_connections import APIConnections


async def reply(self, messages, **kwargs):
    question_index = max(i for i, message in enumerate(messages) if message.type == 'human')
    question = messages[question_index].content
    receipts = [message for message in messages[question_index + 1:] if message.type == 'tool']
    if '等待我取消本轮' in question:
        await asyncio.Future()
    if '给个类比' in question:
        answer = AIMessage(content=json.dumps({'answer': '可以类比为一束光穿过棱镜。', 'refs': []}, ensure_ascii=False))
    elif '请引用讲义' in question:
        materials = json.loads(question)['first_source_ids']
        source = next(row for row in materials if row['kind'] == 'block' and row['page'] == 1)
        quote = 'Light bends in a prism.'
        if not receipts:
            answer = AIMessage(content='', tool_calls=[{
                'name': 'read_material_blocks', 'args': {'ids': [source['id']]}, 'id': 'read-page-text',
            }])
        else:
            assert quote in messages[-1].content
            answer = AIMessage(content=json.dumps({'answer': '讲义写道，光经过棱镜时会弯折。',
                'refs': [{'id': source['id'], 'quote': quote}]}, ensure_ascii=False))
    elif '请说明这节课的波段。' in question and not receipts:
        answer = AIMessage(content='', tool_calls=[{
            'name': 'read_transcript_spans', 'args': {}, 'id': 'missing-ids',
        }])
    elif not receipts or receipts[-1].tool_call_id == 'missing-ids':
        if receipts:
            assert 'ids' in receipts[-1].content and 'invalid arguments' in receipts[-1].content
        answer = AIMessage(content='', tool_calls=[{
            'name': 'read_transcript_spans', 'args': {'ids': ['caption:1', 'caption:0'] if receipts else ['caption:1']},
            'id': 'read-evidence',
        }])
    else:
        quote = 'A spectrum has seven bands.'
        if json.loads(receipts[-1].content)['caption:1']['text'] != quote:
            raise AssertionError('The course tool did not return the expected saved speech.')
        if '接着解释' in question:
            if not any(item.type == 'ai' and '首轮提到七个波段' in item.content for item in messages[:question_index]):
                raise AssertionError('The follow-up lost its saved assistant turn.')
            text = '上一轮的七个波段来自这句课堂原文。'
        else:
            text = '首轮提到七个波段。'
        result = {'answer': text, 'refs': [{'id': 'caption:1', 'quote': quote}]}
        answer = AIMessage(content=json.dumps(result, ensure_ascii=False))
    return ChatResult(generations=[ChatGeneration(message=answer)])


APIConnections.resolve = lambda self: replace(self.current(), api_key='local-probe')
ChatDeepSeek._agenerate = reply
