import { useCallback, useLayoutEffect, useState, useSyncExternalStore } from 'react';
import { Context } from '@deepseek-ai/cordis';
import { zh as common } from '@deepseek-ai/dsh-client-locale/src/locales/zh.ts';
import { installIconSprite } from '@deepseek-ai/dsh-client-ui-theme/src/client/icon-sprite.ts';
import { ConversationNodeAssembler } from '@deepseek-ai/dsh-client-ui-conversation/src/client/conversation/assembler.ts';
import { ConversationEventRegistry } from '@deepseek-ai/dsh-client-ui-conversation/src/client/conversation/event-registry.ts';
import { ConversationViewRegistry } from '@deepseek-ai/dsh-client-ui-conversation/src/client/conversation/view-registry.ts';
import { inspectSystemPrompt } from '@deepseek-ai/dsh-client-ui-conversation/src/client/contract/system-prompt.ts';
import { inspectRequestPrompt } from '@deepseek-ai/dsh-client-ui-conversation/src/client/contract/request-inspection.ts';
import { TrajectoryView } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/TrajectoryView.tsx';
import { registerTrajectoryMessageDefinitions } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/trajectory-message-definitions.ts';
import { registerTrajectoryAssistantDefinition } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/trajectory-assistant-definition.ts';
import { registerTrajectoryRequestHeaderDefinition } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/trajectory-request-header-definition.ts';
import { registerTrajectoryToolDefinition } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/trajectory-tool-definition.ts';
import { registerTrajectoryCompactionDefinitions } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/trajectory-compaction-definition.ts';
import { EMPTY_TRAJECTORY_SNAPSHOT, registerTrajectoryConversationView } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/trajectory-snapshot-builder.ts';
import { zh } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/locales.ts';
import { createTrajectoryDurationStore } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/duration-store.ts';
import { createTrajectoryStringWrappingStore } from '@deepseek-ai/dsh-client-ui-trajectory/src/client/string-wrapping-store.ts';
import './course-trajectory.css';

// Reuse the same event definitions, projector and React view as DSH's conversation.view slot.
// AgentScribe supplies the event window locally. It has no DSH Web gateway or attachment service.
const context = new Context();
installIconSprite(context);
const definitions = new ConversationEventRegistry(context);
const views = new ConversationViewRegistry(context);
const services = { uiConversation: { events: definitions, views, inspectSystemPrompt, inspectRequestPrompt } };
registerTrajectoryMessageDefinitions(services);
registerTrajectoryRequestHeaderDefinition(services);
registerTrajectoryAssistantDefinition(services);
registerTrajectoryToolDefinition(services);
registerTrajectoryCompactionDefinitions(services);
registerTrajectoryConversationView(services);

function translate(key, values) {
  if (key === 'record.rawResultUnavailable') return '本次课程工具的回执见下方「渲染结果」。';
  return (zh[key] ?? common[key] ?? key).replace(/\{(\w+)\}/g, (token, name) => values?.[name] ?? token);
}

const residentSession = { openState: 'open', loadingOlder: false, hasMore: false };
const useSession = select => select(residentSession);
const loadOlder = async () => false;
const noImageSlot = () => null;
const duration = createTrajectoryDurationStore();
const wrapping = createTrajectoryStringWrappingStore();
const jsonStringWrapping = { getDefault: wrapping.getSnapshot, setDefault: wrapping.set };
function useDuration(select) {
  return select(useSyncExternalStore(duration.subscribe, duration.getSnapshot));
}

class CourseProjection {
  assembler = new ConversationNodeAssembler(definitions, views);
  previous = [];

  constructor() {
    this.assembler.activateTarget('trajectory');
  }

  update(events) {
    const previous = this.previous;
    if (previous === events) return this.assembler.get('trajectory');
    if (previous.length && (events.length < previous.length || events[0] !== previous[0]
        || events[previous.length - 1] !== previous[previous.length - 1])) {
      this.assembler.replaceWindow(events.map(event => ({ type: 'event', event })), false);
    } else {
      for (let index = previous.length; index < events.length; index++) {
        this.assembler.append({ type: 'event', event: events[index] });
      }
    }
    this.assembler.flush();
    this.previous = events;
    return this.assembler.get('trajectory');
  }
}

// The course host persists its canonical JSON result once in this versioned text block.
// Unmarked DSH output has no such contract and stays in the rendered-result section.
function courseReceipt(event) {
  const { meta, message, error } = event.data;
  if (meta?.courseReceipt !== 1 || error != null || message?.isError) return;
  const content = message?.content;
  if (!Array.isArray(content) || content.length !== 1 || content[0]?.type !== 'text'
      || typeof content[0].text !== 'string') throw new TypeError('Invalid course receipt block');
  const value = JSON.parse(content[0].text);
  if (value === null || typeof value !== 'object') throw new TypeError('Invalid course receipt value');
  const ids = Array.isArray(meta.source_ids) ? meta.source_ids.filter(id => typeof id === 'string') : [];
  const sources = Array.from(new Set(ids), id => {
    const span = Array.isArray(value.spans) ? value.spans.find(row => row?.id === id) : undefined;
    const start = span?.start ?? (Object.hasOwn(value, id) ? value[id]?.start : undefined);
    return { id, start: Number.isFinite(start) && start >= 0 ? start : undefined };
  });
  return { value, sources };
}

export default function CourseTrajectoryView({ events, renderSources }) {
  const [projection] = useState(() => new CourseProjection());
  const [snapshot, setSnapshot] = useState(EMPTY_TRAJECTORY_SNAPSHOT);
  const [inspected, setInspected] = useState(null);
  useLayoutEffect(() => setSnapshot(projection.update(events)), [projection, events]);
  const watchToolResult = useCallback((seq, publish) => {
    const event = events.find(row => row.seq === seq && row.type === 'tool/result');
    let receipt;
    try {
      receipt = event && courseReceipt(event);
    } catch {
      receipt = { damaged: true };
    }
    publish(receipt?.value);
    setInspected(receipt ?? null);
    return () => setInspected(null);
  }, [events]);
  const t = (key, values) => inspected?.damaged && key === 'record.rawResultUnavailable'
    ? '这条结构化回执不完整，可在下方核对已保存的渲染结果。' : translate(key, values);
  return <>
    <div className="course-trajectory-view">
      <TrajectoryView t={t} useSession={useSession} useTrajectory={select => select(snapshot)}
        useDuration={useDuration} setActualDuration={duration.set} jsonStringWrapping={jsonStringWrapping}
        watchToolResult={watchToolResult} loadOlder={loadOlder} renderSlot={noImageSlot} />
    </div>
    {!!inspected?.sources?.length && renderSources?.(inspected.sources)}
  </>;
}
