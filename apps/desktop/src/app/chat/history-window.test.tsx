import { useAssistantRuntime } from '@assistant-ui/react'
import { act, render } from '@testing-library/react'
import { atom } from 'nanostores'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { stubThreadEnvironment } from '@/components/assistant-ui/test-utils'
import { type TranscriptWindowValue, useTranscriptWindow } from '@/components/assistant-ui/thread/transcript-window'
import type { ChatMessage } from '@/lib/chat-messages'
import { coalesceToolOnlyAssistants, createToolMergeCache } from '@/lib/chat-runtime'
import { $transcriptTailBySessionId } from '@/store/transcript-tail'
import type { SessionMessage } from '@/types/hermes'

import { PRIMARY_SESSION_VIEW, SessionViewProvider } from './session-view'

import { ChatRuntimeBoundary } from '.'

stubThreadEnvironment()

const message = (rowId: number): ChatMessage => ({
  id: `live-${rowId}`,
  rowId,
  role: 'user',
  parts: [{ type: 'text', text: `prompt ${rowId}` }]
})

const page = (rowId: number) => ({
  session_id: 'stored',
  pagination: { has_older: true, has_newer: true, limit: 120, offset: 40, returned: 120, order: 'oldest' },
  messages: Array.from({ length: 120 }, (_, index) => ({
    id: rowId + index,
    role: 'user' as const,
    content: `prompt ${rowId + index}`,
    timestamp: rowId + index
  }))
})

beforeEach(() => {
  $transcriptTailBySessionId.set({})
  Object.defineProperty(window, 'hermesDesktop', { configurable: true, value: { api: vi.fn() } })
})

function mount(storedId = 'stored') {
  const $messages = atom(Array.from({ length: 120 }, (_, index) => message(10_000 + index)))

  const view = {
    ...PRIMARY_SESSION_VIEW,
    $messages,
    $runtimeId: atom<string | null>('runtime'),
    $storedId: atom<string | null>(storedId)
  }

  let window!: Required<TranscriptWindowValue>
  let runtime!: NonNullable<ReturnType<typeof useAssistantRuntime>>

  function Observe() {
    window = useTranscriptWindow()
    runtime = useAssistantRuntime()!

    return null
  }

  const mutations = { onEdit: vi.fn(), onReload: vi.fn(), onCancel: vi.fn(), onThreadMessagesChange: vi.fn() }

  const rendered = render(
    <SessionViewProvider value={view}>
      <ChatRuntimeBoundary busy={false} suppressMessages={false} {...mutations}>
        <Observe />
      </ChatRuntimeBoundary>
    </SessionViewProvider>
  )

  return {
    view,
    mutations,
    ...rendered,
    get window() {
      return window
    },
    get runtime() {
      return runtime
    }
  }
}

