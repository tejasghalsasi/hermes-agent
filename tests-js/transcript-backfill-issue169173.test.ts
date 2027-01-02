// #169173 repro: a corrupted displayed page's older rows must not append after newer held turns.
import { describe, expect, it } from 'vitest'

import { mergeNewerTranscriptPage } from '../apps/desktop/src/app/chat/transcript-backfill'
import type { ChatMessage } from '../apps/desktop/src/lib/chat-messages'

const chat = (id: string, rowId: number, text = id): ChatMessage => ({
  id,
  role: 'user',
  rowId,
  parts: [{ type: 'text', text }]
})

describe('mergeNewerTranscriptPage corrupted compaction head (#169173)', () => {
  it('inserts unmatched durable rows chronologically instead of appending them after the follow-up', () => {
    const held = [chat('original', 54498), chat('follow-up', 54889), chat('answer', 54890)]
    const corruptedOldestFirst = [
      chat('carrier-5', 54827, '47K summary'),
      chat('early-reply', 54573),
      chat('mid-reply', 54500),
      chat('answer', 54890) // overlap deduped
    ]

    const merged = mergeNewerTranscriptPage(held, corruptedOldestFirst)

    expect(merged.map(message => message.rowId)).toEqual([54498, 54500, 54573, 54827, 54889, 54890])
    expect(merged.map(message => message.id)).toEqual(['original', 'mid-reply', 'early-reply', 'carrier-5', 'follow-up', 'answer'])
  })

  it('still appends ordinary newer pages in order and keeps identity when nothing is new', () => {
    const held = [chat('a', 1), chat('b', 2)]
    expect(mergeNewerTranscriptPage(held, [chat('b', 2), chat('c', 3), chat('d', 4)]).map(m => m.rowId))
      .toEqual([1, 2, 3, 4])
    expect(mergeNewerTranscriptPage(held, [chat('b', 2)])).toBe(held)
  })
})
