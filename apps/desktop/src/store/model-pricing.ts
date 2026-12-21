import { Codecs, persistentAtom } from '@/lib/persisted'

const KEY = 'hermes.desktop.model-pricing.v1'

/** Whether the model picker shows per-model token prices. Off by default: most rows are noise until you're comparing cost. */
// `persistentAtom`: shared preference — a toggle in one window adopts live in every other open window.
export const $showModelPricing = persistentAtom(KEY, false, Codecs.bool)

export function setShowModelPricing(on: boolean) {
  $showModelPricing.set(on)
}