describe('bounded direct history runtime', () => {
  it('keeps navigation consumers stable while a live assistant reply advances', () => {
    const mounted = mount()

    const live: ChatMessage = {
      id: 'streaming',
      role: 'assistant',
      pending: true,
      parts: [{ type: 'text', text: 'Working' }]
    }

    const prefix = mounted.view.$messages.get()

    act(() => mounted.view.$messages.set([...prefix, live]))
    const navigation = mounted.window

    act(() =>
      mounted.view.$messages.set([...prefix, { ...live, parts: [{ type: 'text', text: 'Working on the next step' }] }])
    )

    expect(mounted.window).toBe(navigation)
    expect(mounted.runtime.thread.getState().messages.at(-1)?.content[0]).toMatchObject({
      type: 'text',
      text: 'Working on the next step'
    })
  })

  it('reads one around page and selects it without replacing the live store', async () => {
    const api = vi.spyOn(window.hermesDesktop, 'api').mockResolvedValue(page(40))
    const mounted = mount()
    const live = mounted.view.$messages.get()
    let id: string | null = null
    await act(async () => {
      id = await mounted.window.revealRow(40, new AbortController().signal)
    })

    expect(api).toHaveBeenCalledTimes(1)
    const url = new URL(api.mock.calls[0][0].path, 'http://test')
    expect(url.pathname).toBe('/api/sessions/stored/messages/around')
    expect(url.searchParams.get('row_id')).toBe('40')
    expect(url.searchParams.get('limit')).toBe('120')
    expect(mounted.view.$messages.get()).toBe(live)
    expect(mounted.runtime.thread.getState().messages).toHaveLength(120)
    expect(mounted.runtime.thread.getState().messages.some(message => message.id === id)).toBe(true)
    expect(mounted.window.currentMessages?.find(message => message.rowId === 40)?.id).toBe(id)
    expect(mounted.window.isHistorical).toBe(true)
    expect(mounted.window.newerAvailable).toBe(true)
    act(() => {
      mounted.window.returnToLatest()
    })
    expect(mounted.window.isHistorical).toBe(false)
  })

  it('keeps history static during streaming and restores the newest live tail and capabilities', async () => {
    vi.spyOn(window.hermesDesktop, 'api').mockResolvedValue(page(40))
    const mounted = mount()
    await act(async () => {
      await mounted.window.revealRow(40, new AbortController().signal)
    })
    const historical = mounted.runtime.thread.getState().messages
    const snapshot = mounted.window
    // `edit` is the one capability that survives on a bounded page: the rail
    // jump is its only entry and it has no in-thread exit, so dropping it
    // wedged the inline composer after every far jump (#117298).
    expect(mounted.runtime.thread.getState().capabilities.edit).toBe(true)
    expect(mounted.runtime.thread.getState().capabilities.reload).toBe(false)
    expect(mounted.runtime.thread.getState().capabilities.switchToBranch).toBe(false)
    expect(mounted.runtime.thread.getState().isDisabled).toBe(true)
    act(() => {
      mounted.view.$messages.set([...mounted.view.$messages.get(), message(20_000)])
    })
    expect(mounted.runtime.thread.getState().messages).toBe(historical)
    expect(mounted.window).toBe(snapshot)
    expect(await mounted.window.expandWindow()).toBe(false)
    act(() => {
      mounted.window.returnToLatest()
    })
    expect(mounted.runtime.thread.getState().messages.at(-1)?.id).toBe('live-20000')
    expect(mounted.runtime.thread.getState().capabilities.edit).toBe(true)
    expect(mounted.runtime.thread.getState().capabilities.reload).toBe(true)
    expect(mounted.runtime.thread.getState().isDisabled).toBe(false)
    expect(mounted.window.isHistorical).toBe(false)

    for (const callback of Object.values(mounted.mutations)) {
      expect(callback).not.toHaveBeenCalled()
    }
  })

  it('keeps the edit composer available after a rail jump selects a history page', async () => {
    vi.spyOn(window.hermesDesktop, 'api').mockResolvedValue(page(40))
    const mounted = mount()
    await act(async () => {
      await mounted.window.revealRow(40, new AbortController().signal)
    })

    expect(mounted.window.isHistorical).toBe(true)
    expect(mounted.runtime.thread.getState().capabilities.edit).toBe(true)

    // The exact gesture that was dead: clicking a message on the bounded page
    // the rail selected. With `onEdit` dropped on a history page this threw
    // "Runtime does not support editing" (ExternalStoreThreadRuntimeCore
    // .beginEdit) and left the composer unopenable for every message, healed
    // only by the floating jump button's returnToLatest.
    const composer = mounted.runtime.thread.getMessageByIndex(0).composer

    expect(() =>
      act(() => {
        composer.beginEdit()
      })
    ).not.toThrow()
    expect(composer.getState().isEditing).toBe(true)

    act(() => {
      composer.cancel()
    })
    act(() => {
      mounted.window.returnToLatest()
    })
    expect(composer.getState().isEditing).toBe(false)
  })

  it('latest request wins even when the bridge ignores cancellation', async () => {
    const resolves: ((value: ReturnType<typeof page>) => void)[] = []
    vi.spyOn(window.hermesDesktop, 'api').mockImplementation(() => new Promise(resolve => resolves.push(resolve)))
    const mounted = mount()
    let first!: Promise<string | null>
    let second!: Promise<string | null>
    act(() => {
      first = mounted.window.revealRow(40, new AbortController().signal)
      second = mounted.window.revealRow(400, new AbortController().signal)
    })
    expect(await first).toBeNull()
    await act(async () => {
      resolves[1](page(400))
      await second
    })
    const selected = mounted.window.currentMessages
    await act(async () => {
      resolves[0](page(40))
      await Promise.resolve()
    })
    expect(mounted.window.currentMessages).toBe(selected)
    expect(selected[0].rowId).toBe(400)
  })

  it.each(['abort', 'latest', 'session', 'unmount'] as const)('discards pending reads on %s', async action => {
    let resolve!: (value: ReturnType<typeof page>) => void
    vi.spyOn(window.hermesDesktop, 'api').mockImplementation(
      () =>
        new Promise(done => {
          resolve = done
        })
    )
    const mounted = mount()
    const signal = new AbortController()
    let pending!: Promise<string | null>
    act(() => {
      pending = mounted.window.revealRow(40, signal.signal)
    })
    act(() => {
      if (action === 'abort') {
        signal.abort()
      }

      if (action === 'latest') {
        mounted.window.returnToLatest()
      }

      if (action === 'session') {
        mounted.view.$storedId.set('next-session')
        mounted.view.$runtimeId.set('next-runtime')
        mounted.view.$messages.set([message(30_000)])
      }

      if (action === 'unmount') {
        mounted.unmount()
      }
    })
    expect(await pending).toBeNull()
    await act(async () => {
      resolve(page(40))
      await Promise.resolve()
    })
    expect(mounted.view.$messages.get().some(message => message.rowId === 40)).toBe(false)
    expect(mounted.window.isHistorical).toBe(false)
  })

  it('rejects oversized, missing-target and failed responses without losing the selected page', async () => {
    const api = vi.spyOn(window.hermesDesktop, 'api').mockResolvedValue(page(40))
    const mounted = mount()
    await act(async () => {
      await mounted.window.revealRow(40, new AbortController().signal)
    })
    const selected = mounted.window.currentMessages

    for (const response of [
      { ...page(400), messages: [...page(400).messages, ...page(600).messages] },
      page(800),
      null
    ]) {
      if (response) {
        api.mockResolvedValueOnce(response)
      } else {
        api.mockRejectedValueOnce(new Error('offline'))
      }

      await act(async () => {
        expect(await mounted.window.revealRow(400, new AbortController().signal)).toBeNull()
      })
      expect(mounted.window.currentMessages).toBe(selected)
    }
  })
})

