// @vitest-environment jsdom
import { afterEach, expect, it } from 'vitest'

import { registerFloatingComposer } from './floating-target'

const unregister: Array<() => void> = []

afterEach(() => {
  unregister.splice(0).forEach(dispose => dispose())
  document.body.innerHTML = ''
})

function mountChat() {
  const zone = document.createElement('div')
  zone.dataset.treeGroup = 'g1'
  zone.innerHTML = `<div data-chat-surface data-composer-surface-id="s1">
      <div data-testid="transcript-text">earlier reply text</div>
    </div>
    <div data-composer-owner="s1"><div data-slot="composer-rich-input" tabindex="-1"></div></div>`
  document.body.append(zone)
  unregister.push(registerFloatingComposer('s1', { groupId: 'g1', target: 'main' }))

  return {
    editor: zone.querySelector<HTMLElement>('[data-slot="composer-rich-input"]')!,
    text: zone.querySelector<HTMLElement>('[data-testid="transcript-text"]')!
  }
}

const press = (target: Element, type: 'pointerdown' | 'pointerup') =>
  target.dispatchEvent(new PointerEvent(type, { bubbles: true, button: 0, buttons: type === 'pointerdown' ? 1 : 0 }))

it('lets a click on the transcript text of the chat being typed in take focus out of the message box', () => {
  const chat = mountChat()
  chat.editor.focus()
  expect(document.activeElement).toBe(chat.editor)

  press(chat.text, 'pointerdown')
  // The browser's mousedown default moves focus off the non-focusable transcript text to body.
  chat.editor.blur()
  press(chat.text, 'pointerup')

  expect(document.activeElement).not.toBe(chat.editor)
})

it('still gives the chat the keyboard when clicking its transcript text from outside the message box', () => {
  const chat = mountChat()
  chat.editor.blur()

  press(chat.text, 'pointerdown')
  press(chat.text, 'pointerup')

  expect(document.activeElement).toBe(chat.editor)
})
