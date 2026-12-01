import { useState } from 'react';
import { Button, Icon } from './components';
import type { ConversationTurn } from './types';

const brand = new URL('../../packaging/macos/AgentScribe.svg', import.meta.url).href;
const icons: Record<string, string> = { '对话': 'chat', '课件': 'course-files', '课堂笔记': 'course-note', '识别术语': 'course-terms' };
type Props = {
  tabs: string[]; selected: string; turns?: ConversationTurn[];
  select: (tab: string) => void; locate: (id: string) => void; manage: () => void;
};

export function CourseNavigation({ tabs, selected, turns, select, locate, manage }: Props) {
  const [compact, setCompact] = useState(false);
  return <aside className={'course-nav' + (compact ? ' is-compact' : '')} aria-label="课程导航">
    <div className="brand course-brand"><img src={brand} width="30" height="30" alt="AgentScribe" /><span aria-hidden="true">AgentScribe</span></div>
    <div className="course-links" role="tablist" aria-orientation="vertical" aria-label="课程内容">
      {tabs.map((name, i) => <Button key={name} role="tab" variant="quiet" className={selected === name ? 'sidebar-action selected' : 'sidebar-action'} id={`knowledge-tab-${name}`} aria-label={name} title={name}
        aria-controls="knowledge-content" aria-selected={selected === name} tabIndex={selected === name ? 0 : -1} onClick={() => select(name)}
        onKeyDown={event => {
          const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
            : ['ArrowDown', 'ArrowRight'].includes(event.key) ? (i + 1) % tabs.length
            : ['ArrowUp', 'ArrowLeft'].includes(event.key) ? (i + tabs.length - 1) % tabs.length : -1;
          if (next < 0) return;
          event.preventDefault(); select(tabs[next]); document.getElementById(`knowledge-tab-${tabs[next]}`)?.focus();
        }}><Icon name={icons[name]} /><span>{name === '对话' ? '课程对话' : name}</span></Button>)}
    </div>
    {!!turns?.length && <nav className="course-outline" aria-label="本次提问"><h3>本次提问</h3>
      {turns.map(turn => <button key={turn.id} type="button" title={turn.question} onClick={() => locate(turn.id)}>{turn.question}</button>)}
    </nav>}
    <div className="course-nav-foot">
      <Button variant="quiet" className="sidebar-action" onClick={manage} aria-label="管理 API 连接" title="管理 API 连接"><Icon name="settings" /><span>连接设置</span></Button>
      <Button variant="quiet" className="sidebar-action course-nav-toggle" aria-label={compact ? '展开导航' : '收起导航'} title={compact ? '展开导航' : '收起导航'} onClick={() => setCompact(!compact)}>
        <Icon name={compact ? 'sidebar-expand' : 'sidebar-collapse'} /></Button>
    </div>
  </aside>;
}
