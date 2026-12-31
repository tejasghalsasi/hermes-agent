import { useStore } from '@nanostores/react'
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router'

import { sessionTitle } from '@/lib/chat-runtime'
import { formatCombo } from '@/lib/keybinds/combo'
import { cn } from '@/lib/utils'
import { $bindings, bindingsFor } from '@/store/keybinds'
import { $switcherIndex, $switcherOpen, $switcherSessions, closeSwitcher } from '@/store/session-switcher'

import { SessionStatusDot } from './chat/session-status-dot'
import { HUD_ITEM, HUD_POSITION, HUD_SURFACE, HUD_TEXT } from './floating-hud'
import { openSession } from './open-session'

// One row is `text-xs leading-tight` (15px) plus the HUD_ITEM `py-1` padding (8px).
// Only the rows around the highlighted entry are mounted: the viewport shows
// ~14 rows, so a list of hundreds of loaded sessions would otherwise mount a row
// and a SessionStatusDot per session on every open and every step.
const ROW_HEIGHT = 23
const OVERSCAN = 8

// Compact session-switcher HUD — keyboard-driven from `use-keybinds`, rows
// clickable via mousedown (Ctrl+click on macOS). No Dialog: Tab stays global.
export function SessionSwitcher() {
  const open = useStore($switcherOpen)
  const sessions = useStore($switcherSessions)
  const index = useStore($switcherIndex)
  const bindings = useStore($bindings)
  const navigate = useNavigate()

  const activeRef = useRef<HTMLDivElement>(null)
  const [center, setCenter] = useState(index)
  const pendingScroll = useRef(false)

  useEffect(() => {
    pendingScroll.current = true
    setCenter(index)
  }, [index, open])

  useEffect(() => {
    if (!pendingScroll.current) {
      return
    }
    if (!activeRef.current) {
      return
    }
    pendingScroll.current = false
    activeRef.current.scrollIntoView({ block: 'nearest' })
  })

  if (!open || sessions.length === 0) {
    return null
  }

  const count = sessions.length
  const anchor = Math.min(Math.max(center, 0), count - 1)
  const start = Math.max(0, anchor - OVERSCAN)
  const end = Math.min(count, anchor + OVERSCAN + 1)

  const pick = (sessionId: string) => {
    closeSwitcher()
    openSession(sessionId, navigate)
  }

  return createPortal(
    <>
      {/* Transparent click-catcher: click-away closes, but no dim/blur. */}
      <div
        className="fixed inset-0 z-(--z-switcher-backdrop)"
        data-modal-inert=""
        onMouseDown={e => {
          e.preventDefault()
          closeSwitcher()
        }}
      />
      <div
        className={cn(
          HUD_POSITION,
          HUD_SURFACE,
          'dt-portal-scrollbar z-(--z-switcher) max-h-[min(22rem,64vh)] w-[min(19rem,calc(100vw-2rem))] select-none overflow-y-auto p-1'
        )}
        data-modal-inert=""
        onScroll={e => {
          const el = e.currentTarget
          const row = Math.floor((el.scrollTop + el.clientHeight / 2) / ROW_HEIGHT)
          setCenter(Math.min(Math.max(row, 0), count - 1))
        }}
      >
        {start > 0 && (
          <div aria-hidden="true" data-switcher-spacer="top" style={{ height: start * ROW_HEIGHT }} />
        )}
        {sessions.slice(start, end).map((session, offset) => {
          const i = start + offset
          const selected = i === index
          const slotCombo = i < 9 ? bindingsFor(`session.slot.${i + 1}`, bindings)[0] : undefined

          return (
            <div
              className={cn(
                'row-hover flex items-center rounded leading-tight',
                HUD_ITEM,
                HUD_TEXT,
                selected ? 'bg-accent text-accent-foreground' : 'text-(--ui-text-secondary)'
              )}
              key={session.id}
              onMouseDown={e => {
                e.preventDefault()
                pick(session.id)
              }}
              ref={selected ? activeRef : undefined}
            >
              <SessionStatusDot className="shrink-0" session={session} storedSessionId={session.id} />
              <span className="min-w-0 flex-1 truncate">{sessionTitle(session)}</span>
              {slotCombo && (
                <span
                  className={cn(
                    'shrink-0 font-mono text-[0.625rem] tabular-nums',
                    selected ? 'text-accent-foreground/70' : 'text-(--ui-text-quaternary)'
                  )}
                >
                  {formatCombo(slotCombo)}
                </span>
              )}
            </div>
          )
        })}
        {end < count && (
          <div
            aria-hidden="true"
            data-switcher-spacer="bottom"
            style={{ height: (count - end) * ROW_HEIGHT }}
          />
        )}
      </div>
    </>,
    document.body
  )
}
