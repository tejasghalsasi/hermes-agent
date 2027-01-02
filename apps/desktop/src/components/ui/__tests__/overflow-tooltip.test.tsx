import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { OverflowTip } from '@/components/ui/tooltip'

const TITLE = 'A session title that is definitely wider than its row'

afterEach(cleanup)

function Harness({ hoverable, label }: { hoverable?: boolean; label?: string }) {
  return (
    <button data-testid="row">
      <OverflowTip hoverable={hoverable} label={label}>
        <span data-testid="title">{TITLE}</span>
      </OverflowTip>
    </button>
  )
}

/** jsdom has no layout; model the measured box directly. */
function measure(
  el: HTMLElement,
  box: { clientHeight?: number; clientWidth: number; scrollHeight?: number; scrollWidth: number }
) {
  Object.defineProperty(el, 'clientWidth', { configurable: true, value: box.clientWidth })
  Object.defineProperty(el, 'scrollWidth', { configurable: true, value: box.scrollWidth })
  Object.defineProperty(el, 'clientHeight', { configurable: true, value: box.clientHeight ?? 20 })
  Object.defineProperty(el, 'scrollHeight', { configurable: true, value: box.scrollHeight ?? 20 })
}

/** jsdom returns `false` for `:focus-visible` unconditionally, so each test
 *  states the focus ring Chromium would have painted. */
function stubFocusVisible(el: Element, visible: boolean) {
  const native = el.matches.bind(el)

  Object.defineProperty(el, 'matches', {
    configurable: true,
    value: (selector: string) => (selector === ':focus-visible' ? visible : native(selector))
  })
}

describe('OverflowTip keyboard focus', () => {
  it('opens immediately when a keyboard focus ring reaches the row', () => {
    render(<Harness label={TITLE} />)

    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    measure(title, { clientWidth: 120, scrollWidth: 420 })
    stubFocusVisible(row, true)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())

    expect(screen.getByRole('tooltip').textContent).toContain(TITLE)
  })

  it('stays closed on a programmatic focus that paints no focus ring', () => {
    render(<Harness label={TITLE} />)

    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    measure(title, { clientWidth: 120, scrollWidth: 420 })
    stubFocusVisible(row, false)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())

    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('still binds the row after the label arrives late', () => {
    const { rerender } = render(<Harness label={undefined} />)

    rerender(<Harness label={TITLE} />)

    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    measure(title, { clientWidth: 120, scrollWidth: 420 })
    stubFocusVisible(row, true)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())

    expect(screen.getByRole('tooltip').textContent).toContain(TITLE)
  })
})

describe('OverflowTip truncation on both axes', () => {
  it('opens when a vertical rail clips the title instead of its width', () => {
    render(<Harness label={TITLE} />)

    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    measure(title, { clientHeight: 20, clientWidth: 120, scrollHeight: 64, scrollWidth: 120 })
    stubFocusVisible(row, true)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())

    expect(screen.getByRole('tooltip').textContent).toContain(TITLE)
  })

  it('dismisses an open tip when the pointer leaves the document', () => {
    render(<Harness label={TITLE} />)

    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    measure(title, { clientWidth: 120, scrollWidth: 420 })
    stubFocusVisible(row, true)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())
    expect(screen.getByRole('tooltip')).toBeTruthy()

    act(() => void fireEvent.pointerLeave(window.document.documentElement))

    expect(screen.queryByRole('tooltip')).toBeNull()
  })
})

describe('OverflowTip dismissal', () => {
  /** Opens the tip the fast, deterministic way: keyboard focus on the row. */
  function openTip() {
    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    measure(title, { clientWidth: 120, scrollWidth: 420 })
    stubFocusVisible(row, true)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())
    expect(screen.getByRole('tooltip')).toBeTruthy()

    return title
  }

  it('closes on Escape', () => {
    render(<Harness label={TITLE} />)
    openTip()

    act(() => void fireEvent.keyDown(window.document.body, { code: 'Escape', key: 'Escape' }))

    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('closes when the pointer leaves a non-hoverable tab label', () => {
    render(<Harness hoverable={false} label={TITLE} />)

    const title = openTip()

    act(() => void fireEvent.pointerLeave(title))

    expect(screen.queryByRole('tooltip')).toBeNull()
  })
})

describe('OverflowTip sub-pixel ellipsis', () => {
  const nativeRangeRect = Range.prototype.getBoundingClientRect

  afterEach(() => {
    vi.restoreAllMocks()
    Range.prototype.getBoundingClientRect = nativeRangeRect
    document.documentElement.style.removeProperty('--browser-ui-scale')
  })

  /** A fitting chip reading "East": 10px per character, 8px padding each side,
   *  drawn at `scale`. The range is as wide as the text it actually selects. */
  function focusFittingChip({ scale, status }: { scale: number; status?: string }) {
    Range.prototype.getBoundingClientRect = function () {
      return { width: this.toString().length * 10 * scale } as DOMRect
    }

    document.documentElement.style.setProperty('--browser-ui-scale', String(scale))

    render(
      <button data-testid="row">
        <OverflowTip label="East">
          <span data-testid="title" style={{ paddingLeft: 8, paddingRight: 8, textOverflow: 'ellipsis' }}>
            East
            {status && <span style={{ position: 'absolute' }}>{status}</span>}
          </span>
        </OverflowTip>
      </button>
    )

    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    measure(title, { clientWidth: 56, scrollWidth: 56 })
    vi.spyOn(title, 'getBoundingClientRect').mockReturnValue({ width: 56 * scale } as DOMRect)
    stubFocusVisible(row, true)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())
  }

  it('ignores screen-reader text that sits outside the ellipsized line', () => {
    focusFittingChip({ scale: 1, status: 'Connected' })

    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('stays closed on a fitting chip under web app zoom', () => {
    focusFittingChip({ scale: 0.8 })

    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('opens for an ellipsized label clipped by less than the rounding slack', () => {
    render(<Harness label={TITLE} />)

    const title = screen.getByTestId('title')
    const row = screen.getByTestId('row')

    title.style.textOverflow = 'ellipsis'
    measure(title, { clientWidth: 184, scrollWidth: 186 })
    vi.spyOn(title, 'getBoundingClientRect').mockReturnValue({ width: 184 } as DOMRect)
    vi.spyOn(document, 'createRange').mockReturnValue({
      getBoundingClientRect: () => ({ width: 185.5 }),
      selectNodeContents: () => {}
    } as unknown as Range)
    stubFocusVisible(row, true)
    fireEvent.keyDown(title, { key: 'Tab' })

    act(() => row.focus())

    expect(screen.getByRole('tooltip').textContent).toContain(TITLE)
  })
})
