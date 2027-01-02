import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { SendDiagnosticsHost } from '@/components/send-diagnostics-dialog'
import { en } from '@/i18n/en'
import { $gateway } from '@/store/gateway'
import { $sendDiagnostics } from '@/store/send-diagnostics'

import { RootErrorBoundary } from './error-boundary'

function Bomb({ box }: { box: { error: Error | null } }) {
  if (box.error) {
    throw box.error
  }

  return <div>recovered</div>
}

const originalGateway = $gateway.get()
const originalDesktop = window.hermesDesktop

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => undefined)
  $sendDiagnostics.set(null)
  $gateway.set(null)
})

afterEach(() => {
  cleanup()
  $sendDiagnostics.set(null)
  $gateway.set(originalGateway)
  Object.defineProperty(window, 'hermesDesktop', { configurable: true, value: originalDesktop })
  vi.restoreAllMocks()
})

it('opens Send diagnostics on the crash screen above --z-crash and uploads over HTTP without the gateway socket', async () => {
  const api = vi.fn().mockResolvedValue({
    ok: true,
    destination: 'nous',
    view_url: 'https://portal.nousresearch.com/diag/crash-1',
    upload_id: 'crash-1',
    expires_at: null,
    redacted: true
  })
  Object.defineProperty(window, 'hermesDesktop', {
    configurable: true,
    value: { api, getRecentLogs: async () => ({ lines: [], path: '/tmp/desktop.log' }), reportRendererError: vi.fn() }
  })
  const box = { error: new Error('render exploded') }

  render(
    <RootErrorBoundary>
      <Bomb box={box} />
      <SendDiagnosticsHost />
    </RootErrorBoundary>
  )

  fireEvent.click(screen.getByRole('button', { name: en.errors.sendDiagnostics }))

  expect(await screen.findByText(en.sendDiagnostics.title)).toBeTruthy()
  const content = screen.getByRole('dialog')
  const overlay = content.previousElementSibling!

  expect(content.className).toContain('crash-dialog-content')
  expect(overlay.className).toContain('crash-dialog-overlay')
  expect(api).not.toHaveBeenCalled()

  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: en.sendDiagnostics.upload }))
  })

  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      expect.objectContaining({
        path: '/api/ops/debug-share',
        method: 'POST',
        body: { nous_consent: true }
      })
    )
  )
  expect(await screen.findByText('https://portal.nousresearch.com/diag/crash-1')).toBeTruthy()
  expect($sendDiagnostics.get()?.phase).toBe('done')
})
