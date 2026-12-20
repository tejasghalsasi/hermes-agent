import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { capabilityScoped, hermesApi, type ProfileScope, sessionReadOwnerPin } from '@/api/client'
import { TOOL_OUTPUT_PREVIEW_CHARS } from '@/api/sessions'
import {
  cachedTimelineIndex,
  previousPromptRowId,
  timelineIndexKey
} from '@/components/assistant-ui/thread/timeline-index'
import { type ChatMessage, toChatMessages } from '@/lib/chat-messages'
import type { SessionMessage, SessionMessagesResponse } from '@/types/hermes'

import { mergeNewerTranscriptPage, mergeOlderTranscriptPage } from './transcript-backfill'

export const HISTORY_WINDOW_LIMIT = 120

/** The around route is intentionally isolated from tail/backfill bookkeeping. */
export interface HistoryWindowResponse extends SessionMessagesResponse {
  pagination: NonNullable<SessionMessagesResponse['pagination']> & {
    /** True when the backend answered a forward keyset read (`after=true`). */
    after?: boolean
    has_older: boolean
    has_newer: boolean
  }
}

interface HistoryPage {
  messages: ChatMessage[]
  olderAvailable: boolean
  newerAvailable: boolean
  /** Display rows before this page's first row; how two pages prove they touch. */
  offset: number
  /** Exclusive end display-row offset covered by this window (wire rows, not folded ChatMessages). */
  endOffset: number
  /**
   * Durable id of this window's last display row. The forward keyset read
   * (`after=true`) starts right after it in `/around`'s own display order.
   */
  boundaryRowId?: number
}

function historyRoute(storedId: string, scope: ProfileScope) {
  // Owner connection pin (#125372): an around-read for a session owned by
  // another registry connection must read THAT host, not the ambient one.
  return {
    ...capabilityScoped(scope),
    ...(typeof scope === 'object' && scope?.connectionId === 'local' ? { connectionId: 'local' } : {}),
    ...sessionReadOwnerPin(storedId, scope)
  }
}

function rawRowId(message: SessionMessage | undefined): number | undefined {
  return message?.row_id ?? (typeof message?.id === 'number' ? message.id : undefined)
}

export async function fetchHistoryWindow(
  storedId: string,
  rowId: number,
  scope: ProfileScope,
  signal: AbortSignal
): Promise<HistoryPage> {
  signal.throwIfAborted()

  const route = historyRoute(storedId, scope)
  const query = new URLSearchParams({
    row_id: String(rowId),
    limit: String(HISTORY_WINDOW_LIMIT),
    tool_preview_chars: String(TOOL_OUTPUT_PREVIEW_CHARS)
  })

  if (route.profile) {
    query.set('profile', route.profile)
  }

  // The Electron REST bridge cannot transfer AbortSignal over IPC. Cancellation
  // below releases the caller immediately and fences the eventual bounded read;
  // it does not pretend to cancel backend I/O or fall back to a full transcript.
  const response = await hermesApi<HistoryWindowResponse>({
    ...route,
    method: 'GET',
    path: `/api/sessions/${encodeURIComponent(storedId)}/messages/around?${query}`
  })

  signal.throwIfAborted()

  if (!Array.isArray(response.messages) || response.messages.length > HISTORY_WINDOW_LIMIT) {
    throw new Error('History response exceeds the bounded page size.')
  }

  const offset = Math.max(0, Number(response.pagination.offset) || 0)
  const returned = Math.max(response.messages.length, Number(response.pagination.returned) || 0)

  return {
    messages: toChatMessages(response.messages),
    olderAvailable: response.pagination.has_older === true,
    newerAvailable: response.pagination.has_newer === true,
    offset,
    endOffset: offset + returned,
    boundaryRowId: rawRowId(response.messages.at(-1))
  }
}

/**
 * Read forward from a window's last display row with `/around`'s own keyset:
 * `row_id=<last row>&after=true` returns the display rows whose sort order
 * follows that row, whatever the session's compression lineage. A rotated
 * lineage no longer shifts the read, and a turn longer than the page limit
 * continues row by row.
 */
