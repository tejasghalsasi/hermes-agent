import { act, cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SourceView } from './preview-file'

const mocks = vi.hoisted(() => ({ calls: [] as number[] }))

vi.mock('@/components/chat/shiki-highlighter', () => ({
  LazyShiki: ({ code }: { code: string }) => <pre>{code}</pre>,
  ViewportShiki: ({ code }: { code: string }) => <span>{code}</span>
}))

vi.mock('@/components/chat/highlight-engine', () => ({
  highlightDualTokens: (code: string) => {
    mocks.calls.push(code.length)

    return { fg: '#fff', bg: '#000', tokens: [] }
  }
}))

afterEach(() => {
  cleanup()
  mocks.calls.length = 0
})

describe('Wrapped SOURCE long-line highlight budget', () => {
  it('does not tokenize a prose/text chunk over the highlight budget', async () => {
    const huge = 'x'.repeat(650_000)
    const { container } = render(<SourceView filePath="/tmp/note.txt" language="text" text={huge} />)

    await act(() => new Promise(resolve => setTimeout(resolve, 50)))

    expect(mocks.calls).toEqual([])
    expect(container.textContent).toContain('x'.repeat(100))
  })
})
