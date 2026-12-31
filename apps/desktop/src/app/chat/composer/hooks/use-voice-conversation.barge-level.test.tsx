// The strip's mic waveform reads levelStore, which only a listening take's recorder wrote. An
// interruption is captured by the barge-in monitor instead, so while the user talks over a reply
// the waveform stayed flat although the shared mic's meter was running (#181173).
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { endAudibleSpeech } from '@/lib/voice-audible-speech'
import { $autoSpeakReplies } from '@/store/voice-prefs'
import type { fakeSharedMic as FakeSharedMic } from '@/test/fake-shared-mic'

import type { MicRecording } from './use-mic-recorder'
import { useVoiceConversation } from './use-voice-conversation'

type Mic = ReturnType<typeof FakeSharedMic>

interface BargeHandlers {
  onSpeech: (duringPlayback: boolean) => void
  onUtterance: (audio: Blob | null) => void
}

const room = vi.hoisted(() => ({
  barge: [] as BargeHandlers[],
  levelStore: null as null | { get: () => number; set: (level: number) => void },
  mics: [] as Mic[]
}))

const mocks = vi.hoisted(() => ({
  playSpeechText: vi.fn(async (_text: string, _options: { onFirstAudio?: () => void }) => true)
}))

vi.mock('@/lib/voice-barge-in', () => ({
  monitorSpeechDuringPlayback: (handlers: BargeHandlers) => {
    room.barge.push(handlers)

    return vi.fn()
  }
}))
vi.mock('@/lib/voice-playback', () => ({
  markVoicePlaybackInterrupted: vi.fn(),
  playSpeechText: mocks.playSpeechText,
  startSpeechStream: vi.fn(async () => null),
  stopVoicePlayback: vi.fn(),
  takeVoicePlaybackInterrupted: vi.fn(() => false)
}))
vi.mock('@/lib/thinking-sound', () => ({ startThinkingSound: vi.fn(), stopThinkingSound: vi.fn() }))
vi.mock('@/store/notifications', () => ({ notify: vi.fn(), notifyError: vi.fn() }))
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: {
      notifications: {
        voice: {
          ackCode: 'Working on it.',
          ackDefault: 'One moment.',
          ackSteer: 'Got it.',
          ackWeb: 'Checking that now.',
          progressCode: 'Still on it, working through the details now.',
          progressCodeLater: 'Still working, putting it all together.',
          progressDefault: 'Still working on it.',
          progressDefaultLater: 'Still on it, this one takes a little while.',
          progressRead: 'Still researching, reading through the details now.',
          progressReadLater: 'Still reading, pulling out what matters.',
          progressSearch: 'Still researching, looking through sources now.',
          progressSearchLater: 'Still researching, comparing what I found.',
          couldNotReach: 'Sorry, I could not reach Hermes for that request.'
        }
      }
    }
  })
}))

const micHandle = {
  cancel: vi.fn(),
  start: vi.fn(async () => undefined),
  stop: vi.fn<() => Promise<MicRecording | null>>(async () => null)
}

vi.mock('./use-mic-recorder', async () => {
  const { atom } = await import('nanostores')
  const { fakeSharedMic } = await import('@/test/fake-shared-mic')
  room.levelStore ??= atom(0)

  return {
    openSharedMic: async () => {
      const shared = fakeSharedMic()
      room.mics.push(shared)

      return shared.mic
    },
    useMicRecorder: () => ({ handle: micHandle, levelStore: room.levelStore, recording: false })
  }
})

beforeEach(() => {
  $autoSpeakReplies.set(true)
  vi.clearAllMocks()
  mocks.playSpeechText.mockImplementation(async () => true)
  endAudibleSpeech()
  room.barge.length = 0
  room.mics.length = 0
  room.levelStore?.set(0)
})

afterEach(() => {
  $autoSpeakReplies.set(false)
  cleanup()
})

describe('chained Voice Chat: the waveform while the user talks over a reply', () => {
  it('follows the shared mic during the barge capture and clears when the capture ends', async () => {
    const heard = ['Find the top three stories on Hacker News.', 'Wait, tell me about the second one.']
    const onAside = vi.fn(async () => true)
    const onInterrupt = vi.fn()
    let markBusy: () => void = () => undefined
    const hook = renderHook(
      ({ busy }) =>
        useVoiceConversation({
          busy,
          consumePendingResponse: vi.fn(),
          enabled: true,
          onAside,
          onInterrupt,
          onSubmit: vi.fn(async () => markBusy()),
          onTranscribeAudio: async () => heard.shift() ?? '',
          pendingResponse: () => null
        }),
      { initialProps: { busy: false } }
    )
    markBusy = () => hook.rerender({ busy: true })

    await act(async () => {
      await hook.result.current.start()
    })
    await waitFor(() => expect(hook.result.current.status).toBe('listening'))
    micHandle.stop.mockResolvedValueOnce({ audio: new Blob(['q']), durationMs: 900, heardSpeech: true })
    await act(async () => {
      hook.result.current.stopTurn()
    })
    await waitFor(() => expect(room.barge).toHaveLength(1))
    expect(room.mics).toHaveLength(1)

    // The reply is being spoken; the user talks over it and the monitor confirms the interruption.
    await act(async () => {
      room.barge[0].onSpeech(false)
    })
    const level = room.levelStore
    expect(level).not.toBeNull()
    expect(level?.get()).toBe(0)

    // The shared mic's meter runs for the barge capture, but nothing published it to the strip.
    await act(async () => {
      room.mics[0].emitLevel(0.5, 0)
    })
    expect(level?.get()).toBe(0.5)

    // Going quiet ends the interruption: the capture lets go and the waveform returns to rest.
    await act(async () => {
      room.barge[0].onUtterance(new Blob(['a']))
    })
    expect(level?.get()).toBe(0)
  })
})
