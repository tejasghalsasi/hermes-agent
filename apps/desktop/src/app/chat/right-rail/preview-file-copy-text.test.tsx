import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { LocalFilePreview } from './preview-file'

vi.mock('@/components/chat/shiki-highlighter', () => ({
  LazyShiki: ({ code }: { code: string }) => <pre>{code}</pre>
}))

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const text = 'Subject: a note\n\nDear reader,\n'

// A file the agent just wrote, opened in the right rail: the header offers its text.
function renderFile({ truncated = false } = {}) {
  const path = '/workspace/note.txt'

  vi.stubGlobal('hermesDesktop', {
    gitRoot: async () => null,
    readFileText: async () => ({ binary: false, byteSize: text.length, path, text, truncated })
  })

  return render(
    <LocalFilePreview
      reloadKey={0}
      target={{ kind: 'file', label: 'note.txt', path, previewKind: 'text', source: path, url: `file://${path}` }}
    />
  )
}

it('offers Copy text in the header and copies the file text as it is', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })

  renderFile()

  fireEvent.click(await screen.findByRole('button', { name: 'Copy text' }))

  await waitFor(() => expect(writeText).toHaveBeenCalledWith(text))
  await screen.findByRole('button', { name: 'Copied' })
})

it('does not offer Copy text for a truncated read', async () => {
  renderFile({ truncated: true })

  await screen.findByText('Preview truncated at the size limit.')

  expect(screen.queryByRole('button', { name: 'Copy text' })).toBeNull()
})
