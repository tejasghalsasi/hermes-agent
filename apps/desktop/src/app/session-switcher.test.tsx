import { act, cleanup, render } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const setPlatform = (value: string) => Object.defineProperty(navigator, 'platform', { configurable: true, value })

let originalScrollIntoView: typeof Element.prototype.scrollIntoView | undefined

beforeEach(() => {
  vi.resetModules()
  localStorage.clear()
  originalScrollIntoView = Element.prototype.scrollIntoView
  Element.prototype.scrollIntoView = vi.fn()
})

afterEach(() => {
  cleanup()
  delete window.document.documentElement.dataset.hermesDesktopHost
  setPlatform('')
  localStorage.clear()

  if (originalScrollIntoView) {
    Element.prototype.scrollIntoView = originalScrollIntoView
  } else {
    Reflect.deleteProperty(Element.prototype, 'scrollIntoView')
  }
})

it('hides slot badges when session.slot bindings are unbound in a non-macOS browser tab and renders live combos when bound', async () => {
  setPlatform('Linux x86_64')
  window.document.documentElement.dataset.hermesDesktopHost = 'browser'

  const { $switcherIndex, $switcherOpen, $switcherSessions } = await import('@/store/session-switcher')
  const { setBinding } = await import('@/store/keybinds')
  const { SessionSwitcher } = await import('./session-switcher')

  $switcherSessions.set([{ id: 's1', title: 'Alpha chat' } as never, { id: 's2', title: 'Beta chat' } as never])
  $switcherIndex.set(0)
  $switcherOpen.set(true)

  render(
    <MemoryRouter>
      <SessionSwitcher />
    </MemoryRouter>
  )

  expect(window.document.body.textContent).toContain('Alpha chat')
  expect(window.document.body.textContent).not.toContain('⌃1')
  expect(window.document.body.textContent).not.toContain('Ctrl+1')

  act(() => setBinding('session.slot.1', ['alt+shift+1']))
  expect(window.document.body.textContent).toContain('Alt+Shift+1')
})

it('keeps macOS Control slot badges in a browser tab', async () => {
  setPlatform('MacIntel')
  window.document.documentElement.dataset.hermesDesktopHost = 'browser'

  const { $switcherIndex, $switcherOpen, $switcherSessions } = await import('@/store/session-switcher')
  const { SessionSwitcher } = await import('./session-switcher')

  $switcherSessions.set([{ id: 's1', title: 'Alpha chat' } as never])
  $switcherIndex.set(0)
  $switcherOpen.set(true)

  render(
    <MemoryRouter>
      <SessionSwitcher />
    </MemoryRouter>
  )

  expect(window.document.body.textContent).toContain('⌃1')
})

it('mounts only the rows around the highlighted session and keeps the list geometry', async () => {
  setPlatform('Linux x86_64')
  window.document.documentElement.dataset.hermesDesktopHost = 'browser'

  const { $switcherIndex, $switcherOpen, $switcherSessions } = await import('@/store/session-switcher')
  const { SessionSwitcher } = await import('./session-switcher')

  const sessions = Array.from({ length: 1000 }, (_, i) => ({ id: `s${i}`, title: `Chat ${i}` }))
  $switcherSessions.set(sessions as never)
  $switcherIndex.set(0)
  $switcherOpen.set(true)

  render(
    <MemoryRouter>
      <SessionSwitcher />
    </MemoryRouter>
  )

  expect(document.body.querySelectorAll('.row-hover')).toHaveLength(9)
  expect(document.body.textContent).toContain('Chat 0')
  expect(document.body.textContent).not.toContain('Chat 500')
  expect(document.body.querySelector('[data-switcher-spacer="top"]')).toBeNull()
  expect((document.body.querySelector('[data-switcher-spacer="bottom"]') as HTMLElement).style.height).toBe(
    `${(1000 - 9) * 23}px`
  )

  act(() => $switcherIndex.set(500))

  expect(document.body.querySelectorAll('.row-hover')).toHaveLength(17)
  expect(document.body.textContent).toContain('Chat 500')
  expect(document.body.textContent).not.toContain('Chat 0')
  expect((document.body.querySelector('[data-switcher-spacer="top"]') as HTMLElement).style.height).toBe(
    `${492 * 23}px`
  )
  expect((document.body.querySelector('[data-switcher-spacer="bottom"]') as HTMLElement).style.height).toBe(
    `${(1000 - 509) * 23}px`
  )
  expect(Element.prototype.scrollIntoView).toHaveBeenCalled()

  act(() => $switcherIndex.set(999))
  expect(document.body.querySelectorAll('.row-hover')).toHaveLength(9)
  expect(document.body.textContent).toContain('Chat 999')

  act(() => $switcherIndex.set(0))
  expect(document.body.textContent).toContain('Chat 0')
  expect(document.body.textContent).not.toContain('Chat 999')
})
