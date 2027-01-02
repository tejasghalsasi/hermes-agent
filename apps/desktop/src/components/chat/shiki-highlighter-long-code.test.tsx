import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ blocks: 0 }))

vi.mock('./shiki-block', () => ({
  default: () => {
    mocks.blocks += 1

    return <div data-testid="shiki-container" />
  }
}))

import { LazyShiki } from './shiki-highlighter'

afterEach(cleanup)

describe('LazyShiki highlight budget', () => {
  it('never mounts the lazy highlighter for over-budget code', async () => {
    const huge = 'a'.repeat(150_001)
    const { container } = render(<LazyShiki code={huge} language="html" />)

    await act(() => new Promise(resolve => setTimeout(resolve, 150)))

    expect(mocks.blocks).toBe(0)
    expect(screen.queryByTestId('shiki-container')).toBeNull()
    expect(container.querySelector('.rs-root pre.shiki code')?.textContent).toBe(huge)
  })
})
