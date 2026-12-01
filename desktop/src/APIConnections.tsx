import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { Button, ConfirmDialog, Modal } from './components';
import { bridge, request, type APIConnection, type APIConnectionsView } from './types';

export function useAPIConnections() {
  const [view, setView] = useState<APIConnectionsView | null>(null);
  const [loadError, setLoadError] = useState('');
  const revision = useRef(0);
  const load = useCallback(async () => {
    const start = ++revision.current;
    setLoadError('');
    try {
      const snapshot = await request('api.list');
      if (revision.current === start) setView(snapshot);
    } catch (error) {
      if (revision.current === start) setLoadError((error as Error).message);
    }
  }, []);
  useEffect(() => {
    const unsubscribe = bridge?.subscribe(({ event, data }) => {
      if (event === 'api-connections') {
        revision.current++;
        setView(data); setLoadError('');
      }
    });
    void load();
    return () => { revision.current++; unsubscribe?.(); };
  }, [load]);
  return { view, load, loadError };
}

type ConnectionState = ReturnType<typeof useAPIConnections>;
const providerNames = { openai: 'OpenAI / 兼容接口', deepseek: 'DeepSeek' };
const defaultUrls = { openai: 'https://api.openai.com/v1', deepseek: 'https://api.deepseek.com' };

function connectionLabel(connection: APIConnection, connections: APIConnection[]) {
  const sameName = connections.filter(other => other.id !== connection.id && other.name === connection.name);
  if (!sameName.length) return connection.name;
  return sameName.some(other => other.base_url === connection.base_url)
    ? `${connection.name} · ${connection.id}` : `${connection.name} · ${connection.base_url}`;
}

export function APIModelPicker({ state, disabled }: { state: ConnectionState; disabled?: boolean }) {
  const { view, load, loadError } = state;
  const id = useId();
  const [saving, setSaving] = useState(false), [error, setError] = useState('');
  const selected = view?.selected;
  const groups = view?.connections.filter(connection => connection.models.length) || [];
  return <div className="api-model-picker">
    <label htmlFor={id}>课程助手模型</label>
    <select className="choice" id={id} aria-describedby={`${id}-hint`} disabled={!groups.length || saving || disabled}
      value={selected ? JSON.stringify([selected.connection_id, selected.model]) : ''}
      onChange={async event => {
        const [connection_id, model] = JSON.parse(event.target.value);
        setSaving(true); setError('');
        try { await request('api.select', { connection_id, model }); }
        catch (err) { setError((err as Error).message); }
        finally { setSaving(false); }
      }}>
      {!selected && <option value="" disabled>{!view ? loadError ? '读取失败' : '正在读取…' : groups.length ? '选择模型…' : '请先获取模型'}</option>}
      {groups.map(connection => {
        const label = connectionLabel(connection, view!.connections);
        return <optgroup key={connection.id} label={label}>{connection.models.map(model =>
          <option key={model} value={JSON.stringify([connection.id, model])}>{model} · {label}</option>
        )}</optgroup>;
      })}
    </select>
    {loadError && <Button onClick={load}>重新读取</Button>}
    <small className="muted" id={`${id}-hint`}>课程问答需要支持工具调用的模型，助手会用工具读取字幕和课件。</small>
    {(error || loadError) && <p className="error" role="alert">{error || loadError}</p>}
  </div>;
}

