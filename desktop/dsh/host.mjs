// One course turn. Python owns credentials, provider calls, source scope and saved history.
import {randomUUID} from 'node:crypto';
import {Context} from '@deepseek-ai/cordis';
import AgentRegistry from '@deepseek-ai/dsh-agent';
import AgentLoop from '@deepseek-ai/dsh-agent-loop';
import BasicCompaction from '@deepseek-ai/dsh-compaction-basic';
import LlmRuntime, {LlmAdapter, createAssistantMessage, createSystemMessage, createUserMessage} from '@deepseek-ai/dsh-llm';
import SessionStore, {Session} from '@deepseek-ai/dsh-session';
import SessionProjectionRegistry from '@deepseek-ai/dsh-session-projection';
import SystemPrompt from '@deepseek-ai/dsh-system-prompt';
import TokenMeter from '@deepseek-ai/dsh-token-meter';
import * as NativeToolExecutor from '@deepseek-ai/dsh-tool-executor-native';
import ToolRegistry from '@deepseek-ai/dsh-tools';
import {registerCourseTool} from './course-tools.mjs';

// A scoped history may contain twenty complete Unicode answers before condensation.
const MAX_FRAME = 2 * 1024 * 1024;

async function* frames(stream) {
  let partial = Buffer.alloc(0);
  for await (const chunk of stream) {
    partial = Buffer.concat([partial, chunk]);
    let end;
    while ((end = partial.indexOf(10)) !== -1) {
      if (end > MAX_FRAME) throw new Error('DSH 消息过大。');
      const frame = partial.subarray(0, end);
      partial = partial.subarray(end + 1);
      yield JSON.parse(frame.toString('utf8'));
    }
    if (partial.length > MAX_FRAME) throw new Error('DSH 消息过大。');
  }
  if (partial.length) throw new Error('DSH 消息不完整。');
}

function emit(message) {
  const line = JSON.stringify(message);
  if (Buffer.byteLength(line) > MAX_FRAME) throw new Error('DSH 消息过大。');
  process.stdout.write(line + '\n');
}

function emitTrajectory(event) {
  const json = JSON.stringify(event);
  if (Buffer.byteLength(json) + 32 <= MAX_FRAME) {
    process.stdout.write('{"type":"trajectory","event":' + json + '}\n');
    return;
  }
  // A native assistant settlement contains both its message and the timed stream.
  // Even when each model RPC fits in one frame, the combined event can be larger.
  const bytes = Buffer.from(json);
  const size = MAX_FRAME / 2;
  for (let offset = 0; offset < bytes.length; offset += size) {
    const part = bytes.subarray(offset, offset + size);
    emit({type: 'trajectory-part', base64: part.toString('base64'), last: offset + part.length === bytes.length});
  }
}

function textOf(blocks) {
  return blocks.filter(block => block.type === 'text').map(block => block.text).join('');
}

function userMessage(text) {
  return createUserMessage({content: [{type: 'text', text}], source: {kind: 'user'}});
}

function historySeed(sessionId, system, history, courseRoute) {
  if (!history.length) return undefined;
  // SQLite restores only validated Q&A pairs into model context. The separately
  // stored native trajectories are for inspection and never seed a later turn.
  const events = [];
  const append = {surfaceOp: 'append'};
  for (let index = 0; index < history.length; index += 2) {
    const turn = index / 2 + 1;
    const position = {turn, step: 1};
    events.push(['turn/start', {turn}], ['step/start', position]);
    if (index === 0) events.push(['system/message', {...position, message: createSystemMessage(system)}, append]);
    const answer = createAssistantMessage({
      source: courseRoute, content: [{type: 'text', text: history[index + 1].content}],
    });
    events.push(['user/message', userMessage(history[index].content), append],
      ['assistant/message', {...position, message: answer, stream: []}, append],
      ['step/end', position], ['turn/end', {turn, reason: {kind: 'completed'}}]);
  }
  return Session.create(sessionId).append(events);
}

function modelMessage(message) {
  if (message.role === 'tool') {
    return {role: 'tool', tool_call_id: message.toolCallId, content: textOf(message.content),
      ...(message.isError ? {is_error: true} : {})};
  }
  const value = {role: message.role, content: textOf(message.content)};
  const calls = message.content.filter(block => block.type === 'tool-call');
  if (calls.length) {
    value.tool_calls = calls.map(({id, name, arguments: args}) => ({
      id, type: 'function', function: {name, arguments: args},
    }));
  }
  return value;
}