/** A complete metadata page: prompt marks are all the range a reader can walk. */
const index = (rowIds: number[]) => ({
  entries: rowIds.map(rowId => ({ row_id: rowId, preview: `prompt ${rowId}` })),
  pagination: { next_cursor: null, has_more: false }
})

describe('paging earlier from an open history window', () => {
  it('keeps earlier messages reachable after a jump to an older mark', async () => {
    const api = vi
      .spyOn(window.hermesDesktop, 'api')
      .mockResolvedValueOnce(page(4000))
      .mockResolvedValueOnce(index([3880, 4000]))
      .mockResolvedValueOnce({ ...page(3880), pagination: { ...page(3880).pagination, has_older: false } })

    const mounted = mount()
    const live = mounted.view.$messages.get()

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    // The row was reached from the rail, but everything before it is still
    // back there: the transcript's own entry point must not retire.
    expect(mounted.window.olderAvailable).toBe(true)

    let grew = false
    await act(async () => {
      grew = (await mounted.window.expandWindow()) === true
    })
    expect(grew).toBe(true)

    const rows = mounted.window.currentMessages?.map(message => message.rowId) ?? []

    expect(rows[0]).toBe(3880)
    expect(rows).toHaveLength(240)
    expect(new Set(rows).size).toBe(240)
    // The prepended page started at the session's first prompt: now retire.
    expect(mounted.window.olderAvailable).toBe(false)
    expect(await mounted.window.expandWindow()).toBe(false)
    expect(mounted.view.$messages.get()).toBe(live)
    expect(api.mock.calls.map(call => call[0].path)).toEqual([
      expect.stringContaining('around?row_id=4000'),
      expect.stringContaining('/timeline?limit=500'),
      expect.stringContaining('around?row_id=3880')
    ])
  })

  it('shows the older page on its own when a turn longer than the page limit separates it from the anchor', async () => {
    vi.spyOn(window.hermesDesktop, 'api')
      // 300 display rows precede the anchor; the previous prompt's forward
      // page (offset 40, 120 rows) ends 140 rows short of it.
      .mockResolvedValueOnce({ ...page(4000), pagination: { ...page(4000).pagination, offset: 300 } })
      .mockResolvedValueOnce(index([3700, 4000]))
      .mockResolvedValueOnce(page(3700))
    const mounted = mount('stored-gap')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    const beforePrepend = vi.fn()
    let grew = false
    await act(async () => {
      grew = (await mounted.window.expandWindow(beforePrepend)) === true
    })

    expect(grew).toBe(true)
    const rows = mounted.window.currentMessages?.map(message => message.rowId) ?? []
    // Never one continuous transcript with a silent hole before 4000.
    expect(rows).toEqual(Array.from({ length: 120 }, (_, index) => 3700 + index))
    expect(beforePrepend).not.toHaveBeenCalled()
  })

  it('retires the entry point when the complete index lists no prompt before the window', async () => {
    const api = vi
      .spyOn(window.hermesDesktop, 'api')
      // The backend counts rows before this page, but none of them is a prompt mark.
      .mockResolvedValueOnce(page(4000))
      .mockResolvedValueOnce(index([4000]))

    const mounted = mount('stored-unlisted')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    expect(mounted.window.olderAvailable).toBe(true)

    let grew = true
    await act(async () => {
      grew = (await mounted.window.expandWindow()) === true
    })
    expect(grew).toBe(false)
    // No page can ever arrive: stop offering one instead of failing forever.
    expect(mounted.window.olderAvailable).toBe(false)
    expect(mounted.window.currentMessages?.[0]?.rowId).toBe(4000)
    expect(await mounted.window.expandWindow()).toBe(false)
    expect(api).toHaveBeenCalledTimes(2)
  })

  it('treats tool-heavy pages as contiguous using wire-row offsets rather than folded message counts', async () => {
    const toolHeavyPage = (startRow: number, offset: number) => ({
      session_id: 'stored-tools',
      pagination: { has_older: true, has_newer: true, limit: 120, offset, returned: 120, order: 'oldest' },
      messages: [
        { id: startRow, role: 'user' as const, content: `prompt ${startRow}`, timestamp: startRow },
        ...Array.from({ length: 119 }, (_, idx) => ({
          id: startRow + 1 + idx,
          role: 'assistant' as const,
          content: idx === 118 ? `reply ${startRow}` : '',
          timestamp: startRow + 1 + idx
        }))
      ]
    })

    vi.spyOn(window.hermesDesktop, 'api')
      // Page at offset 200 (120 raw rows that fold into 2 ChatMessages).
      .mockResolvedValueOnce(toolHeavyPage(4000, 200))
      .mockResolvedValueOnce(index([3880, 4000]))
      // Older page at offset 100 with 120 raw rows ends at 220 >= 200 (contiguous!),
      // even though it also folds into only 2 ChatMessages (100 + 2 < 200).
      .mockResolvedValueOnce(toolHeavyPage(3880, 100))

    const mounted = mount('stored-tools')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })

    const beforePrepend = vi.fn()
    let grew = false
    await act(async () => {
      grew = (await mounted.window.expandWindow(beforePrepend)) === true
    })

    expect(grew).toBe(true)
    expect(beforePrepend).toHaveBeenCalledOnce()
    const rowIds = mounted.window.currentMessages?.map(message => message.rowId) ?? []
    expect(rowIds).toContain(3880)
    expect(rowIds).toContain(4000)
  })
})

