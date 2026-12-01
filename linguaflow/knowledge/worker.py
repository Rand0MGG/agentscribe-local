"""Owned JSON-lines worker for local materials and bounded optional cloud tasks."""
import asyncio
import json
import os
import sqlite3
import sys
from dataclasses import asdict, replace
from threading import Thread

from .. import diagnostic_log
from ..api_connections import LEGACY_ROUTE, APIConnections
from ..core import Caption
from ..library import Library
from .api import CourseModelService, model_identity
from .dsh_chat import evidence_scope, host_script, run_course_agent
from .files import FileChecks, checked_path, local_path, material_cache, read_json, write_json, write_text
from .glossary import compile_context, term_text
from .materials import course_for_folder, import_document, locate_course, read_blocks
from .permissions import LEGACY_RECIPIENT, allowed, recipient, set_grants
from .readings import load_readings, save_reading, validate_reading, visual_blocks
from .rendering import image_bytes, page_images, render_material
from .retrieval import markdown
from .schemas import Term, fingerprint
from .session import has_notes_grant, read_manifest, write_manifest
from .storage import KnowledgeStore, TurnTrajectory


def emit(value):
    sys.stdout.write(json.dumps(value, ensure_ascii=False) + '\n')
    sys.stdout.flush()


class KnowledgeWorker:
    def __init__(self, notify=emit, connections=None):
        self.notify = notify
        self.connections = connections if connections is not None else APIConnections()
        self.library = self.item = self.store = None
        self.course_path = self.course = None
        self.blocks = []
        self.coverage = {}
        self.task = None
        self.automatic = False
        self.last_started = 0.
        self.last_checked = 0.
        self.last_error = False
        self.material_error = ''
        self.last_view_course = None
        self.checked_materials = None
        self.synced_store = None
        self.active_trajectory = None

    def identity(self):
        """Re-resolve and verify identity before every write/publication, including external moves."""
        self.library.refresh()
        directory = self.library.directory(self.item['id'])
        if (local_path(directory) != local_path(self.store.path.parent.parent)
                or read_json(directory / 'session.json')['session']['id'] != self.item['id']):
            raise ValueError('录音位置已变化，请重新打开课程资料。')
        self.manifest = read_manifest(self.library, self.item['id'])
        self.load_course()

    def load_course(self):
        self.material_error = ''
        if self.manifest['course_id']:
            try:
                self.course_path, self.course = locate_course(self.library, self.manifest['course_id'])
            except (FileNotFoundError, ValueError) as exc:
                self.course_path = self.course = None
                self.material_error = str(exc)

    def sync_materials(self, checks=None):
        identity = (self.course_path, fingerprint((self.course or {}).get('documents', [])))
        if checks and self.checked_materials == (checks, identity) and checks.unchanged():
            return
        previous = self.blocks
        try:
            self.blocks = read_blocks(self.library, self.course_path, self.course, checks) if self.course else []
            visual, self.coverage = visual_blocks(self.library, self.course_path, self.blocks, self.course['documents'], checks) if self.course else ([], {})
            self.blocks += visual
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.blocks = []
            self.coverage = {}
            self.material_error = str(exc)
        if self.blocks != previous or self.synced_store is not self.store:
            self.store.materials(self.blocks)
            self.synced_store = self.store
        self.checked_materials = (checks, identity) if checks and not self.material_error else None

    def view(self):
        # Local notes, source previews and export still work when a connection store is unavailable.
        try:
            route = self.connections.current()
            model_error = ''
        except (OSError, ValueError, sqlite3.Error):
            route = None
            model_error = '无法读取 API 配置，请打开 API 管理检查连接。'
        target = recipient(route)
        notes_allowed = self.notes_allowed(target)
        course = self.scoped_course(target)
        view = self.store.view()
        refs = {ref['id'] for note in view['notes'] for ref in note.get('refs', [])}
        captions = {key: row for key, row in view['sources'].items() if row['kind'] == 'caption'}
        if captions:
            refs.add(max(captions, key=lambda key: captions[key]['event_seq']))
        view['sources'] = {key: row for key, row in view['sources'].items() if key in refs}
        manifest = {key: value for key, value in self.manifest.items() if key != 'cloud_grants'}
        value = {'type': 'view', 'manifest': {**manifest, 'notes_cloud': notes_allowed}, **view,
                     'material_error': self.material_error, 'model_target': target, 'model_error': model_error,
                     'model_name': route.name if route else '', 'model_id': route.model if route else '',
                     'model_connection_id': route.connection_id if route else '', 'model_base_url': route.base_url if route else '',
                     'reading_coverage': self.coverage,
                     'automatic_paused': notes_allowed and (not self.automatic or self.last_error),
                     'course_options': [{'id': row['id'], 'name': self.library.folder_label(row['id'])}
                                        for row in self.library.index['folders']],
                     'course_folder_id': next((row['id'] for row in self.library.index['folders'] if self.course_path
                        and self.library.directory(row['id']) == local_path(self.course_path.parent.parent)), ''),
                     'busy': self.task is not None and not self.task.done()}
        if host_script().is_file():
            value['conversation'] = self.store.conversation(self.manifest['course_id'])
            trace = self.active_trajectory
            value['active_trajectory'] = (trace.marker() if trace and trace.session_id == self.item['id']
                                          and trace.course_id == self.manifest['course_id'] else None)
        digest = fingerprint([course, target, self.material_error, [(row.id, row.version) for row in self.blocks]])
        if digest != self.last_view_course:
            rendered = {}
            for row in (self.course or {}).get('documents', []):
                pages = [block for block in self.blocks if block.document_id == row['id'] and block.evidence_type == 'native']
                try:
                    page_images(self.library, material_cache(self.library, self.course_path, row), row['id'], len(pages))
                except (OSError, ValueError, KeyError, TypeError):
                    continue  # Native text remains usable before local pages are prepared.
                rendered[row['id']] = row
            display = [{**asdict(block),
                'text': block.text[:1600] if block.evidence_type == 'visual' else block.text,
                'preview_truncated': block.evidence_type == 'visual' and len(block.text) > 1600} for block in self.blocks]
            for block in display:
                if block['document_id'] in rendered and block['evidence_type'] == 'native':
                    block['preview_image_path'] = str(checked_path(self.library.root,
                        material_cache(self.library, self.course_path, rendered[block['document_id']]) /
                        'pages' / f'page-{block["page"]:04d}.png'))
            value.update(course=course, blocks=display)
            self.last_view_course = digest
        self.notify(value)

    def scoped_course(self, target):
        if self.course is None:
            return None
        course = {key: value for key, value in self.course.items() if key != 'cloud_grants'}
        if target != LEGACY_RECIPIENT:
            for field in ('material_cloud', 'material_images_cloud'):
                course[field] = allowed(self.course, field, target)
        return course

    def course_version(self, route=LEGACY_ROUTE):
        return fingerprint([self.scoped_course(recipient(route)) or {}, [(row.id, row.version) for row in self.blocks]])

    def notes_allowed(self, target):
        return allowed(self.manifest, 'notes_cloud', target)

    def images_allowed(self, target):
        return allowed(self.course, 'material_cloud', target) and allowed(self.course, 'material_images_cloud', target)

    def authorize(self, operation, course_id=None, job=None, checks=None, route=None):
        """Read the current consent before dispatch, including every harness model turn."""
        self.identity()
        if self.task is not None and self.task.cancelling():
            raise asyncio.CancelledError
        if course_id is not None and self.manifest['course_id'] != course_id:
            raise ValueError('课程关联已变化，未发起后续模型请求。')
        current = self.connections.current()
        if route is not None and model_identity(current) != model_identity(route):
            raise ValueError('所选 API 连接或模型已变化，请重新开始任务。')
        target = recipient(current)
        if operation == 'extract':
            if not self.images_allowed(target):
                raise ValueError('课件上传许可已关闭，未发起模型请求。')
        elif not self.notes_allowed(target):
            raise ValueError('笔记上传许可已关闭，未发起模型请求。')
        if job is not None:
            self.sync_materials(checks)
            if self.material_error:
                raise ValueError('课件来源已变化或不可用，未发起后续模型请求；已保存笔记保留。')
            _, saved = self.library.load(self.item)
            self.store.verify_saved(saved)
            self.store.validate_job(job)
            if operation == 'chat' and job.course_version != self.course_version(current):
                raise ValueError('课程资料或许可已变化，请重新提问。')

    def cancel(self):
        if self.task is not None and not self.task.done() and not self.task.cancelling():
            self.task.cancel()
        self.automatic = False

    def read_trajectory(self, value):
        # Local read only. An inaccessible page must not finish or fail an unrelated active chat.
        response = {key: value[key] for key in ('session_id', 'course_id', 'turn_id', 'request', 'offset')}
        response['type'] = 'trajectory_page'
        try:
            self.identity()
            session_id, course_id = response['session_id'], response['course_id']
            if (self.item['id'], self.manifest['course_id']) != (session_id, course_id):
                raise ValueError('录音或课程关联已变化，请重新打开轨迹。')
            trace = self.active_trajectory
            turn_id, offset = response['turn_id'], response['offset']
            if trace and (trace.session_id, trace.course_id, trace.turn_id) == (session_id, course_id, turn_id):
                response.update(trace.page(offset))
            else:
                response.update(self.store.trajectory_page(course_id, turn_id, offset))
        except (OSError, ValueError, KeyError, sqlite3.Error):
            response.update(text='', end_offset=response['offset'], next_offset=None, count=0,
                            message='无法读取本轮轨迹，请确认录音和课程仍已打开，再重试。')
        self.notify(response)

    async def command(self, value):
        operation = value['operation']
        if operation == 'open':
            self.active_trajectory = None
            self.library = Library(value['root'])
            self.item = next(row for row in self.library.index['sessions'] if row['id'] == value['identifier'])
            self.manifest = read_manifest(self.library, self.item['id'])
            if self.manifest['course_id']:
                self.load_course()
            else:
                self.course_path, self.course = course_for_folder(self.library, value['folder_id'], create=True)
                self.manifest['course_id'] = self.course['id']
                self.manifest['asr_context'] = compile_context((Term(**row) for row in self.course['terms']),
                    ((row['id'], row['version']) for row in self.course['documents'])).to_dict()
                write_manifest(self.library, self.manifest)
            self.store = KnowledgeStore(self.library.root, self.library.directory(self.item['id']), self.item['id'], value['epoch'])
            _, captions = self.library.load(self.item)
            self.store.saved(captions, authoritative=True)
            if value.get('live') is not None:
                self.store.live_snapshot([Caption(**row) for row in value['live']])
            self.sync_materials()
            self.automatic = has_notes_grant(self.manifest) and not self.material_error
            self.view()
            return
        if self.store is None:
            raise ValueError('请先打开一段录音。')
        if operation == 'trajectory':
            self.read_trajectory(value)
            return
        if operation == 'caption':
            self.store.observe(Caption(**value['caption']))
            return  # Do not re-send a whole course on each ASR result.
        if operation == 'saved':
            self.identity()
            self.store.saved([Caption(**row) for row in value['captions']])
            self.view()
            if value.get('final'):
                self.last_started = 0.
            return
        if operation == 'cancel':
            self.cancel()
            if self.task is not None and not self.task.done():
                try:
                    await self.task
                    return  # The task reports completion after releasing its resources.
                except asyncio.CancelledError:
                    pass  # Cancelled before its coroutine entered the cleanup block.
            self.notify({'type': 'status', 'message': '课程任务已取消；点击更新笔记可继续自动更新，已保存内容保留。', 'busy': False})
            return
        self.identity()
        if operation in ('import', 'terms', 'extract', 'preview') and self.course is None:
            raise ValueError('关联课程不可用，请恢复资料或选择课程重新关联。')
        if operation == 'import':
            if self.task is not None and not self.task.done():
                raise ValueError('请先取消当前课程任务。')
            folder = next(row for row in self.library.index['folders']
                          if self.library.directory(row['id']) == local_path(self.course_path.parent.parent))
            self.notify({'type': 'status', 'message': '正在本地读取课件，可取消。', 'busy': True, 'operation': 'import'})
            self.task = asyncio.create_task(self.import_task(folder['id'], value['path']))
        elif operation == 'terms':
            if value.get('course_id', self.course['id']) != self.course['id']:
                raise ValueError('课程关联已变化，未保存旧课程术语。请重新选择课程后保存。')
            terms = [Term(term_text(row['canonical']), tuple(term_text(alias) for alias in row.get('aliases', [])),
                          tuple(row.get('evidence_ids', [])), bool(row['approved']), row.get('origin', 'manual'))
                     for row in value['terms']]
            if len(terms) > 200:
                raise ValueError('术语过多，请只保留本次课程需要的术语。')
            self.course['terms'] = [asdict(term) for term in terms]
            write_json(self.library.root, self.course_path, self.course)
            self.manifest['asr_context'] = compile_context(terms, ((row['id'], row['version'])
                for row in self.course['documents'])).to_dict()
            write_manifest(self.library, self.manifest)
            self.notify({'type': 'terms_saved', 'course_id': self.course['id'],
                         'terms_version': fingerprint(value['terms'])})
            self.view()
        elif operation == 'permission':
            if type(value.get('materials')) is not bool or type(value.get('notes')) is not bool:
                raise ValueError('上传许可格式无效，请重新确认。')
            target = recipient(self.connections.current())
            if (value.get('model_target', LEGACY_RECIPIENT) != target
                    or (value['notes'] or value['materials']) and not target):
                raise ValueError('API 连接已变化，请刷新课程资料后重新确认上传许可。')
            self.cancel()
            if self.course:
                set_grants(self.course, target, material_cloud=value['materials'], material_images_cloud=value['materials'])
                write_json(self.library.root, self.course_path, self.course)
            elif value['materials']:
                raise ValueError('课程资料不可用，请恢复或重新关联后再允许课件上传。')
            set_grants(self.manifest, target, notes_cloud=value['notes'])
            write_manifest(self.library, self.manifest)
            self.automatic = has_notes_grant(self.manifest) and not self.material_error
            self.last_error = False
            self.view()
        elif operation == 'associate':
            self.cancel()
            self.course_path, self.course = course_for_folder(self.library, value['folder_id'], create=True)
            self.manifest['course_id'] = self.course['id']
            self.active_trajectory = None
            self.manifest['notes_cloud'] = False
            self.manifest.pop('cloud_grants', None)
            self.manifest['asr_context'] = compile_context((Term(**row) for row in self.course['terms']),
                ((row['id'], row['version']) for row in self.course['documents'])).to_dict()
            write_manifest(self.library, self.manifest)
            self.material_error = ''
            self.sync_materials()
            self.view()
        elif operation == 'edit':
            self.store.edit_note(value['id'], value['text'])
            self.notify({'type': 'note_saved', 'id': value['id'], 'request': value.get('request')})
            self.view()
        elif operation == 'export':
            self.sync_materials()
            _, saved = self.library.load(self.item)
            self.store.verify_saved(saved)
            write_text(self.library.root, checked_path(self.library.root,
                self.library.directory(self.item['id']) / '课堂笔记.md'), markdown(self.store.view()))
            self.notify({'type': 'status', 'message': '已保存课堂笔记.md，可在录音文件夹查看。', 'busy': False})
        elif operation == 'preview':
            if self.task is not None and not self.task.done():
                raise ValueError('请先取消当前课程任务。')
            self.sync_materials()
            if self.material_error or not self.blocks:
                raise ValueError('课件资料不可用，请恢复原件或重新导入；已有内容保留。')
            self.task = asyncio.create_task(self.preview_task())
            self.notify({'type': 'status', 'message': '正在本机准备原页，不上传课件，可取消。', 'busy': True, 'operation': 'preview'})
        elif operation in ('extract', 'notes', 'organize', 'question', 'chat'):
            self.start_task(operation, value.get('question', ''), value.get('section', ''), value.get('request'))
        elif operation == 'view':
            self.sync_materials()
            self.view()
        else:
            raise ValueError('未知课程操作。')

    def start_task(self, operation, question='', section='', request=None):
        if self.task is not None and not self.task.done():
            raise ValueError('已有课程任务正在处理，请等待或取消。')
        if operation == 'chat':
            if not host_script().is_file():
                raise ValueError('课程对话组件缺失，请重新构建桌面端或修复安装。')
            if not isinstance(question, str) or not question.strip() or len(question) > 800:
                raise ValueError('请输入不超过 800 个字符的课程问题。')
            if request is not None and (not isinstance(request, str) or not 0 < len(request) <= 160):
                raise ValueError('对话请求标识无效，请重新提问。')
        route = self.connections.current()
        if route is None:
            raise ValueError('请先在 API 管理中选择课程模型。')
        target = recipient(route)
        if operation == 'extract' and not self.images_allowed(target):
            raise ValueError('请先允许将本课程的课件页面图像和文字发送给所选 API 连接。')
        if operation != 'extract' and not self.notes_allowed(target):
            raise ValueError('请先允许将本段录音的已保存定稿文字和相关课件发送给所选 API 连接。')
        self.sync_materials()
        if self.material_error:
            raise ValueError('课程资料不可用或校验失败，请恢复原件或重新关联课程；原笔记保留。')
        if operation in ('notes', 'organize') and any(not row['complete'] for row in self.coverage.values()):
            raise ValueError('课件尚未完成全页视觉读取，请先点击“完整阅读并提取术语”；原笔记保留。')
        self.last_started = asyncio.get_running_loop().time()
        self.last_error = False
        if operation == 'chat':
            self.active_trajectory = None
        if operation == 'notes':
            self.automatic = True
        self.task = asyncio.create_task(self.cloud_task(operation, question, section, route, request))
        self.notify({'type': 'status', 'message': '正在处理课程资料，可取消。', 'busy': True, 'operation': operation})

    async def import_task(self, folder_id, path):
        try:
            await import_document(self.library, folder_id, path)
            self.identity()
            self.sync_materials()
            self.view()
            total = sum(row['total'] for row in self.coverage.values())
            read = sum(row['read'] for row in self.coverage.values())
            self.notify({'type': 'status', 'message': f'课件已在本地导入 · 视觉读取 {read}/{total} 页；允许上传后可完整阅读并提取术语。', 'busy': False})
        except asyncio.CancelledError:
            self.notify({'type': 'status', 'message': '课件导入已取消，已有材料和笔记保留。', 'busy': False})
        except Exception as exc:
            self.error(exc)
        finally:
            self.notify({'type': 'idle', 'busy': False})

    async def preview_task(self):
        course_id = self.manifest['course_id']
        try:
            descriptors = list(self.course['documents'])
            for descriptor in descriptors:
                pages = [row for row in self.blocks if row.document_id == descriptor['id'] and row.evidence_type == 'native']
                await render_material(self.library, self.course_path, descriptor, len(pages))
                self.identity()
                if self.manifest['course_id'] != course_id or descriptor not in self.course['documents']:
                    raise ValueError('课程资料已变化，请重新准备本地原页。')
            self.last_view_course = None
            self.sync_materials()
            self.view()
            self.notify({'type': 'status', 'message': '本地原页已准备，可离线核对；没有上传课件。', 'busy': False})
        except asyncio.CancelledError:
            self.notify({'type': 'status', 'message': '本地原页准备已取消，原件和已有内容保留。', 'busy': False})
        except Exception as exc:
            self.error(exc)
        finally:
            self.notify({'type': 'idle', 'busy': False})

    async def cloud_task(self, operation, question, section, route, request=None):
        service = None
        checks = FileChecks(self.library.root)
        completion = {'type': 'idle', 'busy': False}
        try:
            self.authorize(operation, route=route)
            self.sync_materials(checks)
            if self.material_error:
                raise ValueError('课程资料不可用或校验失败，请恢复后重试；没有发起模型请求。')
            _, persisted = self.library.load(self.item)
            self.store.verify_saved(persisted)
            course_version = self.course_version(route)
            job = None
            if operation != 'extract':
                job = self.store.make_job(course_version, question, 'question' if operation == 'chat' else operation, section)
                if job is None:
                    self.notify({'type': 'status', 'message': '暂无可更新内容；需要已保存的定稿原文。', 'busy': False})
                    return
                if job.mode == 'question':
                    job = replace(job, visual_coverage=(sum(row['read'] for row in self.coverage.values()),
                                                        sum(row['total'] for row in self.coverage.values())))
            course_id = self.manifest['course_id']
            service = CourseModelService(route=route, resolve=self.connections.resolve,
                notify=lambda usage: self.notify({'type': 'usage', **usage}),
                before_request=lambda: self.authorize(operation, course_id, job, checks, route),
                before_image_request=lambda: self.authorize('extract', course_id, job, checks, route),
                page_count=sum(row.evidence_type == 'native' for row in self.blocks) if operation == 'extract' else 0,
                images_enabled=self.images_allowed(recipient(route)))
            if operation == 'extract':
                await self.extract_batches(service, course_version, route)
                self.view()
                return
            batches = 0
            while job is not None:
                if operation == 'chat':
                    scope = evidence_scope(job, service.images_enabled, route)
                    activity = []
                    trace = self.active_trajectory = TurnTrajectory(self.item['id'], course_id, job.id, request)

                    def report_trajectory(event):
                        trace.append(event)
                        self.notify({'type': 'chat_trajectory', **trace.marker()})

                    def report_activity(action):
                        activity.append(action)
                        self.notify({'type': 'chat_activity', 'action': action,
                            'session_id': self.manifest['session_id'], 'course_id': course_id})

                    result = await run_course_agent(service, job, self.store.conversation(course_id, scope),
                                                    on_activity=report_activity, on_trajectory=report_trajectory)
                    result = {**result, 'activity': activity}
                elif operation == 'notes':
                    result = await service.update_notes(job)
                else:
                    result = await run_course_agent(service, job)
                # Let queued changes invalidate a late result before publication.
                await asyncio.sleep(0)
                self.authorize(operation, course_id, route=route)
                self.sync_materials(checks)
                if self.material_error:
                    raise ValueError('课件原件或缓存已变化，请恢复后重试；旧结果未发布。')
                _, saved = self.library.load(self.item)
                self.store.verify_saved(saved)
                if operation == 'chat':
                    if job.course_version != self.course_version(route):
                        raise ValueError('课程资料或许可已变化，旧回答未保存。')
                    self.store.save_turn(job, course_id, scope, result, trace)
                    self.active_trajectory = None
                elif operation == 'question':
                    self.store.validate_job(job, require_latest=True)
                    self.notify({'type': 'answer', **result, 'event_seq': job.event_seq,
                        'notes_version': job.notes_version, 'sources': {ref['id']: {
                            key: job.sources[ref['id']].get(key) for key in (
                                'kind', 'start', 'end', 'page', 'title', 'source_version', 'evidence_type')}
                            for ref in result['refs']}})
                else:
                    self.store.publish(job, result)
                    write_text(self.library.root, self.library.directory(self.item['id']) / '课堂笔记.md', markdown(self.store.view()))
                self.view()
                batches += 1
                if operation != 'organize' or not job.remaining_note_ids:
                    break
                self.notify({'type': 'status', 'message': f'课后整理已保存 {batches} 批，继续处理剩余笔记，可取消。', 'busy': True})
                job = self.store.make_job(course_version, mode='organize', section=section,
                    note_ids=job.remaining_note_ids)
        except asyncio.CancelledError:
            completion = {'type': 'status', 'message': '任务已取消，已保存内容保留。', 'busy': False}
        except Exception as exc:
            self.last_error = True
            try:
                self.view()
            except (OSError, ValueError):
                pass
            self.error(exc)
        finally:
            self.checked_materials = None
            if service is not None:
                try:
                    self.identity()
                    write_json(self.library.root, self.store.path.parent / 'last_usage.json', service.budget.view())
                except (OSError, ValueError, KeyError):
                    pass
                finally:
                    await service.close()
            self.notify(completion)

    async def extract_batches(self, service, version, route=LEGACY_ROUTE):
        """Every native page gets an image request; blank pages count, validated readings resume."""
        checks = FileChecks(self.library.root)
        try:
            self.sync_materials(checks)
            await self._extract_pages(service, version, checks, route)
        finally:
            self.checked_materials = None  # No validation memo survives the owned task.

    async def _extract_pages(self, service, version, checks, route):
        native = [row for row in self.blocks if row.evidence_type == 'native']
        if not native:
            raise ValueError('请先导入课件。')
        completed, omitted = 0, 0
        course_id = self.manifest['course_id']
        descriptors = list(self.course['documents'])
        for descriptor in descriptors:
            pages = [row for row in native if row.document_id == descriptor['id']]
            target = recipient(route)
            expected_course = fingerprint(self.scoped_course(target))
            self.notify({'type': 'status', 'message': f'正在本机渲染 {descriptor["name"]} 的全部页面，可取消。', 'busy': True})
            manifest = await render_material(self.library, self.course_path, descriptor, len(pages))
            self.authorize('extract', course_id, route=route)
            self.sync_materials(checks)
            if (self.material_error or fingerprint(self.scoped_course(target)) != expected_course
                    or [row for row in self.blocks if row.evidence_type == 'native'] != native):
                raise ValueError('渲染期间课程资料已变化，没有发送旧页面。')
            version = self.course_version(route)
            try:
                cache = load_readings(self.library, self.course_path, descriptor['id'], checks)
            except (ValueError, TypeError):
                cache = {}
            for block, image in zip(pages, manifest['images']):
                self.authorize('extract', course_id, route=route)
                self.sync_materials(checks)
                if self.material_error or self.course_version(route) != version:
                    raise ValueError('课程资料已变化，旧页面未上传；请重新阅读。')
                location = checked_path(self.library.root,
                    material_cache(self.library, self.course_path, descriptor) / 'pages' / image['path'])
                reused = True
                try:
                    result = validate_reading(block, cache[block.id], image['sha256'])
                except (ValueError, KeyError, TypeError):
                    reused = False
                    result = await service.read_page(block, {'image_path': str(location), 'image_hash': image['sha256']})
                await asyncio.sleep(0)
                self.authorize('extract', course_id, route=route)
                self.sync_materials(checks)
                if self.material_error or self.course_version(route) != version:
                    raise ValueError('课程资料已变化，旧阅读结果未保存。')
                checks.get(location, image['sha256'], lambda entry: len(image_bytes(entry, image['sha256'])))
                if not reused:
                    save_reading(self.library, self.course_path, block, image['sha256'], result, route)
                old = {row['canonical'].casefold() for row in self.course['terms']}
                changed_terms = False
                for term in result['terms']:
                    if term['canonical'].casefold() in old:
                        continue
                    if len(self.course['terms']) >= 200:
                        omitted += 1  # Candidate limits must not skip the rest of the courseware.
                        continue
                    self.course['terms'].append(asdict(Term(term_text(term['canonical']),
                        tuple(term_text(alias) for alias in term['aliases']), tuple(ref['id'] for ref in term['refs']), False)))
                    old.add(term['canonical'].casefold())
                    changed_terms = True
                if changed_terms:
                    write_json(self.library.root, self.course_path, self.course)
                self.sync_materials(checks)
                version = self.course_version(route)
                completed += 1
                if not reused:
                    self.view()
                self.notify({'type': 'status', 'message': f'课件已读取 {completed}/{len(native)} 页，结果已保存，可取消。', 'busy': True})
        uncertain = sum(row['uncertain'] for row in self.coverage.values())
        if not all(row['complete'] for row in self.coverage.values()):
            raise ValueError('仍有页面未通过阅读校验，没有标记整份课件完成；请继续阅读。')
        self.notify({'type': 'status', 'message': f'全部 {completed} 页已完成视觉读取，{uncertain} 页有待核对内容。'
            + (f'术语候选已达上限，另有 {omitted} 条未加入；页面阅读保留。' if omitted else ''), 'busy': False})

    def error(self, exc):
        sdk = sys.modules.get('openai')
        response_error = getattr(sys.modules.get('openai.types.responses.response_error'), 'ResponseError', ())
        provider_error = None
        cause = exc
        seen = set()
        while cause is not None and id(cause) not in seen:
            seen.add(id(cause))
            if isinstance(cause, getattr(sdk, 'APIError', ())):
                provider_error = cause
            elif isinstance(cause, ValueError) and cause.args and isinstance(cause.args[0], response_error):
                # A failed Responses object can arrive inside a successful HTTP envelope.
                provider_error = cause.args[0]
                break
            cause = cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
        status = getattr(provider_error, 'status_code', None)
        code = getattr(provider_error, 'code', None)
        message = '课程任务未完成。请从主窗口的“更多操作”打开诊断日志文件夹，查看本次课程错误。'
        if isinstance(provider_error, getattr(sdk, 'APITimeoutError', ())) or status in (408, 504):
            message = '模型服务响应超时，请检查网络后重新发送。'
        elif isinstance(provider_error, getattr(sdk, 'APIConnectionError', ())):
            message = '无法连接模型服务，请检查所选 API 的地址、网络和代理设置。'
        elif status == 401:
            message = 'API 身份验证失败，请在连接设置中核对所选连接的地址和密钥。'
        elif status == 403:
            message = '模型服务拒绝访问，请检查当前账号和密钥的模型使用权限。'
        elif status == 404 or code == 'model_not_found':
            message = '找不到所选模型或接口。请核对连接地址，在连接设置中刷新模型列表。'
        elif code == 'insufficient_quota':
            message = '当前 API 账户的额度不足，请检查服务商的余额和用量上限。'
        elif status == 429 or code == 'rate_limit_exceeded':
            message = '模型服务已限流，请稍后重新发送。'
        elif code == 'server_error' or (isinstance(status, int) and status >= 500):
            message = '模型服务暂时无法处理请求，请稍后重新发送。'
        elif status == 400 and getattr(provider_error, 'param', None) == 'reasoning_effort':
            message = '所选模型拒绝了推理强度参数 reasoning_effort，请在连接设置中重新选择课程模型。'
        elif provider_error is not None:
            message = '模型服务拒绝了本次请求，请核对接口及所选模型是否支持课程工具调用和 JSON 输出。'
        elif isinstance(exc, ImportError):
            message = '课程组件或其依赖未能加载，请在设置中检查课程助手的安装状态。'
        elif type(exc).__module__ == 'builtins' and len(exc.args) == 1 and isinstance(exc.args[0], str):
            # Compatible servers may also return HTTP 200 with an arbitrary error string,
            # which the SDK raises as a plain ValueError. Only display our own local messages.
            origin = exc.__traceback__
            while origin and origin.tb_next:
                origin = origin.tb_next
            detail = exc.args[0]
            if (origin and (origin.tb_frame.f_globals.get('__package__') or '').split('.')[0] == 'linguaflow'
                    and len(detail) <= 250 and any('\u3400' <= char <= '\u9fff' for char in detail)):
                message = detail
        if isinstance(status, int):
            message = f'HTTP {status} · {message}'
        # Only known codes are safe. Some compatible endpoints echo request content in arbitrary fields.
        diagnostic_log.exception('course_error', exc, http_status=status,
            provider_code=code if code in ('model_not_found', 'insufficient_quota', 'rate_limit_exceeded', 'server_error') else None)
        self.notify({'type': 'error', 'message': message, 'busy': False})

    def tick(self):
        now = asyncio.get_running_loop().time()
        if now - self.last_checked < 1:
            return
        self.last_checked = now
        if (self.store and self.automatic and not self.last_error and (self.task is None or self.task.done())
                and now - self.last_started >= 30):
            try:
                if self.notes_allowed(recipient(self.connections.current())) and self.store.make_job() is not None:
                    self.start_task('notes')
            except Exception as exc:
                self.last_error = True
                self.error(exc)


async def serve():
    # Both desktop pipes use UTF-8; Windows runner/desktop locales can default to cp1252.
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    loop, queue = asyncio.get_running_loop(), asyncio.Queue()
    def read():
        for line in sys.stdin:
            try:
                value = json.loads(line)
                loop.call_soon_threadsafe(queue.put_nowait, value)
            except (ValueError, RuntimeError):
                pass
        # EOF also terminates a parser blocked in native code; only this child is owned.
        os._exit(0)
    Thread(target=read, daemon=True).start()
    worker = KnowledgeWorker()
    while True:
        try:
            value = await asyncio.wait_for(queue.get(), 1)
            await worker.command(value)
        except asyncio.TimeoutError:
            pass
        except Exception as exc:
            worker.error(exc)
        worker.tick()
        # Queue.get() can complete synchronously for an existing backlog, as
        # can local caption persistence. Let the owned notes task run between
        # commands instead of waiting for the input queue to become empty.
        await asyncio.sleep(0)


if __name__ == '__main__':
    diagnostic_log.start_logging('knowledge')
    asyncio.run(serve())
