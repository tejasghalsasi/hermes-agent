import { JsonRpcGatewayError } from '@hermes/shared'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { useChatConnectionStatus } from '@/app/chat/connection-status'
import { getLatestSessionMessages, type SessionInfo } from '@/hermes'
import {
  $gatewayState,
  $messages,
  $resumeExhaustedSessionId,
  $resumeFailedSessionId,
  _resetSessionOwnerHintsForTests,
  setActiveSessionId,
  setConnection,
  setGatewayState,
  setMessages,
  setResumeFailedSessionId,
  setSelectedStoredSessionId,
  setSessions
} from '@/store/session'

import { ResumeHarness } from './resume-test-harness'

vi.mock('@/hermes', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  deleteSession: vi.fn(),
  getSession: vi.fn(),
  getAllSessionMessages: vi.fn(),
  getLatestSessionMessages: vi.fn(),
  listAllProfileSessions: vi.fn(),
  setApiRequestProfile: vi.fn(),
  setSessionArchived: vi.fn()
}))

vi.mock('@/store/profile', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ensureGatewayAgent: vi.fn().mockResolvedValue(undefined),
  ensureGatewayProfile: vi.fn().mockResolvedValue(undefined)
}))

vi.mock('@/store/gateway', async importOriginal => {
  const original = await importOriginal<Record<string, unknown>>()

  return {
    ...original,
    activeGatewayConnectionId: vi.fn(original.activeGatewayConnectionId as () => null | string),
    requestGatewayForAgent: vi.fn(),
    requestGatewayForProfile: vi.fn(),
    retainGatewayForAgent: vi.fn(async () => () => undefined)
  }
})

function storedSession(overrides: Partial<SessionInfo> = {}): SessionInfo {
  return {
    ended_at: null,
    id: 'stored-1',
    input_tokens: 0,
    is_active: false,
    last_active: 1,
    message_count: 0,
    model: null,
    output_tokens: 0,
    preview: null,
    source: 'desktop',
    started_at: 1,
    title: 'stored',
    tool_call_count: 0,
    ...overrides
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  setActiveSessionId(null)
  setResumeFailedSessionId(null)
  setSelectedStoredSessionId(null)
  setConnection({ mode: 'local' } as never)
  $resumeExhaustedSessionId.set(null)
  setMessages([])
  setSessions([])
  _resetSessionOwnerHintsForTests({ storage: true })
})

afterEach(() => {
  cleanup()
  $resumeExhaustedSessionId.set(null)
  setMessages([])
  setSessions([])
  vi.restoreAllMocks()
})

it('keeps the real 4130 ResumeTooLarge reason for the reconnect banner instead of generic Retry copy', async () => {
  const tooLong = 'This session is too long to reload safely (20001 messages; limit 20000).'
  const previousGatewayState = $gatewayState.get()
  setGatewayState('open')
  setSessions([storedSession({ message_count: 20001 })])

  const requestGateway = vi.fn(async (method: string) => {
    if (method === 'session.resume') {
      throw new JsonRpcGatewayError(tooLong, { code: 4130 })
    }

    return {} as never
  })

  // Painted-history path after a dashboard restart: REST tail still paints, the resume RPC refuses.
  vi.mocked(getLatestSessionMessages).mockResolvedValue({
    messages: [
      { content: 'hello', role: 'user', timestamp: 1 },
      { content: 'hi there', role: 'assistant', timestamp: 2 }
    ],
    session_id: 'stored-1'
  } as never)

  let resume: ((storedSessionId: string, replaceRoute?: boolean) => Promise<unknown>) | null = null
  render(<ResumeHarness onReady={r => (resume = r)} requestGateway={requestGateway} />)
  await waitFor(() => expect(resume).not.toBeNull())
  await resume!('stored-1', true)
  expect($messages.get().length).toBeGreaterThan(0)
  expect($resumeFailedSessionId.get()).toBeNull()

  // use-route-resume/use-resume-reattach mark a terminal refusal exhausted without retrying.
  $resumeExhaustedSessionId.set('stored-1')

  function TooLongBanner() {
    const status = useChatConnectionStatus({
      connectionId: 'local',
      hasPaintedTranscript: true,
      isPrimary: true,
      onRetryResume: vi.fn(),
      ownerConnectionId: 'local',
      profile: 'default',
      resumeError: undefined,
      resumeId: 'stored-1'
    })

    return (
      <div data-terminal={String(status.resumeTerminal)} data-testid="too-long-banner">
        {status.banner}
      </div>
    )
  }

  try {
    render(<TooLongBanner />)
    const banner = screen.getByTestId('too-long-banner')
    expect(banner.textContent).toBe(tooLong)
    expect(banner.dataset.terminal).toBe('true')
  } finally {
    const sessionStore = await import('@/store/session')
    ;(sessionStore as { clearResumeFailure?: (id: string) => void }).clearResumeFailure?.('stored-1')
    setGatewayState(previousGatewayState)
  }
})