describe('paging newer from an open history window', () => {
  it('pages newer display rows with the after keyset read and retires at EOF', async () => {
    const forwardPage = (startRow: number, offset: number, count: number, hasMore: boolean) => ({
      session_id: 'stored-newer',
      pagination: { after: true, has_older: true, has_newer: hasMore, limit: 120, offset, order: 'oldest', returned: count },
      messages: Array.from({ length: count }, (_, idx) => ({
        id: startRow + idx,
        role: 'user' as const,
        content: `prompt ${startRow + idx}`,
        timestamp: startRow + idx
      }))
    })

    const api = vi
      .spyOn(window.hermesDesktop, 'api')
      .mockResolvedValueOnce({ ...page(4000), pagination: { ...page(4000).pagination, offset: 300, has_newer: true } })
      // Each forward read starts right after the window's last display row.
      .mockResolvedValueOnce(forwardPage(4120, 420, 120, true))
      .mockResolvedValueOnce(forwardPage(4240, 540, 37, false))

    const mounted = mount('stored-newer')
    const live = mounted.view.$messages.get()

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    expect(mounted.window.isHistorical).toBe(true)
    expect(mounted.window.newerAvailable).toBe(true)

    let grew = false
    await act(async () => {
      grew = (await mounted.window.expandNewerWindow()) === true
    })
    expect(grew).toBe(true)
    expect(mounted.window.currentMessages?.map(m => m.rowId)).toHaveLength(240)
    expect(mounted.window.currentMessages?.at(-1)?.rowId).toBe(4239)
    expect(mounted.window.newerAvailable).toBe(true)

    await act(async () => {
      grew = (await mounted.window.expandNewerWindow()) === true
    })
    expect(grew).toBe(true)
    expect(mounted.window.currentMessages?.map(m => m.rowId)).toHaveLength(277)
    expect(mounted.window.currentMessages?.at(-1)?.rowId).toBe(4276)
    expect(mounted.window.newerAvailable).toBe(false)
    expect(await mounted.window.expandNewerWindow()).toBe(false)
    expect(mounted.view.$messages.get()).toBe(live)

    const paths = api.mock.calls.map(call => call[0].path)
    expect(paths[1]).toContain('/messages/around?')
    expect(paths[1]).toContain('row_id=4119')
    expect(paths[1]).toContain('after=true')
    expect(paths[1]).not.toContain('include_compacted')
    expect(paths[2]).toContain('row_id=4239')
    expect(paths[2]).toContain('after=true')
  })

  it('continues a single turn longer than the page limit on a rotated lineage', async () => {
    // One 200-row turn: the around prompt page stops at row 120, so the turn's
    // rest must continue through /around's own forward keyset read.
    const api = routeLineage('stored-long-turn', [
      [3960, 40],
      [4000, 200],
      [4200, 120]
    ])
    const mounted = mount('stored-long-turn')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    expect(mounted.window.currentMessages?.at(-1)?.rowId).toBe(4119)

    let grew = false
    await act(async () => {
      grew = (await mounted.window.expandNewerWindow()) === true
    })

    expect(grew).toBe(true)
    expect(mounted.window.currentMessages?.map(message => message.rowId)).toEqual(
      Array.from({ length: 240 }, (_, index) => 4000 + index)
    )
    expect(mounted.window.newerAvailable).toBe(true)
    const forward = new URL(api.mock.calls.at(-1)![0].path, 'http://test')
    expect(forward.pathname.endsWith('/messages/around')).toBe(true)
    expect(forward.searchParams.get('row_id')).toBe('4119')
    expect(forward.searchParams.get('after')).toBe('true')

    await act(async () => {
      grew = (await mounted.window.expandNewerWindow()) === true
    })
    expect(grew).toBe(true)
    expect(mounted.window.currentMessages?.at(-1)?.rowId).toBe(4319)
    expect(mounted.window.newerAvailable).toBe(false)
  })

  it('pages forward across a turn boundary without skipping or repeating display rows', async () => {
    // The window holds turn 4000 (60 rows) and the first 60 of turn 4060: 120 rows.
    routeLineage('stored-cut-turn', [
      [3960, 40],
      [4000, 60],
      [4060, 100],
      [4160, 120]
    ])
    const mounted = mount('stored-cut-turn')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    expect(mounted.window.currentMessages?.at(-1)?.rowId).toBe(4119)

    let grew = false
    for (let page = 0; page < 2; page += 1) {
      await act(async () => {
        grew = (await mounted.window.expandNewerWindow()) === true
      })
      expect(grew).toBe(true)
    }

    // Every row follows the last one on screen; nothing is skipped or repeated.
    expect(mounted.window.currentMessages?.map(message => message.rowId)).toEqual(
      Array.from({ length: 280 }, (_, index) => 4000 + index)
    )
    expect(mounted.window.newerAvailable).toBe(false)
  })

  it('continues after a non-prompt row the timeline index does not list', async () => {
    // Row 4119 renders as a user notice the prompt index does not list and
    // /around cannot start on as a prompt; the forward read keys off it anyway.
    const api = routeLineage(
      'stored-notice',
      [
        [3960, 40],
        [4000, 60],
        [4060, 100],
        [4160, 120]
      ],
      { notices: [4119] }
    )
    const mounted = mount('stored-notice')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    expect(mounted.window.currentMessages?.at(-1)?.rowId).toBe(4119)

    let grew = false
    await act(async () => {
      grew = (await mounted.window.expandNewerWindow()) === true
    })

    expect(grew).toBe(true)
    expect(mounted.window.currentMessages?.map(message => message.rowId)).toEqual(
      Array.from({ length: 240 }, (_, index) => 4000 + index)
    )
    expect(api.mock.calls.every(call => new URL(call[0].path, 'http://test').pathname.endsWith('/messages/around'))).toBe(
      true
    )
  })

  it('finishes a tool-heavy turn across the page boundary when the lineage shifts the offset read', async () => {
    // 50 ancestor rows used to push the offset read back inside the window, in
    // the middle of a tool-heavy turn the page limit cut.
    routeLineage(
      'stored-overlap',
      [
        [3960, 40],
        [4000, 60],
        [4060, 100],
        [4160, 120]
      ],
      { toolTurns: [4060] }
    )
    const mounted = mount('stored-overlap')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    await act(async () => {
      await mounted.window.expandNewerWindow()
    })

    // Turn 4060's 49 calls each render once, with their results.
    const transcript = [...(mounted.window.currentMessages ?? [])]

    const calls = coalesceToolOnlyAssistants(transcript, createToolMergeCache()).flatMap(message =>
      message.parts.flatMap(part => (part.type === 'tool-call' ? [part] : []))
    )

    expect(calls.map(call => call.toolCallId)).toEqual(Array.from({ length: 49 }, (_, index) => `c${4061 + 2 * index}`))
    expect(calls.every(call => Object.hasOwn(call, 'result'))).toBe(true)
  })

  it('keeps the page and the newer offer when the forward read cannot continue yet', async () => {
    vi.spyOn(window.hermesDesktop, 'api')
      .mockResolvedValueOnce({ ...page(4000), pagination: { ...page(4000).pagination, offset: 300, has_newer: true } })
      .mockRejectedValueOnce(new Error('404: row not found'))
    const mounted = mount('stored-gone')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })
    const selected = mounted.window.currentMessages

    let grew = true
    await act(async () => {
      grew = (await mounted.window.expandNewerWindow()) === true
    })

    expect(grew).toBe(false)
    expect(mounted.window.currentMessages).toBe(selected)
    // A row rewritten away mid-paging is not the end of the session.
    expect(mounted.window.newerAvailable).toBe(true)
  })

  it('retires the newer offer when the forward read returns no rows', async () => {
    vi.spyOn(window.hermesDesktop, 'api')
      .mockResolvedValueOnce({ ...page(4000), pagination: { ...page(4000).pagination, offset: 300, has_newer: true } })
      .mockResolvedValueOnce({
        session_id: 'stored-eof',
        pagination: { after: true, has_older: true, has_newer: false, limit: 120, offset: 420, order: 'oldest', returned: 0 },
        messages: []
      })
    const mounted = mount('stored-eof')

    await act(async () => {
      await mounted.window.revealRow(4000, new AbortController().signal)
    })

    let grew = true
    await act(async () => {
      grew = (await mounted.window.expandNewerWindow()) === true
    })

    expect(grew).toBe(false)
    expect(mounted.window.newerAvailable).toBe(false)
  })
})

