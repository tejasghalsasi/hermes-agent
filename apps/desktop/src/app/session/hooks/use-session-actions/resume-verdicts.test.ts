import { describe, expect, it } from 'vitest'

import { busyChangedDuringResume, isSessionGoneError } from './resume-verdicts'

describe('busyChangedDuringResume (#70449 / #159809)', () => {
  it('distinguishes a new turn started mid-RPC from a stale pre-disconnect busy state', () => {
    // Stale pre-disconnect busy: baseline was already busy with the same turnStartedAt/turnLive.
    expect(
      busyChangedDuringResume(
        { busy: true, turnLive: true, turnStartedAt: 10_000 },
        { busy: true, turnLive: true, turnStartedAt: 10_000 }
      )
    ).toBe(false)

    // New turn started while RPC was in flight (baseline idle -> latest busy).
    expect(
      busyChangedDuringResume(
        { busy: true, turnLive: true, turnStartedAt: 20_000 },
        { busy: false, turnLive: false, turnStartedAt: null }
      )
    ).toBe(true)

    // New turn started while RPC was in flight (turnStartedAt advanced).
    expect(
      busyChangedDuringResume(
        { busy: true, turnLive: true, turnStartedAt: 20_000 },
        { busy: true, turnLive: true, turnStartedAt: 10_000 }
      )
    ).toBe(true)

    // Turn transitioned from pre-live to live while RPC was in flight.
    expect(
      busyChangedDuringResume(
        { busy: true, turnLive: true, turnStartedAt: 10_000 },
        { busy: true, turnLive: false, turnStartedAt: 10_000 }
      )
    ).toBe(true)

    // New turn started mid-RPC on top of a stale-busy state (same turnStartedAt, new streamTurnId/streamId).
    expect(
      busyChangedDuringResume(
        { busy: true, turnLive: true, turnStartedAt: 10_000, streamTurnId: 'turn-new', streamId: 's-new' },
        { busy: true, turnLive: true, turnStartedAt: 10_000, streamTurnId: 'turn-old', streamId: 's-old' }
      )
    ).toBe(true)
  })
})

describe('isSessionGoneError (#181254)', () => {
  it('does not read 404 out of an unrelated number in the message', () => {
    expect(isSessionGoneError(new Error('connect ECONNREFUSED 127.0.0.1:4040'))).toBe(false)
    expect(isSessionGoneError(new Error('timeout after 4041 ms'))).toBe(false)
    expect(isSessionGoneError(new Error('request for session abc404def timed out'))).toBe(false)
    expect(isSessionGoneError(new Error('timeout after 404 ms'))).toBe(false)
  })

  it('accepts a 404 the message names as the status', () => {
    expect(isSessionGoneError(new Error('HTTP 404: Not Found'))).toBe(true)
    expect(isSessionGoneError(new Error('404: {"error":"not found"}'))).toBe(true)
    expect(isSessionGoneError(new Error('404 Not Found'))).toBe(true)
    expect(isSessionGoneError(new Error("Error invoking remote method 'hermes:api': Error: 404: Not found"))).toBe(true)
    expect(isSessionGoneError(new Error('status 404'))).toBe(true)
    expect(isSessionGoneError(new Error('status code 404'))).toBe(true)
  })

  it('prefers a carried HTTP status over the message text', () => {
    expect(isSessionGoneError(Object.assign(new Error('failed'), { statusCode: 404 }))).toBe(true)
    expect(isSessionGoneError(Object.assign(new Error('failed'), { status: 404 }))).toBe(true)
    expect(isSessionGoneError(Object.assign(new Error('failed'), { response: { status: 404 } }))).toBe(true)
    expect(isSessionGoneError(Object.assign(new Error('connect ECONNREFUSED 127.0.0.1:4040'), { statusCode: 500 }))).toBe(false)
    expect(isSessionGoneError({ message: 'HTTP 404: Not Found' })).toBe(true)
  })
})
