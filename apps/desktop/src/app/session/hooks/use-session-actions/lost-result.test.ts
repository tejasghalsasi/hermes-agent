import { expect, it } from 'vitest'

import { graftRefreshedTailOntoBackfill } from '@/app/chat/transcript-backfill'
import { extendRefreshPageToOverlap } from '@/app/chat/transcript-backfill-overlap'
import { sealAcceptedCorrection } from '@/app/session/hooks/use-prompt-actions/rewind'
import { type ChatMessage, toChatMessages, upsertToolPart } from '@/lib/chat-messages'
import type { SessionMessage } from '@/types/hermes'

import { reconcileAuthoritativeChatMessages } from './resume-reconcile'
import { overlayConcurrentMessageChanges } from './utils'

const prompt: SessionMessage = { id: 1, role: 'user', content: 'check the build', timestamp: 1 }

// Saved rows: an assistant step that makes one call, and that call's result.
const step = (id: number, callId: string, command: string): SessionMessage => ({
  id,
  role: 'assistant',
  content: '',
  timestamp: id,
  tool_calls: [{ id: callId, type: 'function', function: { name: 'terminal', arguments: JSON.stringify({ command }) } }]
})

const saved = (id: number, callId: string): SessionMessage => ({
  id,
  role: 'tool',
  content: 'ok',
  tool_call_id: callId,
  timestamp: id
})

// Live events, applied to the running reply.
const call = (tool_id: string, command: string) => ({ tool_id, name: 'terminal', args: { command } })

const start = (parts: ChatMessage['parts'], id: string, command: string) =>
  upsertToolPart(parts, call(id, command), 'running')

const finish = (parts: ChatMessage['parts'], id: string, command: string) =>
  upsertToolPart(parts, { ...call(id, command), result: 'ok' }, 'complete')

const reply = (parts: ChatMessage['parts']): ChatMessage => ({
  id: 'assistant-stream-1',
  role: 'assistant',
  pending: true,
  parts
})

// Switch back. `cached` is the chat as it was left, `rows` the newest saved page, `older` the rows before
// it, `current` the chat after tool.complete arrived while the page was being read.
async function switchBack(cached: ChatMessage[], current: ChatMessage[], rows: SessionMessage[], older = [prompt]) {
  const tail = await extendRefreshPageToOverlap(toChatMessages(rows), cached, async () => toChatMessages(older))
  const page = graftRefreshedTailOntoBackfill(tail, cached)
  const activation = { session_id: 'rt-1', messages: [], message_count: 0, running: true } as never
  const merged = reconcileAuthoritativeChatMessages(page, cached, activation)

  return overlayConcurrentMessageChanges(merged, cached, current)
}

// In every case `make test` finished during the read, so its result must still show.
const expectResult = (shown: ChatMessage[]) =>
  expect(shown.flatMap(message => message.parts)).toContainEqual(
    expect.objectContaining({ args: expect.objectContaining({ command: 'make test' }), result: 'ok' })
  )

it.each([
  ['interrupt', false],
  ['steer', true]
])('A. a correction sits below the running reply (%s)', async (_mode, keepRunningTools) => {
  const correction: ChatMessage = { id: 'user-2', role: 'user', parts: [{ type: 'text', text: 'also the docs' }] }
  const running = reply(start([], 't1', 'make test'))
  const messages = [...toChatMessages([prompt]), running, correction]
  const state = { interimBoundaryPending: false, streamId: running.id, messages }
  const cached = sealAcceptedCorrection(state, correction.id, { keepRunningTools }).messages
  const current = cached.map(m => (m.id === running.id ? { ...m, parts: finish(m.parts, 't1', 'make test') } : m))

  expectResult(await switchBack(cached, current, [prompt, step(2, 't1', 'make test')]))
})

it('B. a long first turn: the prompt is no longer on the newest page', async () => {
  // Sent from this window, so the prompt has no saved row id yet. The page starts after it.
  const sent: ChatMessage = { id: 'user-1', role: 'user', parts: [{ type: 'text', text: 'check the build' }] }
  const running = reply(start(finish(start([], 't1', 'make lint'), 't1', 'make lint'), 't2', 'make test'))
  const done = reply(finish(running.parts, 't2', 'make test'))
  const rows = [step(2, 't1', 'make lint'), saved(3, 't1'), step(4, 't2', 'make test')]

  expectResult(await switchBack([sent, running], [sent, done], rows))
})

it.each([
  ['starts and ends while the page is read', false],
  ['was already running and ends then', true]
])('C. one call id used twice in a turn: the second call %s', async (_case, onPage) => {
  const first = finish(start([], 'call_0', 'make lint'), 'call_0', 'make lint')
  const running = reply(start(first, 'call_0', 'make test'))
  const done = reply(finish(running.parts, 'call_0', 'make test'))
  const asked = toChatMessages([prompt])
  const rows = [prompt, step(2, 'call_0', 'make lint'), saved(3, 'call_0')]
  // A call's row is saved before tool.start, so only a call that was already running is on the page.
  const cached = [...asked, onPage ? running : reply(first)]
  const page = onPage ? [...rows, step(4, 'call_0', 'make test')] : rows

  expectResult(await switchBack(cached, [...asked, done], page))
})
