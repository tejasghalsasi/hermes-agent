// A barge capture runs between the recorder's takes, so nothing else publishes the shared mic's
// meter to levelStore: the strip's waveform stayed flat while the user talked over a reply.
import type { WritableAtom } from 'nanostores'

import type { SharedMic } from '@/lib/voice-shared-mic'

/** Follow the shared mic's level for the strip while a barge capture runs; the returned stop clears it. */
export function tapBargeLevel(mic: SharedMic, levelStore: WritableAtom<number>): () => void {
  const off = mic.onLevel(level => {
    if (document.visibilityState === 'visible') {
      levelStore.set(level)
    }
  })

  return () => {
    off()
    levelStore.set(0)
  }
}