async function fetchNewerHistoryPage(
  storedId: string,
  afterRowId: number,
  scope: ProfileScope,
  signal: AbortSignal
): Promise<{
  messages: ChatMessage[]
  offset: number
  returned: number
  boundaryRowId?: number
  hasMore: boolean
}> {
  signal.throwIfAborted()

  const route = historyRoute(storedId, scope)

  const query = new URLSearchParams({
    row_id: String(afterRowId),
    after: 'true',
    limit: String(HISTORY_WINDOW_LIMIT),
    tool_preview_chars: String(TOOL_OUTPUT_PREVIEW_CHARS)
  })

  if (route.profile) {
    query.set('profile', route.profile)
  }

  const response = await hermesApi<HistoryWindowResponse>({
    ...route,
    method: 'GET',
    path: `/api/sessions/${encodeURIComponent(storedId)}/messages/around?${query}`
  })

  signal.throwIfAborted()

  if (
    !Array.isArray(response.messages) ||
    response.messages.length > HISTORY_WINDOW_LIMIT ||
    response.pagination?.after !== true
  ) {
    throw new Error('History response is not a forward keyset page.')
  }

  return {
    messages: toChatMessages(response.messages),
    offset: Math.max(0, Number(response.pagination.offset) || 0),
    returned: Math.max(response.messages.length, Number(response.pagination.returned) || 0),
    boundaryRowId: rawRowId(response.messages.at(-1)),
    hasMore: response.pagination.has_newer === true
  }
}

function mergeOlderHistoryPages(current: HistoryPage, next: HistoryPage): { contiguous: boolean; page: HistoryPage } {
  // The around route reads forward from a prompt, so a turn longer than the
  // page limit leaves rows between that page's end and this anchor. Never
  // paint that as one continuous transcript: show the older page on its own
  // instead, the way a rail jump to that mark would. Compare display-row
  // offsets (next.endOffset), not coalesced ChatMessage counts: a 120-row
  // tool-heavy page often folds into 1-4 ChatMessages.
  const contiguous = next.endOffset >= current.offset

  if (!contiguous) {
    return { contiguous: false, page: next }
  }

  return {
    contiguous: true,
    page: {
      ...next,
      messages: mergeOlderTranscriptPage(current.messages, next.messages),
      newerAvailable: current.newerAvailable,
      endOffset: Math.max(current.endOffset, next.endOffset),
      boundaryRowId: next.endOffset > current.endOffset ? next.boundaryRowId : current.boundaryRowId
    }
  }
}

interface HistoryWindowOptions {
  /** Include runtime, durable id, owner connection/profile, and suppression. */
  scopeKey: string
  storedId: string | null
  scope: ProfileScope
  isCurrent: () => boolean
}

