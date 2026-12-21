// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

// Settings → Appearance edits are shared preferences (`lib/ui-preferences/keys.ts`):
// an edit made in one window must land in every other open window live, not only
// in the window that wrote it. Every other renderer on the origin receives a
// `storage` event carrying the new value; each Appearance store has to adopt it
// and repaint what it drives.

const BUBBLE_KEY = 'hermes.desktop.user-bubble-transparency.v1'
const TEXT_SCALE_KEY = 'hermes.desktop.chat-text-scale.v1'

/** A sibling window wrote `key`: persist the value and deliver the `storage` event. */
function siblingWrite(key: string, value: string) {
  window.localStorage.setItem(key, value)
  window.dispatchEvent(new StorageEvent('storage', { key, newValue: value, oldValue: null }))
}

beforeEach(() => {
  vi.resetModules()
  window.localStorage.clear()
  document.documentElement.removeAttribute('style')
})

describe('Appearance settings follow another open window', () => {
  it('message bubble transparency adopts the level and repaints the bubble variable', async () => {
    const { $userBubbleTransparency } = await import('./user-bubble-transparency')

    siblingWrite(BUBBLE_KEY, '40')

    expect($userBubbleTransparency.get()).toBe(40)
    expect(document.documentElement.style.getPropertyValue('--user-bubble-keep')).toBe('60%')
    // Adoption is not a local edit: the sibling's stored value is left as written.
    expect(window.localStorage.getItem(BUBBLE_KEY)).toBe('40')
  })

  it('chat text size adopts the preset and repaints the scale variables', async () => {
    const { $chatTextScale } = await import('./chat-text-scale')

    siblingWrite(TEXT_SCALE_KEY, '150')

    expect($chatTextScale.get()).toBe(150)
    expect(document.documentElement.style.getPropertyValue('--chat-text-scale')).toBe('1.5')
    expect(window.localStorage.getItem(TEXT_SCALE_KEY)).toBe('150')
  })

  it('backdrop adopts the switch', async () => {
    const { $backdrop } = await import('./backdrop')

    siblingWrite('hermes.desktop.backdrop.v1', 'true')

    expect($backdrop.get()).toBe(true)
  })

  it('thread timeline adopts the switch', async () => {
    const { $hideThreadTimeline } = await import('./thread-timeline')

    siblingWrite('hermes.desktop.hideThreadTimeline', 'true')

    expect($hideThreadTimeline.get()).toBe(true)
  })

  it('reasoning collapse adopts the switch', async () => {
    const { $reasoningCollapsedByDefault } = await import('./reasoning-disclosure')

    siblingWrite('hermes.desktop.reasoning.collapsedByDefault', 'false')

    expect($reasoningCollapsedByDefault.get()).toBe(false)
  })

  it('tool view mode and code diffs adopt their switches', async () => {
    const { $hideCodeDiffs, $toolViewMode } = await import('./tool-view')

    siblingWrite('hermes.desktop.toolView.technical', 'true')
    siblingWrite('hermes.desktop.toolView.hideCodeDiffs', 'true')

    expect($toolViewMode.get()).toBe('technical')
    expect($hideCodeDiffs.get()).toBe(true)
  })

  it('composer pop-out gestures adopt the lock', async () => {
    const { $composerPopoutGesturesEnabled } = await import('./composer-popout')

    siblingWrite('hermes.desktop.composerPopout.gesturesEnabled', 'true')

    expect($composerPopoutGesturesEnabled.get()).toBe(true)
  })

  it('message reactions adopt the switch', async () => {
    const { $reactionsEnabled } = await import('./reactions-enabled')

    siblingWrite('hermes.desktop.reactions.v1', 'on')

    expect($reactionsEnabled.get()).toBe(true)
  })

  it('vibe hearts adopt the switch', async () => {
    const { $vibeHeartsEnabled } = await import('./vibe-hearts-enabled')

    siblingWrite('hermes.desktop.vibeHearts.v1', 'off')

    expect($vibeHeartsEnabled.get()).toBe(false)
  })

  it('model pricing adopts the switch', async () => {
    const { $showModelPricing } = await import('./model-pricing')

    siblingWrite('hermes.desktop.model-pricing.v1', 'true')

    expect($showModelPricing.get()).toBe(true)
  })

  it('intro splash adopts the switch', async () => {
    const { $introSplash } = await import('./intro-splash')

    siblingWrite('hermes.desktop.intro-splash.v1', 'false')

    expect($introSplash.get()).toBe(false)
  })

  it('a local bubble-transparency edit still persists and clears the variable at the default', async () => {
    const { $userBubbleTransparency, setUserBubbleTransparency } = await import('./user-bubble-transparency')

    setUserBubbleTransparency(60)

    expect($userBubbleTransparency.get()).toBe(60)
    expect(window.localStorage.getItem(BUBBLE_KEY)).toBe('60')
    expect(document.documentElement.style.getPropertyValue('--user-bubble-keep')).toBe('40%')

    setUserBubbleTransparency(0)

    expect(window.localStorage.getItem(BUBBLE_KEY)).toBeNull()
    expect(document.documentElement.style.getPropertyValue('--user-bubble-keep')).toBe('')
  })
})
