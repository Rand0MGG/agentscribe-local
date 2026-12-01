import { memo, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { marked, type Token, type Tokens } from 'marked';
import { Button, Icon } from './components';
import { CourseTrajectoryDialog } from './CourseTrajectoryDialog';
import type { ReceiptSource } from './CourseTrajectoryView';
import type { ConversationTurn, TrajectoryMarker } from './types';

export const chatActions: Record<string, string> = {
  model: '请求模型', search_transcript_spans: '搜索课堂原文', read_transcript_spans: '阅读课堂原文',
  search_course_materials: '搜索课件', read_material_blocks: '阅读课件文字',
  read_material_page: '查看课件原页', read_section_notes: '阅读课堂笔记',
};

export type ChatAttempt = {
  text: string;
  phase: 'waiting' | 'stopping' | 'failed' | 'stopped';
  detail: string;
  steps: string[];
  trajectory?: TrajectoryMarker;
};

function renderTokens(tokens: Token[] = []): ReactNode {
  return tokens.map((token, i) => {
    switch (token.type) {
      case 'space': return null;
      case 'br': return <br key={i} />;
      case 'hr': return <hr key={i} />;
      case 'paragraph': return <p key={i}>{renderTokens(token.tokens)}</p>;
      case 'heading': return <h3 key={i}>{renderTokens(token.tokens)}</h3>;
      case 'blockquote': return <blockquote key={i}>{renderTokens(token.tokens)}</blockquote>;
      case 'code': return <pre key={i}><code>{token.text}</code></pre>;
      case 'codespan': return <code key={i}>{token.text}</code>;
      case 'strong': return <strong key={i}>{renderTokens(token.tokens)}</strong>;
      case 'em': return <em key={i}>{renderTokens(token.tokens)}</em>;
      case 'del': return <del key={i}>{renderTokens(token.tokens)}</del>;
      case 'list': {
        const items = (token as Tokens.List).items.map((item, j) => <li key={j}>{renderTokens(item.tokens)}</li>);
        return token.ordered ? <ol key={i} start={Number(token.start) || 1}>{items}</ol> : <ul key={i}>{items}</ul>;
      }
      case 'table': {
        const table = token as Tokens.Table;
        return <div className="chat-table" key={i}><table><thead><tr>{table.header.map((cell, j) => <th key={j}>{renderTokens(cell.tokens)}</th>)}</tr></thead>
          <tbody>{table.rows.map((row, j) => <tr key={j}>{row.map((cell, k) => <td key={k}>{renderTokens(cell.tokens)}</td>)}</tr>)}</tbody></table></div>;
      }
      case 'link': return <span key={i}>{renderTokens(token.tokens)}</span>;
      case 'image': return token.text;
      case 'text': return token.tokens ? <span key={i}>{renderTokens(token.tokens)}</span> : token.text;
      default: return token.raw;
    }
  });
}

const Answer = memo(function Answer({ text }: { text: string }) {
  return <div className="chat-answer">{renderTokens(marked.lexer(text, { gfm: true, breaks: true }))}</div>;
});

type Props = {
  jump: { id: string } | null;
  turns: ConversationTurn[];
  eventSeq: number;
  notesVersion: number;
  attempt: ChatAttempt | null;
  draft: string;
  setDraft: (text: string) => void;
  submit: (text: string) => void;
  stop: () => void;
  enabled: boolean;
  blockedReason: string;
  model: string;
  allowed: boolean;
  settings: () => void;
  references: (turn: ConversationTurn) => ReactNode;
  receiptSources: (sources: readonly ReceiptSource[], turn: ConversationTurn, close: () => void) => ReactNode;
};

export function CourseChat({ jump, turns, eventSeq, notesVersion, attempt, draft, setDraft, submit, stop, enabled, blockedReason, model, allowed, settings, references, receiptSources }: Props) {
  const log = useRef<HTMLDivElement>(null), input = useRef<HTMLTextAreaElement>(null);
  const follow = useRef(true), composing = useRef(false);
  const pendingQuestion = useRef<string | null>(null);
  const [atEnd, setAtEnd] = useState(true);
  const [selectedTurn, setSelectedTurn] = useState<string | null>(null);
  const saved = selectedTurn ? turns.find(turn => turn.id === selectedTurn) : undefined;
  const live = attempt?.trajectory;
  const trace = saved?.trajectory_count
    ? { session_id: saved.session_id, course_id: saved.course_id, turn_id: saved.id, count: saved.trajectory_count }
    : live?.turn_id === selectedTurn ? live : undefined;
  const waiting = attempt?.phase === 'waiting' || attempt?.phase === 'stopping';
  const latest = turns.at(-1);
  const empty = !turns.length && !attempt;
  useLayoutEffect(() => {
    const node = log.current;
    if (!node || !node.firstElementChild) return;
    const positionLog = () => {
      if (!node.clientHeight) return;
      const answered = !attempt && latest && pendingQuestion.current === latest.question;
      if (answered) pendingQuestion.current = null;
      if (follow.current) {
        const reply = answered && document.getElementById(`course-turn-${latest.id}`)?.querySelector('.chat-reply');
        // If the answer arrived in the background, reveal its beginning on return.
        if (reply) node.scrollTop += reply.getBoundingClientRect().top - node.getBoundingClientRect().top - 16;
        else node.scrollTop = node.scrollHeight;
      }
      follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 16;
      setAtEnd(follow.current);
    };
    positionLog();
    const observer = new ResizeObserver(positionLog);
    observer.observe(node); observer.observe(node.firstElementChild);
    return () => observer.disconnect();
  }, [latest?.id, latest?.question, attempt]);
  useLayoutEffect(() => {
    const node = log.current, target = jump && document.getElementById(`course-turn-${jump.id}`);
    if (!node || !target || !node.contains(target)) return;
    follow.current = false;
    node.scrollTop += target.getBoundingClientRect().top - node.getBoundingClientRect().top - 20;
    target.focus({ preventScroll: true });
  }, [jump]);
  function send(text: string) {
    if (!enabled || waiting || !text.trim()) return;
    follow.current = true;
    pendingQuestion.current = text.trim();
    submit(text);
    input.current?.focus();
  }
  return <div className={`chat-pane${empty ? ' is-empty' : ''}`}>
    <div className="chat-scroll" role="log" aria-label="本次录音的对话" aria-live="polite" tabIndex={0} ref={log}
      onScroll={event => {
        const node = event.currentTarget;
        if (!node.clientHeight) return;
        follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 16;
        setAtEnd(follow.current);
      }}>
      <div className="chat-thread">
        {empty && <div className="chat-empty"><h1>这节课，想问什么？</h1></div>}
        {turns.map(turn => <article className="chat-turn" id={`course-turn-${turn.id}`} tabIndex={-1} key={turn.id}>
          <div className="chat-user" aria-label="你">{turn.question}</div>
          <div className="chat-reply" aria-label="课程助手"><div className="chat-byline"><Icon name="wave" />AgentScribe</div><Answer text={turn.answer} />
            {turn.event_seq !== eventSeq || turn.notes_version !== notesVersion ? <small>这轮回答之后，课程来源或笔记已有更新。</small>
              : turn.refs.length ? <details className="chat-sources"><summary><Icon name="course-files" />{turn.refs.length} 个来源</summary>{references(turn)}</details>
                : <small>此回答未提供可核对的课程引用。</small>}
            {turn.trajectory_count ? <Button variant="quiet" className="chat-trace-button" onClick={() => setSelectedTurn(turn.id)}>查看过程</Button>
              : !!turn.activity?.length && <details className="chat-history"><summary>查看过程</summary><ol>{turn.activity.map((action, i) => <li key={i}>{chatActions[action] || '课程工具'}</li>)}</ol></details>}
          </div>
        </article>)}
        {attempt && <article className="chat-turn">
          <div className="chat-user" aria-label="你">{attempt.text.trim()}</div>
          <div className="chat-reply chat-progress"><div className="chat-byline"><Icon name="wave" />AgentScribe</div>
            <p role={attempt.phase === 'failed' ? 'alert' : 'status'}>{waiting && <span aria-hidden="true" className="chat-pulse" />}{attempt.detail}</p>
            {live ? <Button variant="quiet" className="chat-trace-button" onClick={() => setSelectedTurn(live.turn_id)}>查看过程</Button>
              : !!attempt.steps.length && <details><summary>本轮活动 · {attempt.steps.length}</summary><ol>{attempt.steps.map((step, index) => <li key={index}>{step}</li>)}</ol></details>}
            {!waiting && <Button variant="quiet" disabled={!enabled} onClick={() => send(attempt.text)}>重新发送</Button>}
          </div>
        </article>}
      </div>
    </div>
    {trace && <CourseTrajectoryDialog key={trace.turn_id} trace={trace}
      renderSources={saved && saved.event_seq === eventSeq && saved.notes_version === notesVersion
        ? sources => receiptSources(sources, saved, () => setSelectedTurn(null)) : undefined}
      incomplete={!saved && !waiting} onClose={() => setSelectedTurn(null)} />}
    <div className="chat-compose-area">
      {!atEnd && <Button className="chat-jump" aria-label="回到最新消息" title="回到最新消息" onClick={() => { if (log.current) log.current.scrollTop = log.current.scrollHeight; }}><Icon name="send" /></Button>}
      {blockedReason && !waiting && <div className="chat-blocked" role="status">{blockedReason}</div>}
      <form className="chat-composer" onSubmit={event => { event.preventDefault(); send(draft); }}>
        <textarea ref={input} rows={1} maxLength={800} aria-label="课程问题" placeholder={empty ? "向课程助手提问…" : "继续追问…"}
          value={draft} onChange={event => setDraft(event.target.value)}
          onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }}
          onKeyDown={event => {
            if (event.key !== 'Enter' || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey || composing.current || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
            event.preventDefault(); event.currentTarget.form?.requestSubmit();
          }} />
        <div className="chat-actions">
          <Button variant="quiet" className="chat-model" aria-label="模型与发送权限" onClick={settings} title="模型与发送权限"><span>{model || '选择模型'}{!allowed && model ? ' · 待授权' : ''}</span><Icon name="chevron-down" /></Button>
          {waiting ? <Button variant="primary" className="icon-button" aria-label="停止回答" title="停止回答" disabled={attempt.phase === 'stopping'} onClick={event => { event.preventDefault(); stop(); }}><Icon name="stop" /></Button>
            : <Button type="submit" variant="primary" className="icon-button" aria-label="发送" title="发送（Enter），Shift+Enter 换行" disabled={!enabled || !draft.trim()}><Icon name="send" /></Button>}
        </div>
      </form>
      {empty && <div className={`chat-suggestions${draft ? ' is-hidden' : ''}`} aria-label="建议问题">
        {[
          ['梳理课堂重点', '帮我梳理这节课的重点，并标出对应的课堂原文。'],
          ['出三道自测题', '根据这节课的内容，给我出三道自测题。'],
        ].map(([label, prompt]) => <Button key={label} onClick={() => { setDraft(prompt); input.current?.focus(); }}>
          {label}<Icon name="arrow-diagonal" /></Button>)}
      </div>}
    </div>
  </div>;
}
