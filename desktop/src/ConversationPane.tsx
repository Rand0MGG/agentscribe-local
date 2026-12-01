import { useEffect, useState } from 'react';
import { Button } from './components';
import { Knowledge, type CaptionSource } from './Knowledge';
import type { Item } from './types';

export function ConversationPane({ visible, item, enabled, pendingRecording, onSettings, onWorkbench, onSeek }: {
  visible: boolean; item: Item | null; enabled: boolean; pendingRecording: boolean;
  onSettings: () => void; onWorkbench: () => void; onSeek: (source: CaptionSource) => void;
}) {
  // Keep this recording's chat subscribed after its first visit, including while hidden.
  const [visited, setVisited] = useState(false);
  const canOpen = enabled && !!item && visible && !pendingRecording;
  useEffect(() => {
    if (canOpen) setVisited(true);
    else if (!enabled) setVisited(false);
  }, [canOpen, enabled]);

  const showCourse = enabled && item && (visited || canOpen);
  if (!visible && !showCourse) return null;
  return <div className="conversation-pane" hidden={!visible}>
    {showCourse
      ? <Knowledge active={pendingRecording} recordingName={item.name} onSeek={onSeek} />
      : <main className="workspace"><header className="workspace-header"><h1>对话</h1></header>
        <div className="conversation-welcome">
          <h2>{pendingRecording ? '录音保存后继续对话' : '想聊哪段录音？'}</h2>
          <p>{pendingRecording ? '可以随时回到工作台查看字幕和保存状态。' : enabled
            ? '从左侧选择一段已保存的录音，或到工作台开始新录音。'
            : '在常规设置中启用课程助手 Beta，即可对已保存的录音提问。'}</p>
          <div>{!enabled && <Button onClick={onSettings}>打开常规设置</Button>}
            <Button variant="quiet" onClick={onWorkbench}>进入工作台</Button></div>
        </div>
      </main>}
  </div>;
}
