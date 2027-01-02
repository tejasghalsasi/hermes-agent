import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SourceView } from './preview-file'

const mocks = vi.hoisted(() => ({ highlightedLengths: [] as number[] }))

vi.mock('@/components/chat/shiki-highlighter', () => ({
  LazyShiki: ({ code }: { code: string }) => {
    mocks.highlightedLengths.push(code.length)

    return <pre data-shiki={code.length}>{code}</pre>
  },
  ViewportShiki: ({ code }: { code: string }) => <span>{code}</span>
}))

afterEach(() => {
  cleanup()
  mocks.highlightedLengths.length = 0
})

describe('SOURCE view long-line highlight budget', () => {
  it('renders a 650 KB single-line HTML chunk as plain text without invoking the highlighter', () => {
    const huge = `${'<script>const D='}${'x'.repeat(650_000)}</script>`
    const { container } = render(<SourceView filePath="/tmp/huge.html" language="html" text={huge} />)

    expect(mocks.highlightedLengths).toEqual([])
    expect(container.querySelector('[data-shiki]')).toBeNull()
    expect(container.querySelector('.preview-source-code pre.shiki code')?.textContent).toBe(huge)
  })

  it('still highlights a normal-sized source chunk', () => {
    const normal = '<div class="ok">hello</div>\n<p>two</p>'
    const { container } = render(<SourceView filePath="/tmp/normal.html" language="html" text={normal} />)

    expect(mocks.highlightedLengths).toEqual([normal.length])
    expect(container.querySelector(`[data-shiki="${normal.length}"]`)).not.toBeNull()
  })
})
