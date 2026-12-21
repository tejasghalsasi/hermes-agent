import { Codecs, persistentAtom } from '@/lib/persisted'

import { recordFeatureToggle } from './desktop-metrics'

const KEY = 'hermes.desktop.intro-splash.v1'

/** Whether the wordmark + tagline splash renders on an empty chat. */
// `persistentAtom`: shared preference — a toggle in one window adopts live in every other open window.
export const $introSplash = persistentAtom(KEY, true, Codecs.bool)

export function setIntroSplash(on: boolean) {
  recordFeatureToggle('intro_splash', $introSplash.get(), on)
  $introSplash.set(on)
}
