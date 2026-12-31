/**
 * What the main microphone capture was actually granted.
 *
 * `getUserMedia` takes its constraints as a request: a platform may ignore or
 * override one. On iOS Safari the echoCancellation a live call asks for has
 * been reported not to reach the session that plays the agent's voice, so the
 * phone's own playback comes back through the mic and is transcribed as the
 * user's words. The grant is the first fact that diagnostic needs: the live
 * call writes one `[voice-capture] …` warn line at start, the level
 * desktop.log keeps (electron/renderer-log.ts).
 */

export interface VoiceCaptureSettings {
  autoGainControl: boolean | null
  echoCancellation: boolean | null
  noiseSuppression: boolean | null
  sampleRate: number | null
}

/** getSettings() of the capture's first audio track. A field the track or the platform does not
 *  report reads null (browsers omit what they do not track), never a guess. */
export function readVoiceCaptureSettings(stream: MediaStream): VoiceCaptureSettings {
  let settings: MediaTrackSettings = {}

  try {
    settings = stream.getAudioTracks?.()[0]?.getSettings?.() ?? {}
  } catch {
    settings = {}
  }

  const flag = (value: unknown) => (typeof value === 'boolean' ? value : null)

  return {
    autoGainControl: flag(settings.autoGainControl),
    echoCancellation: flag(settings.echoCancellation),
    noiseSuppression: flag(settings.noiseSuppression),
    sampleRate: typeof settings.sampleRate === 'number' ? settings.sampleRate : null
  }
}

export function formatVoiceCaptureSettings(settings: VoiceCaptureSettings): string {
  const value = (v: boolean | null | number) => (v === null ? 'unknown' : String(v))

  return (
    `echoCancellation=${value(settings.echoCancellation)} ` +
    `autoGainControl=${value(settings.autoGainControl)} ` +
    `noiseSuppression=${value(settings.noiseSuppression)} ` +
    `sampleRate=${value(settings.sampleRate)}`
  )
}
