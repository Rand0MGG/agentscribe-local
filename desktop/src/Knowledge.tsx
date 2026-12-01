import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { Button, Choice, EditDialog, Icon, Modal } from './components';
import { CourseNavigation } from './CourseNavigation';
import { CourseChat, chatActions, type ChatAttempt } from './CourseChat';
import type { ReceiptSource } from './CourseTrajectoryView';
import { APIConnectionsManager, APIModelPicker, useAPIConnections } from './APIConnections';
import { bridge, clock, request, type Bootstrap, type ConversationTurn, type RequestArgs } from './types';

type Term = { canonical: string; aliases: string[]; aliasesText?: string; evidence_ids: string[]; approved: boolean; origin: string };
const courseDrafts = new Map<string, Term[]>();
export type CaptionSource = Omit<RequestArgs<'knowledge.locate'>[0], 'generation'>;
export function Knowledge({ onClose, active, recordingName, onSeek }: { onClose?: () => void; active: boolean; recordingName: string; onSeek: (source: CaptionSource) => void }) {
  const detached = !!onClose;
  const [view, setView] = useState<any>({}), [message, setMessage] = useState('正在打开课程…'), [taskBusy, setBusy] = useState(false), [connected, setConnected] = useState(false);
  const busy = taskBusy || !connected;
  const [jump, setJump] = useState<{ id: string } | null>(null);
  const [tab, setTab] = useState('对话'), [page, setPage] = useState(''), [question, setQuestion] = useState('');
  const [terms, setTerms] = useState<Term[]>([]), [dirty, setDirty] = useState(false);
  const [manageConnections, setManageConnections] = useState(false), api = useAPIConnections();
  const recipientLabel = useId(), textPermissionHelp = useId();
  const [editing, setEditing] = useState<any>(null), [text, setText] = useState('');
  const [selectedNote, setSelectedNote] = useState(''), [savingNote, setSavingNote] = useState(false);
  const submittedNote = useRef<string | null>(null);
  const [answer, setAnswer] = useState<any>(null), [usage, setUsage] = useState('');
  const submittedTerms = useRef<{ course: string; rows: Term[] } | null>(null);
  const reading = useRef<HTMLDivElement>(null), closeAction = useRef<() => void>(() => {});
  const [association, setAssociation] = useState(''), [section, setSection] = useState('');
  const [image, setImage] = useState<string | null>(null);
  const [savingTerms, setSavingTerms] = useState(false), [selectedTerms, setSelectedTerms] = useState<number[]>([]), [addingTerm, setAddingTerm] = useState(false);
  const selectionAnchor = useRef(0);
  const recording = useRef<string | null>(null);
  const identity = useRef('');
  const [chatDraft, setChatDraft] = useState('');
  const submittedChat = useRef<{ owner: string; request: string; text: string; lastTurn?: string } | null>(null);
  const [attempt, setAttempt] = useState<ChatAttempt | null>(null);
  const [chatSettings, setChatSettings] = useState(false);
  const [chatNotice, setChatNotice] = useState('');
  function resetChat() {
    submittedChat.current = null; setAttempt(null); setChatDraft(''); setChatNotice(''); setChatSettings(false); setJump(null);
  }
  function finishIncomplete(detail: string, stopped = false) {
    const submission = submittedChat.current;
    if (!submission) return;
    submittedChat.current = null;
    setAttempt(old => old && { ...old, phase: stopped ? 'stopped' : 'failed', detail });
    setChatDraft(old => old || submission.text);
  }
  const drafts = useRef(courseDrafts), course = useRef(''), dirtyRef = useRef(false), termsRef = useRef<Term[]>([]);
  dirtyRef.current = dirty; termsRef.current = terms;
  useEffect(() => {
    if (!detached) return; // The standalone course editor owns unsaved notes and terms.
    request('window.edited', { owner: 'knowledge', dirty: addingTerm || dirty || drafts.current.size > 0 || !!editing && text !== editing.text }).catch(() => {});
    return () => { request('window.edited', { owner: 'knowledge', dirty: drafts.current.size > 0 }).catch(() => {}); };
  }, [detached, dirty, editing, text, addingTerm]);
  useEffect(() => {
    const unsubscribe = bridge?.subscribe(({ event, data }) => {
      if (event === 'knowledge-close' && detached) { closeAction.current(); return; }
      if (event === 'state' && recording.current !== (data.item?.id ?? null)) {
        recording.current = data.item?.id ?? null;
        identity.current = ''; resetChat();
        setAnswer(null); setPage(''); setSelectedNote(''); setSection(''); setQuestion(''); setUsage(''); setConnected(false); setView({});
        if (!data.item) setMessage('请先新建或打开录音。');
      }
      if (event !== 'knowledge') return;
      // Each open inspector consumes only the page bearing its own request ID.
      if (data.type === 'trajectory_page') return;
      if (data.type === 'chat_trajectory') {
        if (submittedChat.current && data.request === submittedChat.current.request &&
            data.session_id === recording.current && data.course_id === course.current &&
            typeof data.session_id === 'string' && typeof data.turn_id === 'string' && typeof data.count === 'number') {
          const trajectory = { session_id: data.session_id, course_id: data.course_id, turn_id: data.turn_id, count: data.count };
          setAttempt(old => old ? { ...old, trajectory } : old);
        }
        return;
      }
      if (data.type === 'status' && data.operation === 'chat' && data.busy && !submittedChat.current) {
        // A chat started by the other window replaces the worker's last incomplete trace.
        setAttempt(old => old?.trajectory ? { ...old, trajectory: undefined } : old);
      }
      const chatMessage = !!submittedChat.current && (data.type === 'error' || data.type === 'status');
      if (data.type === 'view') {
        setConnected(true);
        setView((old: any) => ({ ...old, ...data, conversation: data.conversation }));
        if (!Array.isArray(data.conversation)) setTab(previous => previous === '对话' ? '课件' : previous);
        setAssociation(data.course_folder_id || '');
        const identifier = data.course?.id || '';
        recording.current = data.manifest?.session_id ?? recording.current;
        const nextIdentity = `${identifier}:${data.manifest?.session_id || ''}`;
        if (identity.current !== nextIdentity) {
          identity.current = nextIdentity;
          resetChat();
          setAnswer(null); setPage(''); setSelectedNote(''); setSection(''); setQuestion(''); setUsage(''); setSelectedTerms([]);
        }
        const submitted = submittedChat.current, latest = data.conversation?.at(-1);
        const marker = data.active_trajectory;
        if (submitted && marker?.request === submitted.request && marker.session_id === recording.current && marker.course_id === identifier) {
          setAttempt(old => old && (!old.trajectory || marker.count > old.trajectory.count) ? { ...old, trajectory: marker } : old);
        }
        if (submitted?.owner === nextIdentity && latest && latest.id !== submitted.lastTurn && latest.question === submitted.text.trim()) {
          submittedChat.current = null; setAttempt(null);
        }
        if (identifier !== course.current) {
          if (course.current && dirtyRef.current) drafts.current.set(course.current, termsRef.current);
          course.current = identifier;
          const draft = drafts.current.get(identifier);
          setTerms(draft || data.course?.terms || []); setDirty(!!draft);
        } else if (!dirtyRef.current) setTerms(data.course?.terms || []);
        const coverage = Object.values(data.reading_coverage || {}) as { read: number; total: number }[];
        setMessage(data.material_error || `本机已保存 ${data.course?.documents?.length ?? 0} 份课件 · 视觉读取 ${coverage.reduce((n, row) => n + row.read, 0)}/${coverage.reduce((n, row) => n + row.total, 0)} 页 · ${data.pending?.length ?? 0} 条原文待处理${data.busy ? ' · 正在处理…' : ''}`);
        setAnswer((previous: any) => previous && (data.event_seq !== undefined && previous.event_seq !== data.event_seq || data.notes_version !== undefined && previous.notes_version !== data.notes_version) ? { answer: '回答所依据的原文或笔记已更新，请重新提问。', refs: [] } : previous);
      }
      const submitted = submittedTerms.current;
      if (data.type === 'terms_saved' && submitted && submitted.course === data.course_id) {
        if (JSON.stringify(termsRef.current) === JSON.stringify(submitted.rows)) {
          setDirty(false); drafts.current.delete(data.course_id);
        }
        submittedTerms.current = null;
        setSavingTerms(false);
      }
      if (data.type === 'note_saved' && data.request === submittedNote.current && submittedNote.current) {
        submittedNote.current = null; setSavingNote(false); setEditing(null);
      }
      if (data.type === 'error' || data.type === 'disconnected') { submittedTerms.current = null; setSavingTerms(false); submittedNote.current = null; setSavingNote(false); }
      if (data.type === 'disconnected') setConnected(false);
      if (data.type === 'answer' && detached) { setAnswer(data); setTab('课堂笔记'); }
      if (data.type === 'chat_activity' && submittedChat.current?.owner === identity.current &&
          data.session_id === recording.current && data.course_id === course.current && typeof data.action === 'string') {
        const detail = chatActions[data.action];
        if (detail) setAttempt(old => old?.phase === 'waiting' ? { ...old, detail: `正在${detail}`, steps: [...old.steps, detail] } : old);
      }
      if (data.type === 'error' || data.type === 'disconnected') {
        const info = data.message || '课程后台已断开。';
        if (submittedChat.current) finishIncomplete(info);
        else setChatNotice(info);
      }
      if (data.type === 'status' && data.busy === false && data.message && submittedChat.current)
        finishIncomplete(data.message, data.message.includes('取消'));
      if (data.type === 'idle' && submittedChat.current) finishIncomplete('本轮已结束，没有收到可保存的回答。');
      if (data.type === 'usage') setUsage(`本次任务 ${data.requests} 次请求 · ${data.uncertain ? '保守预留' : '已返回用量'} ${data.tokens_or_reserved} tokens`);
      if (data.message && !chatMessage) setMessage(data.message);
      if (typeof data.busy === 'boolean') setBusy(data.busy);
    });
    request('knowledge.open').catch(error => setMessage(error.message));
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape' && !event.isComposing && !event.defaultPrevented && !document.querySelector('[role="dialog"],.popup')) closeAction.current(); };
    if (detached) document.addEventListener('keydown', escape);
    return () => { unsubscribe?.(); document.removeEventListener('keydown', escape); };
  }, [detached]);
  async function command(operation: string, values: Record<string, unknown> = {}) {
    try { await request('knowledge.command', { operation, values }); return true; }
    catch (error) { const info = (error as Error).message; setMessage(info); setChatNotice(info); return false; }
  }
  function close() {
    if (addingTerm) { setMessage('请先添加或取消当前术语。'); return; }
    if (editing && text !== editing.text) { setMessage('笔记有未保存修改，请先保存或取消编辑。'); return; }
    if (dirty || drafts.current.size) { setTab('识别术语'); setMessage('术语有未保存修改，请先保存，或明确放弃修改后关闭。'); return; }
    request('window.edited', { owner: 'knowledge', dirty: false }).then(onClose).catch(error => setMessage(error.message));
  }
  closeAction.current = close;
  const blocks = (view.blocks || []).filter((row: any) => row.evidence_type !== 'visual');
  const block = blocks.find((row: any) => row.id === page) || blocks[0];
  const note = (view.notes || []).find((row: any) => row.id === selectedNote) || view.notes?.[0];
  const visual = (view.blocks || []).find((row: any) => row.id === `${block?.id}:visual`);
  const conversation: ConversationTurn[] | undefined = Array.isArray(view.conversation)
    ? view.conversation.filter((turn: ConversationTurn) => turn.session_id === view.manifest?.session_id && turn.course_id === (view.course?.id || ''))
    : undefined;
  const tabs = conversation || !connected ? ['对话', '课件', '课堂笔记', '识别术语'] : ['课件', '课堂笔记', '识别术语'];
  const isChat = tab === '对话' && !!conversation;
  useEffect(() => {
    let current = true;
    setImage(null);
    if (block?.preview_image_path || visual?.image_path) request('knowledge.image', { identifier: visual?.image_path ? visual.id : block.id }).then(value => {
      if (current) setImage(value);
    }).catch(error => { if (current) setMessage(error.message); });
    return () => { current = false; };
  }, [block?.id, block?.preview_image_path, visual?.image_path]);
  useLayoutEffect(() => { if (reading.current) reading.current.scrollTop = 0; }, [block?.id, block?.version, visual?.version]);
  function locateSource(id: string, source: any) {
    if (source.kind === 'caption') {
      const match = /^caption:(\d+)$/.exec(id);
      onSeek({ seconds: source.start || 0, identifier: view.manifest?.session_id, caption_id: match ? Number(match[1]) : null });
    } else {
      setPage(id.replace(/^block:/, '').replace(/:visual$/, ''));
      setTab('课件');
    }
  }
  function refs(rows: any[], sources: any, withQuotes = false) {
    return <div className="reference-list">{rows.map((ref: any, index: number) => {
      const source = sources?.[ref.id];
      const link = <Button key={`${ref.id}-${index}`} variant="quiet" disabled={!source || active && source.kind === 'caption'}
        onClick={() => locateSource(ref.id, source)} title={ref.quote}>{source?.kind === 'caption' ? `课堂原文 · ${clock(source.start || 0)}` : source?.title || ref.id}{source?.page ? ` · 第 ${source.page} 页` : ''}</Button>;
      return withQuotes ? <div className="chat-source" key={`${ref.id}-${index}`}>{link}{ref.quote && <blockquote>{ref.quote}</blockquote>}</div> : link;
    })}</div>;
  }
  function receiptSources(sources: readonly ReceiptSource[], turn: ConversationTurn, closeTrace: () => void) {
    if (!connected || turn.session_id !== view.manifest?.session_id || turn.course_id !== (view.course?.id || '')) return null;
    const links = sources.map(({ id, start }) => {
      const caption = /^caption:(\d+)$/.exec(id);
      if (caption && Number.isSafeInteger(Number(caption[1]))) {
        const current = view.sources?.[id];
        if (current && (current.deleted || !current.final || !current.saved)) return null;
        const time = current?.start ?? start;
        return <Button key={id} variant="quiet" disabled={active} title={id} onClick={() => {
          closeTrace(); locateSource(id, { kind: 'caption', start: time });
        }}>字幕 #{caption[1]}{typeof time === 'number' ? ` · ${clock(time)}` : ''}</Button>;
      }
      if (!id.startsWith('block:')) return null;
      const blockId = id.slice('block:'.length);
      const material = view.blocks?.find((row: any) => row.id === blockId);
      if (!material || !blocks.some((row: any) => row.id === blockId.replace(/:visual$/, ''))) return null;
      return <Button key={id} variant="quiet" title={id} onClick={() => {
        closeTrace(); locateSource(id, { kind: 'block' });
      }}>{material.title} · 第 {material.page} 页</Button>;
    }).filter(Boolean);
    return links.length ? <nav aria-label="本次调用的来源" className="course-receipt-sources">
      <span>定位来源</span>{links}
    </nav> : null;
  }
  const selected = api.view?.selected;
  const connection = api.view?.connections.find(row => row.id === selected?.connection_id);
  const targetReady = connected && !!view.model_target && !!connection && connection.id === view.model_connection_id
    && connection.base_url === view.model_base_url && selected?.model === view.model_id;
  const notesAllowed = targetReady && !!view.manifest?.notes_cloud;
  const destination = targetReady ? `${view.model_name} · ${view.model_id}（${view.model_base_url}）` : '当前模型';
  const cloudPermission = <>
    <label className="knowledge-permission"><input type="checkbox" aria-label="允许云端处理已保存文字" aria-describedby={`${recipientLabel} ${textPermissionHelp}`} disabled={!targetReady} checked={notesAllowed} onChange={event => command('permission', { model_target: view.model_target, materials: !!view.course?.material_images_cloud, notes: event.target.checked })} /><span id={recipientLabel}>允许将本段定稿、相关课件和笔记文字发送给{destination}，生成笔记与回答</span></label>
    <p id={textPermissionHelp}>提问时，助手可按需查阅已有文字。{conversation && '追问时也会发送本段录音中来源仍有效的近期对话。'}查看课件原图需在“课件”中另行授权。录音保存在本机。关闭许可后停止后续请求，已发送内容无法撤回。</p>
  </>;
  async function submitChat(text: string) {
    if (active || busy || !notesAllowed || !text.trim() || submittedChat.current) return;
    const submission = { owner: identity.current, request: crypto.randomUUID(), text, lastTurn: conversation?.at(-1)?.id };
    submittedChat.current = submission;
    setAttempt({ text, phase: 'waiting', detail: '正在发送问题', steps: [] });
    setChatDraft(old => old === text ? '' : old); setChatNotice('');
    try { await request('knowledge.command', { operation: 'chat', values: { question: text.trim(), request: submission.request } }); }
    catch (error) { if (submittedChat.current === submission) finishIncomplete((error as Error).message); }
  }
  async function stopChat() {
    const submission = submittedChat.current;
    if (!submission) return;
    setAttempt(old => old && { ...old, phase: 'stopping', detail: '正在停止回答' });
    try { await request('knowledge.command', { operation: 'cancel', values: {} }); }
    catch (error) {
      if (submittedChat.current === submission) setAttempt(old => old && { ...old, phase: 'waiting', detail: (error as Error).message });
    }
  }
  const blockedReason = !connected ? '课程后台未连接。' : active ? '录音结束并保存后可以提问。'
    : !targetReady ? '请先在下方选择课程助手模型。' : !notesAllowed ? '首次发送前，请在下方确认模型和发送权限。'
    : taskBusy && !submittedChat.current ? '其他课程任务正在进行。' : '';
  return <section className={detached ? 'knowledge-window course-shell' : 'inline-course'}>
    {detached && <CourseNavigation tabs={tabs} selected={tab} turns={conversation} select={name => { setJump(null); setTab(name); }}
      locate={id => { setTab('对话'); setJump({ id }); }} manage={() => setManageConnections(true)} />}
    <main className={`workspace course-main ${isChat ? 'is-chat' : 'is-resource'}`}>
      <header className="workspace-header course-topbar"><div className="course-context"><Icon name="wave" /><span>{recordingName || '课程助手'}</span></div>
        {!detached && !isChat && conversation && <Button variant="quiet" onClick={() => setTab('对话')}>返回对话</Button>}
        {!isChat && <Button variant="quiet" className="course-model-control" onClick={() => setChatSettings(true)}><Icon name="settings" />模型与发送权限</Button>}
      </header>
      {view.model_error && <p role="alert" className="error">{view.model_error}</p>}
      {!isChat && <div className="course-page-heading"><h2>{tab === '对话' ? '课程对话' : tab}</h2><p role="status" className="knowledge-status">{message}</p></div>}
      {!chatSettings && isChat && chatNotice && <p className="error" role="alert">{chatNotice}</p>}
    <div className="knowledge-body" role={detached ? 'tabpanel' : 'region'} id="knowledge-content"
      aria-label={detached ? undefined : tab} aria-labelledby={detached ? `knowledge-tab-${tab}` : undefined}>{tab === '课件' && <>
      <div className="knowledge-row"><span>关联课程</span><Choice label="关联课程" value={association || '__none'} options={view.course_options?.length ? view.course_options.map((row: any) => ({ value: row.id, label: row.name })) : [{value:'__none',label:'尚未关联课程'}]} disabled={active || busy} onChange={setAssociation} /><Button disabled={active || busy || !association} onClick={() => command('associate', { folder_id: association })}>使用此课程</Button></div>
      <div className="knowledge-row"><Button disabled={active || busy} onClick={() => command('import')}>导入课件</Button><Button disabled={active || busy || !blocks.length} onClick={() => command('preview')}>准备本地原页</Button><Choice label="课件页" disabled={!blocks.length} value={block?.id || '__none'} options={blocks.length ? blocks.map((row: any) => ({ value: row.id, label: `${row.title} · 第 ${row.page} 页` })) : [{value:'__none',label:' '}]} onChange={setPage} /></div>
      <div className="material-reading" ref={reading}>{image && <img className="material-image" src={image} alt={`课件原页 ${block?.page || ''}`} />}
      {visual && <><h3>页面视觉解读（模型生成，需核对）</h3><div className="document-text">{visual.text}</div>{visual.preview_truncated && <p className="muted">文字预览；完整解读用于检索和笔记。</p>}</>}
      {block && <h3>原生文字</h3>}<div className="document-text">{block?.text || '先导入本课程课件。'}</div></div>
      <label className="knowledge-permission"><input type="checkbox" aria-label="允许云端读取课件图像" aria-describedby={recipientLabel} disabled={!targetReady || !view.course} checked={targetReady && !!view.course?.material_images_cloud} onChange={event => command('permission', { model_target: view.model_target, materials: event.target.checked, notes: !!view.manifest?.notes_cloud })} /><span id={recipientLabel}>允许将本课程的页面图像和文字发送给{destination}，完整阅读课件</span></label>
      <Button disabled={active || busy || !targetReady || !view.course?.material_images_cloud} onClick={() => command('extract')}>完整阅读并提取术语</Button>
    </>}
    {tab === '识别术语' && <><p>完整阅读会逐页查看课件，包括图表、公式和无文字页。模型解读仍需核对；候选术语勾选并保存后才用于 Qwen。</p>
      <div className="term-table"><table><thead><tr><th>使用</th><th>术语</th><th>别名（以 ; 分隔）</th></tr></thead><tbody>{terms.map((term, index) => <tr key={index} className={selectedTerms.includes(index) ? 'selected' : ''} onClick={event => {
          if (event.shiftKey) setSelectedTerms(terms.map((_, i) => i).filter(i => i >= Math.min(index, selectionAnchor.current) && i <= Math.max(index, selectionAnchor.current)));
          else if (event.metaKey || event.ctrlKey) { setSelectedTerms(old => old.includes(index) ? old.filter(i => i !== index) : [...old, index]); selectionAnchor.current = index; }
          else { setSelectedTerms([index]); selectionAnchor.current = index; }
        }}>
        <td title={term.origin === 'manual' ? '手动添加' : `课件来源：${term.evidence_ids.join('、')}`}><input type="checkbox" aria-label={`已审核 ${term.canonical}`} disabled={active || busy} checked={term.approved} onChange={event => { setTerms(terms.map((row,i) => i === index ? {...row,approved:event.target.checked} : row)); setDirty(true); }} /></td>
        <td><input aria-label={`术语 ${index + 1}`} disabled={active || busy} value={term.canonical} onChange={event => { setTerms(terms.map((row, i) => i === index ? { ...row, canonical: event.target.value } : row)); setDirty(true); }} /></td>
        <td><input aria-label={`别名 ${index + 1}`} disabled={active || busy} value={term.aliasesText ?? term.aliases.join('; ')} onChange={event => { setTerms(terms.map((row, i) => i === index ? { ...row, aliasesText: event.target.value } : row)); setDirty(true); }} /></td>
      </tr>)}</tbody></table></div>
      <div className="knowledge-row equal"><Button disabled={active || busy} onClick={() => setAddingTerm(true)}>添加术语</Button>
        <Button disabled={active || busy || !selectedTerms.length} onClick={() => { setTerms(terms.filter((_,i) => !selectedTerms.includes(i))); setSelectedTerms([]); setDirty(true); }}>移除选中</Button>
        <Button disabled={active || busy || savingTerms || !dirty} onClick={async () => {
          // A sent command is not a save receipt. Retain edits until matching confirmation.
          if (submittedTerms.current) return;
          submittedTerms.current = { course: course.current, rows: structuredClone(terms) }; setSavingTerms(true);
          if (!await command('terms', { terms: terms.map(({ aliasesText, ...term }) => ({ ...term, aliases: aliasesText === undefined ? term.aliases : aliasesText.split(';').map(value => value.trim()).filter(Boolean) })), course_id: course.current })) { submittedTerms.current = null; setSavingTerms(false); }
        }}>{savingTerms ? '正在保存…' : '保存审核结果'}</Button></div>
      <p>已审核 {view.manifest?.asr_context?.terms?.length || 0} 个术语/别名，用于下一次 Qwen 录音。录音开始后固定，不保证识别准确率提升。</p>
    </>}
    {tab === '课堂笔记' && <>{view.automatic_paused && <p className="error">自动笔记已暂停，请检查上方提示，处理后点击更新笔记重试。</p>}
      {!chatSettings && cloudPermission}
      <div className="knowledge-row"><span>课后整理范围</span><Choice label="课后整理范围" value={section || '__all'} options={[{ value: '__all', label: '全课（过长时请选章节）' }, ...[...new Set<string>((view.notes || []).map((note: any) => note.section).filter(Boolean))].map(value => ({ value, label: value }))]} onChange={value => setSection(value === '__all' ? '' : value)} /></div>
      {!!view.notes?.length && <div className="note-list" role="listbox" aria-label="课堂笔记列表">{view.notes.map((row: any) => <button key={row.id} role="option" aria-selected={row.id === note?.id} className={row.id === note?.id ? 'selected' : ''} onClick={() => { setSelectedNote(row.id); setAnswer(null); }}>{row.section} · {{valid:'已核对',pending:'待核对新讲述',stale:'来源已变化'}[row.status as string]}{row.user_locked ? ' · 个人编辑' : ''}<br />{row.text.slice(0,75)}</button>)}</div>}
      <article className="note">{answer ? <><h3>模型回答（请结合引用核对）</h3><div className="document-text">{answer.answer}</div>{refs(answer.refs || [], answer.sources || view.sources)}</> : note ? <><h3>{note.section}</h3><p>{note.user_locked ? '个人编辑' : note.origin === 'material' ? '课件内容' : '课堂讲述'}</p>{note.status !== 'valid' && <p className="error">来源或后续讲述已变化，请重新核对。</p>}<div className="document-text">{note.text}</div>{refs(note.refs || [], view.sources)}</> : '暂无笔记。允许云端处理后，已保存的定稿原文会分批生成带引用笔记。'}</article>
      <div className="knowledge-row equal"><Button disabled={busy || !notesAllowed} onClick={() => command('notes')}>更新笔记</Button><Button disabled={active || busy || !notesAllowed} onClick={() => command('organize', { section })}>课后整理</Button><Button disabled={busy || !note || !!answer} onClick={() => { setEditing({ ...note, recording: view.manifest?.session_id }); setText(note.text); }}>个人编辑</Button><Button disabled={busy} onClick={() => command('export')}>保存笔记文件</Button></div>
      <div className="question"><input maxLength={800} aria-label="课程问题" value={question} onChange={event => setQuestion(event.target.value)} placeholder="针对本次课程提问…" /><Button disabled={active || busy || !notesAllowed || !question.trim()} onClick={() => command('question', { question })}>提问</Button></div>
    </>}
    {isChat && conversation && <CourseChat key={identity.current} jump={jump} turns={conversation} eventSeq={view.event_seq} notesVersion={view.notes_version}
      attempt={attempt} draft={chatDraft} setDraft={setChatDraft} submit={submitChat} stop={stopChat}
      enabled={!busy && !active && notesAllowed} blockedReason={blockedReason} model={view.model_id || selected?.model || ''} allowed={notesAllowed}
      settings={() => setChatSettings(true)} references={turn => refs(turn.refs, turn.sources, true)} receiptSources={receiptSources} />}
    </div>{(!isChat || !connected || taskBusy && !submittedChat.current) && <footer className="knowledge-footer">{!connected && <Button onClick={() => request('knowledge.open').catch(error => setMessage(error.message))}>重新连接</Button>}<span>{!isChat && (usage || '云端任务按输入与调用次数限额；不会上传录音。')}</span><Button disabled={!taskBusy} onClick={() => command('cancel')}>取消任务</Button></footer>}
    {chatSettings && <Modal title="模型与发送权限" open width={500} onClose={() => setChatSettings(false)}>
      <div className="chat-preferences"><APIModelPicker state={api} disabled={taskBusy} />{cloudPermission}
        {chatNotice && <p role="alert" className="error">{chatNotice}</p>}
        <Button variant="quiet" onClick={() => { setChatSettings(false); setManageConnections(true); }}>管理 API 连接</Button>
        {usage && <small>{usage}</small>}
      </div>
    </Modal>}
    {onClose && (dirty || drafts.current.size > 0) && <div className="knowledge-close"><Button onClick={async () => { drafts.current.clear(); setTerms(view.course?.terms || []); setDirty(false); await request('window.edited', { owner: 'knowledge', dirty: false }); onClose(); }}>放弃未保存的术语并关闭</Button></div>}
    {addingTerm && <EditDialog trackEdit={false} title="添加术语" onClose={() => setAddingTerm(false)} onSave={async canonical => {
      if (!canonical.trim()) throw new Error('请输入术语。');
      setTerms(old => [...old, { canonical: canonical.trim(), aliases: [], evidence_ids: [], approved: true, origin: 'manual' }]);
      setSelectedTerms([terms.length]); setDirty(true);
    }} />}
    {manageConnections && <Modal width={640} title="管理 API 连接" open onClose={() => setManageConnections(false)}><APIConnectionsManager state={api} /></Modal>}
    {editing && <Modal title="个人编辑" description="保存后，自动整理会保留你的内容。" open onClose={() => { if (!savingNote) setEditing(null); }} actions={<><Button disabled={savingNote} onClick={() => setEditing(null)}>取消</Button><Button disabled={savingNote || busy || editing.recording !== view.manifest?.session_id} onClick={async () => {
      const receipt = crypto.randomUUID(); submittedNote.current = receipt; setSavingNote(true);
      if (!await command('edit', { id: editing.id, text, request: receipt })) { submittedNote.current = null; setSavingNote(false); }
    }}>{savingNote ? '正在保存…' : '保存'}</Button></>}>{editing.recording !== view.manifest?.session_id && <p className="error">当前录音已变化。编辑内容仍保留，请返回原录音后保存，或取消编辑。</p>}<textarea aria-label="笔记内容" disabled={savingNote} value={text} onChange={event => setText(event.target.value)} rows={12} /></Modal>}
    </main>
  </section>;
}


