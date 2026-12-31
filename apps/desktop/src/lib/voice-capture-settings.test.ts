import { describe, expect, it } from 'vitest'

import { formatVoiceCaptureSettings, readVoiceCaptureSettings } from './voice-capture-settings'

const streamOf = (getSettings?: () => MediaTrackSettings) =>
  ({ getAudioTracks: () => [getSettings ? { getSettings } : {}] }) as unknown as MediaStream

const NOTHING_REPORTED = {
  autoGainControl: null,
  echoCancellation: null,
  noiseSuppression: null,
  sampleRate: null
}

describe('voice capture settings', () => {
  it('reads the flags and the sample rate the track was granted', () => {
    const settings = readVoiceCaptureSettings(
      streamOf(() => ({
        autoGainControl: true,
        echoCancellation: false,
        noiseSuppression: true,
        sampleRate: 48_000
      }))
    )

    expect(settings).toEqual({
      autoGainControl: true,
      echoCancellation: false,
      noiseSuppression: true,
      sampleRate: 48_000
    })
    expect(formatVoiceCaptureSettings(settings)).toBe(
      'echoCancellation=false autoGainControl=true noiseSuppression=true sampleRate=48000'
    )
  })

  it('reports a field the track does not report as unknown, never as granted', () => {
    const settings = readVoiceCaptureSettings(streamOf(() => ({ echoCancellation: true })))

    expect(settings).toEqual({ ...NOTHING_REPORTED, echoCancellation: true })
    expect(formatVoiceCaptureSettings(settings)).toBe(
      'echoCancellation=true autoGainControl=unknown noiseSuppression=unknown sampleRate=unknown'
    )
  })

  it('reads nulls when the capture has no audio track, no getSettings, or getSettings throws', () => {
    expect(readVoiceCaptureSettings({ getAudioTracks: () => [] } as unknown as MediaStream)).toEqual(NOTHING_REPORTED)
    expect(readVoiceCaptureSettings(streamOf())).toEqual(NOTHING_REPORTED)
    expect(
      readVoiceCaptureSettings(
        streamOf(() => {
          throw new Error('not granted')
        })
      )
    ).toEqual(NOTHING_REPORTED)
  })
})
