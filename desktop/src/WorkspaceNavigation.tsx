import { Button, Icon, Tip } from './components';

import type { WorkspaceView } from './types';

export function WorkspaceNavigation({ current, onSelect }: {
  current: WorkspaceView | null;
  onSelect: (view: WorkspaceView) => void;
}) {
  return <nav className="workspace-rail" aria-label="主页面">
    {([['chat', '对话', 'chat'], ['recording', '工作台', 'source']] as const).map(([view, label, icon]) =>
      <Tip key={view} label={label} side="right">
        <Button variant="quiet" aria-label={label} aria-current={current === view ? 'page' : undefined}
          onClick={() => onSelect(view)}><Icon name={icon} /></Button>
      </Tip>)}
  </nav>;
}