export function KnowledgeWindow() {
  const [active, setActive] = useState(false), [error, setError] = useState('');
  const [recordingName, setRecordingName] = useState('');
  const generation = useRef<number | null>(null);
  useEffect(() => {
    document.title = '课程助手 · Beta';
    function state(value: Bootstrap['state'], reopen: boolean) {
      setActive(value.state !== 'IDLE');
      setRecordingName(value.item?.name || '');
      if (generation.current !== value.generation && reopen && value.item) request('knowledge.open').catch(error => setError(error.message));
      generation.current = value.generation;
    }
    function settings(value: Bootstrap['settings']) {
      document.documentElement.dataset.theme = String(value.appearance);
      document.documentElement.dataset.reducedMotion = String(!!value.reduce_motion);
    }
    request('bootstrap').then(value => { settings(value.settings); state(value.state, false); }).catch(error => setError(error.message));
    return bridge?.subscribe(({ event, data }) => {
      if (event === 'settings') settings(data);
      if (event === 'state') state(data, true);
      if (event === 'knowledge' && data.type === 'view') setError('');
    });
  }, []);
  return <>{error && <p className="error" role="alert">{error}</p>}<Knowledge active={active} recordingName={recordingName} onClose={() => request('knowledge.dismiss').catch(error => setError(error.message))}
    onSeek={source => { if (generation.current !== null) request('knowledge.locate', { ...source, generation: generation.current }).catch(error => setError(error.message)); }} /></>;
}