interface LineageOptions {
  /** Rows that are background notices: user rows the prompt index does not list. */
  notices?: number[]
  /** Turns whose replies are tool calls, each answered by the next row. */
  toolTurns?: number[]
}

function lineageRow(prompt: number, index: number, count: number, options: LineageOptions): SessionMessage {
  const id = prompt + index
  const base = { id, timestamp: id }

  if (index === 0) {
    return { ...base, role: 'user', content: `prompt ${prompt}` }
  }

  if (options.notices?.includes(id)) {
    return { ...base, role: 'user', content: `notice ${id}` }
  }

  if (!options.toolTurns?.includes(prompt) || index === count - 1) {
    return { ...base, role: 'assistant', content: `reply ${id}` }
  }

  return index % 2
    ? {
        ...base,
        role: 'assistant',
        content: '',
        tool_calls: [{ id: `c${id}`, function: { name: 'terminal', arguments: '{}' } }]
      }
    : { ...base, role: 'tool', tool_call_id: `c${id - 1}`, tool_name: 'terminal', content: `out ${id}` }
}

/**
 * A rotated lineage behind one session: `/around` and the prompt index count the
 * resolved session's rows (`turns`, as [prompt row id, row count]). Prompt reads
 * start at a prompt; `after=true` reads start right after any display row, the
 * way the backend's forward keyset read does. Reads are answered by route, so a
 * test does not depend on their order. No `/messages` read is routed: a forward
 * offset read over the full lineage is what used to shift the window.
 */