async function run(input, rpc) {
  const messages = input.messages;
  const summaryPairs = input.summaryPairs ?? 0;
  if (input.type !== 'run' || !Array.isArray(messages) || messages.at(-1)?.role !== 'user' ||
      !Number.isSafeInteger(summaryPairs) || summaryPairs < 0 || 2 * summaryPairs >= messages.length ||
      (input.model !== undefined && (typeof input.model !== 'string' || !input.model.trim())) ||
      !messages.every((m, index) => m?.role === (index % 2 ? 'assistant' : 'user') && typeof m.content === 'string') ||
      typeof input.system !== 'string' || !Array.isArray(input.tools)) {
    throw new Error('课程对话输入无效。');
  }
  const courseRoute = {provider: 'course', model: input.model ?? 'course'};
  let steps = 0;
  class CourseModel extends LlmAdapter {
    async *stream(request) {
      if (++steps > 16) throw new Error('课程对话超出工具调用轮数。');
      if (request.messages[0]?.role !== 'system') throw new Error('课程对话缺少系统指令。');
      // The course adapter supplies a text-only course summary prompt in place of DSH's coding prompt.
      const reply = request.purpose === 'compaction'
        ? await rpc('summary', {messages: request.messages.slice(1, -1).map(modelMessage)})
        : await rpc('model', {
        messages: request.messages.map(modelMessage),
        tools: (request.tools ?? []).map(schema => ({type: 'function', function: schema})),
      });
      if (reply?.role !== 'assistant') throw new Error('课程模型回复格式错误。');
      const blocks = [];
      if (reply.content) blocks.push({type: 'text', text: reply.content});
      for (const call of reply.tool_calls ?? []) {
        blocks.push({type: 'tool-call', id: call.id, name: call.function.name, arguments: call.function.arguments});
      }
      if (!blocks.length) throw new Error('课程模型未返回内容。');
      for (const [index, block] of blocks.entries()) {
        yield {type: 'block-start', index, blockType: block.type};
        yield {type: 'block-end', index, block};
      }
      if (reply.usage) yield {type: 'usage', usage: reply.usage};
      yield {type: 'finish', reason: {kind: reply.tool_calls?.length ? 'tool-calls' : 'stop'}};
    }
  }

  const ctx = new Context();
  let handle;
  let summaryPending = summaryPairs > 0;
  try {
    // Mount only the model-neutral loop and in-memory services. No CLI profile or shell plugins.
    for (const service of [LlmRuntime, SessionStore, SessionProjectionRegistry, SystemPrompt,
      ToolRegistry, NativeToolExecutor, AgentRegistry, AgentLoop]) {
      await ctx.plugin(service, service === AgentLoop ? {maxParallelToolCalls: 1} : {});
    }
    if (summaryPairs) {
      await ctx.plugin(TokenMeter);
      await ctx.plugin(BasicCompaction, {auto: false});
      // The course budget is expressed in serialized bytes. Compact just its selected older pairs
      // before the first live step, leaving the recent pairs and the current question verbatim.
      ctx.on('agent/pre-step', async ({agent, step, signal}, next) => {
        if (summaryPending && step === 1) {
          const nodes = agent.session.surface.nodes;
          await ctx.compaction.compactRegion(nodes[1], nodes[2 * summaryPairs], agent, signal);
          summaryPending = false;
        }
        return next();
      });
    }
    ctx.llm.registerAdapter(['course'], new CourseModel());
    ctx.systemPrompt.section({name: 'course-policy', order: 0, text: input.system, complete: true});
    for (const schema of input.tools) registerCourseTool(ctx.tools, schema, rpc);
    const sessionId = randomUUID();
    handle = await ctx.agents.create({sessionId, agentOptions: courseRoute,
      seed: historySeed(sessionId, input.system, messages.slice(0, -1), courseRoute)});
    const {agent} = handle;
    let endReason;
    ctx.on('session/event', (session, event) => {
      if (session !== agent.session) return;
      if (event.type === 'turn/end') endReason = event.data.reason.kind;
      if (input.trajectory === true) emitTrajectory(event);
    });
    agent.followup(userMessage(messages.at(-1).content));
    await agent.whenIdle();
    if (summaryPending) throw Object.assign(new Error('课程历史摘要未完成。'), {code: 'compaction'});
    if (endReason !== 'completed') throw new Error('DSH 课程对话未能完成。');
    const answer = agent.session.deriveMessages().at(-1);
    if (answer?.role !== 'assistant' || !textOf(answer.content)) throw new Error('课程模型未返回最终回答。');
    return textOf(answer.content);
  } finally {
    await handle?.dispose();
    await ctx.fiber.dispose();
  }
}

async function main() {
  const input = frames(process.stdin);
  const first = await input.next();
  if (first.done) throw new Error('未收到课程对话。');
  let sequence = 0;
  let transportFailed = false;
  async function rpc(type, fields) {
    if (transportFailed) throw new Error('课程服务已断开。');
    const id = ++sequence;
    emit({type, id, ...fields});
    const {value, done} = await input.next();
    if (done || value.type !== 'result' || value.id !== id || !Object.hasOwn(value, 'value')) {
      transportFailed = true;
      throw new Error('课程服务未返回匹配的回执。');
    }
    return value.value;
  }
  emit({type: 'done', text: await run(first.value, rpc)});
}

main().catch(error => {
  // Neither prompts nor raw provider/tool results belong in stderr or user-facing error text.
  emit({type: 'error', code: error.code === 'compaction' ? 'compaction' : 'run', message: '课程对话运行失败，请重新提问。'});
  process.exitCode = 1;
}).finally(() => process.stdin.destroy());