type EditorProps = {
  connection: APIConnection | null;
  onClose: () => void;
  onSaved: (id: string, discover: boolean) => void;
};
function ConnectionEditor({ connection, onClose, onSaved }: EditorProps) {
  const id = useId();
  const [provider, setProvider] = useState<APIConnection['provider']>(connection?.provider || 'openai');
  const [name, setName] = useState(connection?.name || '');
  const [url, setUrl] = useState(connection?.base_url || defaultUrls.openai);
  const [key, setKey] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const targetChanged = !connection || connection.provider !== provider || connection.base_url !== url.trim().replace(/\/+$/, '');
  const discover = targetChanged || !!key.trim();
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError('');
    try {
      const result = await request('api.save', { ...(connection && { id: connection.id }), name: name.trim(), provider,
        base_url: url.trim(), ...(key.trim() && { api_key: key.trim() }) });
      setKey('');
      onSaved(result.saved_id, discover);
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  return <Modal title={connection ? '编辑 API 连接' : '添加 API 连接'} open onClose={() => { if (!busy) onClose(); }}
    actions={<><Button disabled={busy} onClick={onClose}>取消</Button>
      <Button variant="primary" type="submit" form={id} disabled={busy}>{busy ? '正在保存…' : discover ? '保存并获取模型' : '保存'}</Button></>}>
    <form id={id} className="api-editor" method="post" onSubmit={submit}
      onKeyDown={event => { if (event.key === 'Enter' && event.nativeEvent.isComposing) event.preventDefault(); }}>
      <label htmlFor={`${id}-name`}>连接名称</label>
      <input id={`${id}-name`} name="name" required maxLength={80} placeholder="例如：我的 OpenAI" disabled={busy}
        value={name} onChange={event => setName(event.target.value)} />
      <label htmlFor={`${id}-provider`}>接口类型</label>
      <select id={`${id}-provider`} className="choice" name="provider" disabled={busy} value={provider} onChange={event => {
        const next = event.target.value as APIConnection['provider'];
        setUrl(next === connection?.provider ? connection.base_url : defaultUrls[next]);
        setProvider(next); setKey('');
      }}>
        <option value="openai">{providerNames.openai}</option><option value="deepseek">{providerNames.deepseek}</option>
      </select>
      <label htmlFor={`${id}-url`}>API 基础地址</label>
      <input id={`${id}-url`} name="base_url" type="url" required maxLength={2048} readOnly={provider === 'deepseek'} disabled={busy}
        aria-describedby={`${id}-url-help`} autoCapitalize="none" spellCheck={false} value={url} onChange={event => setUrl(event.target.value)} />
      <small id={`${id}-url-help`} className="muted">{provider === 'deepseek' ? '使用 DeepSeek 官方接口。' : '使用官方地址，或填写服务商提供的 OpenAI 兼容基础地址。'}</small>
      <label htmlFor={`${id}-key`}>API 密钥</label>
      <input id={`${id}-key`} name="api_key" type="password" maxLength={512} required={targetChanged} disabled={busy} autoComplete="new-password"
        aria-describedby={`${id}-key-help`} autoCapitalize="none" spellCheck={false} value={key} onChange={event => setKey(event.target.value)} />
      <small id={`${id}-key-help`} className="muted">{targetChanged ? '为此地址输入密钥，保存到系统凭据存储。' : '输入或更换此连接的密钥，留空保留原值。'}</small>
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  </Modal>;
}

export function APIConnectionsManager({ state }: { state: ConnectionState }) {
  const { view } = state;
  const [editor, setEditor] = useState<APIConnection | 'new' | null>(null), [removing, setRemoving] = useState<APIConnection | null>(null);
  const [refreshing, setRefreshing] = useState<string[]>([]), [feedback, setFeedback] = useState<Record<string, string>>({});
  async function refresh(id: string) {
    setRefreshing(ids => [...ids, id]);
    setFeedback(old => ({ ...old, [id]: '' }));
    try {
      const result = await request('api.refresh', { id });
      const count = result.connections.find(connection => connection.id === id)?.models.length;
      if (count !== undefined) setFeedback(old => ({ ...old, [id]: `已获取 ${count} 个模型` }));
    } catch (error) { setFeedback(old => ({ ...old, [id]: (error as Error).message })); }
    finally { setRefreshing(ids => ids.filter(current => current !== id)); }
  }
  return <div className="api-manager">
    <APIModelPicker state={state} />
    <div className="api-list-heading"><h3>已保存的连接</h3><Button disabled={!view} onClick={() => setEditor('new')}>添加连接</Button></div>
    {view && <div className="settings-group api-list">{!view.connections.length && <p className="muted">添加连接后即可获取课程助手可用的模型。</p>}
      {view.connections.map(connection => <div className="settings-row" key={connection.id}>
        <div><div className="settings-label">{connectionLabel(connection, view.connections)}</div>
          <p>{connection.base_url} · {connection.models.length} 个模型</p>
          {feedback[connection.id] && <p role="status">{feedback[connection.id]}</p>}</div>
        <div className="settings-control">
          <Button disabled={refreshing.includes(connection.id)} onClick={() => refresh(connection.id)}>{refreshing.includes(connection.id) ? '正在获取…' : '刷新模型'}</Button>
          <Button disabled={refreshing.includes(connection.id)} onClick={() => setEditor(connection)}>编辑</Button>
          <Button variant="quiet" disabled={refreshing.includes(connection.id)} onClick={() => setRemoving(connection)}>移除</Button>
        </div>
      </div>)}
    </div>}
    {editor && view && <ConnectionEditor connection={editor === 'new' ? null : editor} onClose={() => setEditor(null)}
      onSaved={(id, discover) => {
        setEditor(null);
        if (discover) void refresh(id);
      }} />}
    {removing && <ConfirmDialog title="移除 API 连接" description={`移除「${removing.name}」及其保存的密钥？`} confirm="移除连接"
      onClose={() => setRemoving(null)} onConfirm={() => request('api.remove', { id: removing.id })} />}
  </div>;
}

export function APIConnectionsSettings() {
  const state = useAPIConnections();
  return <APIConnectionsManager state={state} />;
}
