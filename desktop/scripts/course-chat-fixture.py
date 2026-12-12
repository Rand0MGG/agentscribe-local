"""Local model boundary for the native course chat probe. No provider or credential access."""
import asyncio
import json
import os
import time
from dataclasses import replace

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_deepseek import ChatDeepSeek

from linguaflow.api_connections import APIConnections
from linguaflow.knowledge.storage import KnowledgeStore

edit_note = KnowledgeStore.edit_note
view = KnowledgeStore.view


def disconnect_once(self, identifier, text):
    marker = self.root / '.disconnected'
    if text == '断线时的草稿' and not marker.exists():
        marker.touch()
        os._exit(1)
    return edit_note(self, identifier, text)


KnowledgeStore.edit_note = disconnect_once


def hold_permission_view(self):
    # Let both windows submit a checkbox change against the very same view.
    barrier = self.root / '.hold-view'
    if barrier.exists():
        (self.root / '.view-held').touch()
        deadline = time.monotonic() + 15
        while barrier.exists():
            if time.monotonic() > deadline:
                raise TimeoutError('Probe did not release the permission view')
            time.sleep(.01)
    return view(self)


KnowledgeStore.view = hold_permission_view


async def reply(self, messages, **kwargs):
    question_index = max(i for i, message in enumerate(messages) if message.type == 'human')
    question = messages[question_index].content
    if '等待我取消本轮' in question:
        await asyncio.Future()
    if '给个类比' in question:
        answer = AIMessage(content=json.dumps({'answer': '可以类比为一束光穿过棱镜。', 'refs': []}, ensure_ascii=False))
    elif '请引用讲义' in question:
        materials = json.loads(question)['first_source_ids']
        source = next(row for row in materials if row['kind'] == 'block' and row['page'] == 1)
        quote = 'Light bends in a prism.'
        if not any(message.type == 'tool' for message in messages[question_index + 1:]):
            answer = AIMessage(content='', tool_calls=[{
                'name': 'read_material_blocks', 'args': {'ids': [source['id']]}, 'id': 'read-page-text',
            }])
        else:
            assert quote in messages[-1].content
            answer = AIMessage(content=json.dumps({'answer': '讲义写道，光经过棱镜时会弯折。',
                'refs': [{'id': source['id'], 'quote': quote}]}, ensure_ascii=False))
    elif not any(message.type == 'tool' for message in messages[question_index + 1:]):
        answer = AIMessage(content='', tool_calls=[{
            'name': 'read_transcript_spans', 'args': {'ids': ['caption:1']}, 'id': 'read-evidence',
        }])
    else:
        quote = 'A spectrum has seven bands.'
        if quote not in messages[-1].content:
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
