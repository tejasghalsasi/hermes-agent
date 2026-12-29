// @vitest-environment jsdom
import { AssistantRuntimeProvider, type ThreadMessage, useExternalStoreRuntime } from '@assistant-ui/react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { markActiveComposer } from '@/app/chat/composer/focus'
import { ComposerScopeProvider, MAIN_COMPOSER_SCOPE } from '@/app/chat/composer/scope'
import { en } from '@/i18n/en'
import { $displayTimestamps } from '@/store/display-timestamps'
import { $replyTargets, clearReplyTarget } from '@/store/reply-target'

import { stubThreadEnvironment, stubThreadViewportSize, userMessage } from '../test-utils'

import { Thread } from '.'

stubThreadEnvironment()
stubThreadViewportSize()

const SCOPE = { ...MAIN_COMPOSER_SCOPE, sessionKey: 'chat-1' }

function Harness() {
  const runtime = useExternalStoreRuntime<ThreadMessage>({
    messages: [userMessage('user-1', 'first question')],
    isRunning: false,
    onNew: async () => {}
  })

  return (
    <ComposerScopeProvider value={SCOPE}>
      <AssistantRuntimeProvider runtime={runtime}>
        <Thread onRestoreToMessage={vi.fn()} sessionKey="chat-1" />
      </AssistantRuntimeProvider>
    </ComposerScopeProvider>
  )
}

beforeEach(() => {
  $replyTargets.set({})
  $displayTimestamps.set(false)
  markActiveComposer('main')
  Element.prototype.scrollIntoView = vi.fn()
})

afterEach(() => {
  cleanup()
  clearReplyTarget('chat-1')
})

describe('user bubble action icons (#179083)', () => {
  it('draws Reply and Restore as distinct glyphs of equal size beside the hover time', async () => {
    render(<Harness />)

    const reply = await screen.findByRole('button', { name: en.assistant.thread.reply })
    const restore = screen.getByRole('button', { name: en.assistant.thread.restoreCheckpoint })
    const tail = reply.parentElement

    // One centred row holding the hover time and both buttons.
    expect(tail).toBe(restore.parentElement)
    expect(tail?.getAttribute('data-slot')).toBe('aui_user-bubble-tail')
    expect(tail?.className).toContain('items-center')
    expect(tail?.querySelector('time')).toBeTruthy()

    // Same box for both buttons so the icons and the time share one centre line.
    expect(reply.className).toContain('size-6')
    expect(reply.className).not.toContain('size-5')
    expect(restore.className).toContain('size-6')

    // Distinct glyphs: Reply keeps the curved reply arrow; Restore is no longer the arrow-like discard.
    const replyIcon = reply.querySelector('.codicon') as HTMLElement
    const restoreIcon = restore.querySelector('.codicon') as HTMLElement

    expect(replyIcon.classList.contains('codicon-reply')).toBe(true)
    expect(restoreIcon.classList.contains('codicon-debug-step-back')).toBe(true)
    expect(restoreIcon.classList.contains('codicon-discard')).toBe(false)
    expect(replyIcon.style.fontSize).toBe('0.875rem')
    expect(restoreIcon.style.fontSize).toBe(replyIcon.style.fontSize)
  })
})
