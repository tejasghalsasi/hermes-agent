import { describe, expect, it } from 'vitest'

import { type ChatMessage, toChatMessages, upsertToolPart } from '@/lib/chat-messages'
import type { SessionMessage } from '@/types/hermes'

import { preserveLocalPendingTurnMessages } from './utils'

// A turn with one finished call and one running call, as it looks after switching back.
function shownCallIds(tool: string, viaToolSearch: boolean): string[] {
  // History stores a tool search call as `tool_call`, with the real tool inside its arguments.
  const fn = viaToolSearch
    ? { name: 'tool_call', arguments: JSON.stringify({ calls: [{ name: tool, arguments: {} }] }) }
    : { name: tool, arguments: '{}' }

  const step = (id: number, callId: string): SessionMessage => ({
    id,
    role: 'assistant',
    content: `Check ${callId}.`,
    timestamp: id,
    tool_calls: [{ id: callId, type: 'function', function: fn }]
  })

  const stored: SessionMessage[] = [
    { id: 1, role: 'user', content: 'check the build', timestamp: 1 },
    step(2, 'call_1'),
    { id: 3, role: 'tool', content: 'ok', tool_call_id: 'call_1', timestamp: 3 }
  ]

  // The window holds the first step and a live bubble for the running call. Live events name the real tool.
  const live: ChatMessage = {
    id: 'assistant-stream-1',
    role: 'assistant',
    pending: true,
    parts: upsertToolPart([], { tool_id: 'call_2', name: tool, args: {} }, 'running')
  }

  // The history page read on switch-back already has the running step.
  const page = toChatMessages([...stored, step(4, 'call_2')])

  return preserveLocalPendingTurnMessages(page, [...toChatMessages(stored), live])
    .flatMap(message => message.parts)
    .flatMap(part => (part.type === 'tool-call' ? [part.toolCallId ?? ''] : []))
}

describe('a running step after switching back', () => {
  it('control: a directly called tool is shown once', () => {
    expect(shownCallIds('terminal', false)).toEqual(['call_1', 'call_2'])
  })

  it.each(['mcp__github__list_issues', 'process_manage'])('%s called through tool search is shown once', tool => {
    expect(shownCallIds(tool, true)).toEqual(['call_1', 'call_2'])
  })
})
