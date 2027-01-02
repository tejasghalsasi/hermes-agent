import { expect, it } from 'vitest'

import { graftRefreshedTailOntoBackfill } from '@/app/chat/transcript-backfill'
import { extendRefreshPageToOverlap } from '@/app/chat/transcript-backfill-overlap'
import { type ChatMessage, toChatMessages, upsertToolPart } from '@/lib/chat-messages'
import type { SessionMessage } from '@/types/hermes'

import { reconcileAuthoritativeChatMessages } from './resume-reconcile'
import { overlayConcurrentMessageChanges } from './utils'

const prompt: SessionMessage = { id: 1, role: 'user', content: 'check the build', timestamp: 1 }
const step = (id: number, callId: string, command: string): SessionMessage => ({
  id, role: 'assistant', content: '', timestamp: id,
  tool_calls: [{ id: callId, type: 'function', function: { name: 'terminal', arguments: JSON.stringify({ command }) } }]
})
const saved = (id: number, callId: string, result: string): SessionMessage => ({
  id, role: 'tool', content: result, tool_call_id: callId, timestamp: id
})
const call = (tool_id: string, command: string) => ({ tool_id, name: 'terminal', args: { command } })
const start = (parts: ChatMessage['parts'], id: string, command: string) => upsertToolPart(parts, call(id, command), 'running')
const finish = (parts: ChatMessage['parts'], id: string, command: string, result: string) =>
  upsertToolPart(parts, { ...call(id, command), result }, 'complete')
const reply = (parts: ChatMessage['parts']): ChatMessage => ({ id: 'assistant-stream-1', role: 'assistant', pending: true, parts })

async function switchBack(cached: ChatMessage[], current: ChatMessage[], rows: SessionMessage[]) {
  const tail = await extendRefreshPageToOverlap(toChatMessages(rows), cached, async () => toChatMessages([prompt]))
  const page = graftRefreshedTailOntoBackfill(tail, cached)
  const activation = { session_id: 'rt-1', messages: [], message_count: 0, running: true } as never
  const merged = reconcileAuthoritativeChatMessages(page, cached, activation)
  return overlayConcurrentMessageChanges(merged, cached, current)
}
const calls = (shown: ChatMessage[]) => shown.flatMap(m => m.parts).flatMap(p =>
  p.type === 'tool-call' ? [{ command: (p.args as { command?: string })?.command, result: p.result, id: p.toolCallId }] : [])

it.each([
  ['second call has no saved row yet', false],
  ['second call has a row on the page', true],
])('keeps the later call result distinct when a call id is reused (%s)', async (_name, onPage) => {
  const first = finish(start([], 'call_0', 'make lint'), 'call_0', 'make lint', 'lint-ok')
  const running = reply(start(first, 'call_0', 'make test'))
  const done = reply(finish(running.parts, 'call_0', 'make test', 'test-ok'))
  const asked = toChatMessages([prompt])
  const rows = [prompt, step(2, 'call_0', 'make lint'), saved(3, 'call_0', 'lint-ok')]
  const cached = [...asked, onPage ? running : reply(first)]
  const page = onPage ? [...rows, step(4, 'call_0', 'make test')] : rows

  const got = calls(await switchBack(cached, [...asked, done], page))
  expect(got).toContainEqual(expect.objectContaining({ command: 'make test', result: 'test-ok' }))
  expect(got.find(entry => entry.command === 'make test')?.result).toBe('test-ok')
  expect(got.find(entry => entry.command === 'make lint')?.result).toBe('lint-ok')
})
