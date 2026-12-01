import { Component, lazy, Suspense, useEffect, useState, type ReactNode } from 'react';
import { Button, Modal } from './components';
import { bridge, request, type TrajectoryMarker } from './types';
import type { RenderReceiptSources } from './CourseTrajectoryView';

const TrajectoryView = lazy(() => import('./CourseTrajectoryView'));

class TrajectoryErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed ? <p role="alert">无法显示这段执行轨迹，请关闭后重试。</p> : this.props.children;
  }
}

export function CourseTrajectoryDialog({ trace, incomplete, onClose, renderSources }: {
  trace: TrajectoryMarker; incomplete: boolean; onClose: () => void; renderSources?: RenderReceiptSources;
}) {
  const { session_id, course_id, turn_id, count } = trace;
  const [page, setPage] = useState({ offset: 0, remainder: '', events: [] as unknown[], more: false });
  const [error, setError] = useState('');
  const needsPage = page.more || page.events.length < count;

  useEffect(() => {
    if (!needsPage || error) return;
    const receipt = crypto.randomUUID();
    let settled = false;
    function fail(message: string) {
      if (!settled) { settled = true; setError(message); }
    }
    const timer = window.setTimeout(() => fail('读取轨迹超时，请重试。'), 15000);
    const unsubscribe = bridge?.subscribe(({ event, data }) => {
      if (event !== 'knowledge' || settled) return;
      if (data.type === 'disconnected') { fail('课程后台已断开，请重试。'); return; }
      if (data.type !== 'trajectory_page' || data.request !== receipt || data.session_id !== session_id ||
          data.course_id !== course_id || data.turn_id !== turn_id) return;
      if (data.message) { fail(data.message); return; }
      if (data.offset !== page.offset || typeof data.end_offset !== 'number' || data.end_offset <= page.offset ||
          typeof data.text !== 'string') { fail('轨迹分页数据不完整，请重试。'); return; }
      const lines = (page.remainder + data.text).split('\n');
      const remainder = lines.pop()!;
      try {
        const events = lines.map(line => JSON.parse(line));
        if (data.next_offset == null && remainder) throw new Error();
        settled = true;
        setPage({ offset: data.end_offset, remainder, events: page.events.concat(events), more: data.next_offset != null });
      } catch { fail('无法读取这段轨迹，请重试。'); }
    });
    request('knowledge.command', { operation: 'trajectory', values: { session_id, course_id, turn_id, offset: page.offset, request: receipt } })
      .catch(reason => fail(reason.message));
    return () => { settled = true; clearTimeout(timer); unsubscribe?.(); };
  }, [session_id, course_id, turn_id, needsPage, page, error]);

  return <Modal title="执行轨迹" description={incomplete ? '本轮已中断，以下是中断前收到的事件。' : undefined}
    open width={1120} height={740} onClose={onClose}>
    <div className="course-trajectory-panel">
      {error && <div role="alert">{error} <Button variant="quiet" onClick={() => setError('')}>重试</Button></div>}
      {page.events.length > 0
        ? <TrajectoryErrorBoundary><Suspense fallback={<p role="status">正在打开轨迹…</p>}>
          <TrajectoryView events={page.events} renderSources={renderSources} />
        </Suspense></TrajectoryErrorBoundary>
        : !error && <p role="status">正在读取轨迹…</p>}
    </div>
  </Modal>;
}