/** A single replaceable display page, never merged into the live message store. */
export function useHistoryWindow({ scopeKey, storedId, scope, isCurrent }: HistoryWindowOptions) {
  const lifetime = useMemo(() => ({ scopeKey }), [scopeKey])
  const latest = useRef({ lifetime, page: null as HistoryPage | null, storedId, scope, isCurrent })
  const pending = useRef<AbortController | null>(null)
  const [selection, setSelection] = useState<{ lifetime: object; page: HistoryPage } | null>(null)
  const page = selection?.lifetime === lifetime ? selection.page : null

  latest.current = { lifetime, page, storedId, scope, isCurrent }

  const cancel = useCallback(() => {
    pending.current?.abort()
    pending.current = null
  }, [])

  useEffect(() => cancel, [cancel, lifetime])

  const returnToLatest = useCallback(() => {
    cancel()
    setSelection(null)
  }, [cancel])

  const revealRow = useCallback(
    async (rowId: number, signal: AbortSignal): Promise<string | null> => {
      cancel()

      if (signal.aborted || !Number.isSafeInteger(rowId) || rowId <= 0) {
        return null
      }

      const captured = latest.current

      if (!captured.storedId || !captured.isCurrent()) {
        return null
      }

      const controller = new AbortController()
      pending.current = controller
      const abort = () => controller.abort()
      signal.addEventListener('abort', abort, { once: true })
      let release!: () => void

      const aborted = new Promise<null>(resolve => {
        release = () => resolve(null)
        controller.signal.addEventListener('abort', release, { once: true })
      })

      try {
        const next = await Promise.race([
          fetchHistoryWindow(captured.storedId, rowId, captured.scope, controller.signal),
          aborted
        ])

        if (
          !next ||
          controller.signal.aborted ||
          latest.current.lifetime !== captured.lifetime ||
          !captured.isCurrent()
        ) {
          return null
        }

        const target = next.messages.find(message => message.rowId === rowId)

        if (!target) {
          return null
        }

        setSelection({ lifetime: captured.lifetime, page: next })

        return target.id
      } catch {
        // Missing/older backend, unreadable row, and failed reads preserve the
        // current page. The caller reports failure and can retry explicitly.
        return null
      } finally {
        signal.removeEventListener('abort', abort)
        controller.signal.removeEventListener('abort', release)

        if (pending.current === controller) {
          pending.current = null
        }
      }
    },
    [cancel]
  )

  /**
   * Prepend the page before this window's first prompt. The anchor's
   * predecessor comes from the same prompt index the rail draws, so the
   * transcript's entry point and the rail page one range. `beforePrepend` is
   * spent in the same commit as the prepend, exactly like a live-page grow.
   */
  const revealOlder = useCallback(
    async (beforePrepend?: () => void): Promise<boolean> => {
      const captured = latest.current
      const current = captured.page

      // No older rows before this page's first row, or nothing to anchor on yet.
      if (!current?.olderAvailable || !captured.storedId || !captured.isCurrent()) {
        return false
      }

      const anchor = current.messages.find(message => message.role === 'user' && message.rowId !== undefined)?.rowId

      cancel()
      const controller = new AbortController()
      pending.current = controller

      try {
        const rowId = await previousPromptRowId(captured.storedId, captured.scope, anchor)

        if (rowId === null || controller.signal.aborted) {
          // A complete index that lists no prompt before this window means the
          // backend's older rows can never be paged to: retire the offer so the
          // button and the top-edge auto-page stop promising a page that never
          // arrives. An incomplete index still leaves the page untouched for a retry.
          if (
            rowId === null &&
            anchor !== undefined &&
            !controller.signal.aborted &&
            latest.current.page === current &&
            cachedTimelineIndex(timelineIndexKey(captured.storedId, captured.scope))?.complete
          ) {
            setSelection({ lifetime: captured.lifetime, page: { ...current, olderAvailable: false } })
          }

          return false
        }

        const next = await fetchHistoryWindow(captured.storedId, rowId, captured.scope, controller.signal)
        const merged = mergeOlderHistoryPages(current, next)

        // A window replaced while this one was in flight owns the display page.
        if (
          controller.signal.aborted ||
          merged.page.messages === current.messages ||
          latest.current.lifetime !== captured.lifetime ||
          latest.current.page !== current
        ) {
          return false
        }

        if (merged.contiguous) {
          beforePrepend?.()
        }

        setSelection({ lifetime: captured.lifetime, page: merged.page })

        return true
      } catch {
        // Missing/older backend, unreadable page, and an index that cannot name
        // the predecessor all leave the page untouched; the caller reports
        // failure and can retry explicitly.
        return false
      } finally {
        if (pending.current === controller) {
          pending.current = null
        }
      }
    },
    [cancel]
  )

  /**
   * Append the next newer display page right after this window's last display
   * row (`after=true` in `/around`'s own order), so scrolling back down from a
   * historical jump continues smoothly through remaining rows (including turns
   * longer than 120 rows on a rotated compression lineage) instead of hitting
   * a hard stop.
   */
  const revealNewer = useCallback(async (): Promise<boolean> => {
    const captured = latest.current
    const current = captured.page

    if (!current?.newerAvailable || !captured.storedId || !captured.isCurrent() || current.boundaryRowId === undefined) {
      return false
    }

    cancel()
    const controller = new AbortController()
    pending.current = controller

    const isStale = () =>
      controller.signal.aborted ||
      latest.current.lifetime !== captured.lifetime ||
      latest.current.page !== current ||
      !captured.isCurrent()

    try {
      const next = await fetchNewerHistoryPage(
        captured.storedId,
        current.boundaryRowId,
        captured.scope,
        controller.signal
      )

      if (isStale()) {
        return false
      }

      if (next.returned === 0) {
        setSelection({ lifetime: captured.lifetime, page: { ...current, newerAvailable: false } })

        return false
      }

      const merged = mergeNewerTranscriptPage(current.messages, next.messages)

      setSelection({
        lifetime: captured.lifetime,
        page: {
          ...current,
          messages: merged,
          newerAvailable: next.hasMore,
          endOffset: next.offset + next.returned,
          boundaryRowId: next.boundaryRowId ?? current.boundaryRowId
        }
      })

      return merged !== current.messages
    } catch {
      return false
    } finally {
      if (pending.current === controller) {
        pending.current = null
      }
    }
  }, [cancel])

  return { page, revealRow, returnToLatest, revealOlder, revealNewer }
}