function routeLineage(storedId: string, turns: [number, number][], options: LineageOptions = {}) {
  const rows = turns.flatMap(([prompt, count]) =>
    Array.from({ length: count }, (_, index) => lineageRow(prompt, index, count, options))
  )

  const prompts = turns.map(([prompt]) => prompt)

  return vi.spyOn(window.hermesDesktop, 'api').mockImplementation(async ({ path }: { path: string }) => {
    const url = new URL(path, 'http://test')

    if (url.pathname.endsWith('/messages/around')) {
      const rowId = Number(url.searchParams.get('row_id'))
      const after = url.searchParams.get('after') === 'true'
      const anchor = rows.findIndex(row => row.id === rowId)

      if (after) {
        if (anchor < 0) {
          throw new Error(`404: ${rowId} is not a display row`)
        }

        const start = anchor + 1
        const messages = rows.slice(start, start + 120)

        return {
          session_id: storedId,
          pagination: {
            after: true,
            has_older: start > 0,
            has_newer: start + messages.length < rows.length,
            limit: 120,
            offset: start,
            returned: messages.length,
            order: 'oldest'
          },
          messages
        }
      }

      // The backend answers 404 for a row that is not a prompt.
      if (!prompts.includes(rowId)) {
        throw new Error(`404: ${rowId} is not a prompt`)
      }

      const start = anchor
      const messages = rows.slice(start, start + 120)

      return {
        session_id: storedId,
        pagination: {
          after: false,
          has_older: start > 0,
          has_newer: start + messages.length < rows.length,
          limit: 120,
          offset: start,
          returned: messages.length,
          order: 'oldest'
        },
        messages
      }
    }

    if (url.pathname.endsWith('/timeline')) {
      return {
        entries: prompts.map(rowId => ({ row_id: rowId, preview: `prompt ${rowId}` })),
        pagination: { next_cursor: null, has_more: false }
      }
    }

    throw new Error(`unrouted ${path}`)
  })
}
