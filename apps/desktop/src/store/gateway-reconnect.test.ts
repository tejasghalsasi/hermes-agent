import { afterEach, describe, expect, it, vi } from 'vitest'

import type { HermesGateway } from '@/hermes'

import { $gatewayActivationEpoch } from './gateway-activation-epoch'
import {
  reconnectGateway,
  recoverRegisteredPrimaryGateway,
  registerGatewayReconnect,
  registerPrimaryGatewayRecovery
} from './gateway-reconnect'

const disposers: Array<() => void> = []

afterEach(() => {
  while (disposers.length > 0) {
    disposers.pop()?.()
  }

  $gatewayActivationEpoch.set(0)
})

function deferred() {
  let resolve!: () => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<void>((res, rej) => {
    resolve = res
    reject = rej
  })

  return { promise, resolve, reject }
}

describe('gateway reconnect controller', () => {
  it('coalesces repeated requests onto one active reconnect', async () => {
    let finish: (() => void) | undefined

    const handler = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>(resolve => {
            finish = resolve
          })
      )
      .mockResolvedValueOnce(undefined)

    disposers.push(registerGatewayReconnect(handler))

    const first = reconnectGateway()
    const second = reconnectGateway()

    expect(second).toBe(first)
    await Promise.resolve()
    expect(handler).toHaveBeenCalledTimes(1)

    finish?.()
    await first

    await reconnectGateway()
    expect(handler).toHaveBeenCalledTimes(2)
  })

  it('only lets the current registration remove itself', async () => {
    const stale = vi.fn()
    const current = vi.fn()
    const disposeStale = registerGatewayReconnect(stale)
    disposers.push(registerGatewayReconnect(current))

    disposeStale()
    await reconnectGateway()

    expect(stale).not.toHaveBeenCalled()
    expect(current).toHaveBeenCalledOnce()
  })

  it('rejects when the gateway boot owner is not mounted', async () => {
    await expect(reconnectGateway()).rejects.toThrow()
  })

  it('registers and disposes primary gateway recovery per gateway instance', async () => {
    const gatewayA = {} as HermesGateway
    const gatewayB = {} as HermesGateway
    const stale = vi.fn(async () => ({ gateway: null, reauthError: null }))
    const current = vi.fn(async () => ({ gateway: gatewayA, reauthError: null }))

    expect(recoverRegisteredPrimaryGateway(gatewayA)).toBeNull()

    const disposeStale = registerPrimaryGatewayRecovery(gatewayA, stale)
    const disposeCurrent = registerPrimaryGatewayRecovery(gatewayA, current)
    disposers.push(disposeCurrent)

    disposeStale()
    await expect(recoverRegisteredPrimaryGateway(gatewayA)).resolves.toEqual({
      gateway: gatewayA,
      reauthError: null
    })
    expect(stale).not.toHaveBeenCalled()
    expect(current).toHaveBeenCalledOnce()
    expect(recoverRegisteredPrimaryGateway(gatewayB)).toBeNull()

    disposeCurrent()
    expect(recoverRegisteredPrimaryGateway(gatewayA)).toBeNull()
  })
})

describe('gateway reconnect across an activation change', () => {
  it('dials the route selected after the change instead of joining the old dial', async () => {
    const calls: number[] = []
    const firstDial = deferred()

    disposers.push(
      registerGatewayReconnect(() => {
        calls.push($gatewayActivationEpoch.get())

        return calls.length === 1 ? firstDial.promise : undefined
      })
    )

    $gatewayActivationEpoch.set(1)
    const first = reconnectGateway()
    await Promise.resolve()
    await Promise.resolve()
    expect(calls).toEqual([1])

    $gatewayActivationEpoch.set(2)
    const second = reconnectGateway()

    firstDial.resolve()
    await Promise.all([first, second])
    expect(calls).toEqual([1, 2])
  })

  it('does not reject a request for the new route with the previous dial error', async () => {
    const calls: number[] = []
    const firstDial = deferred()

    disposers.push(
      registerGatewayReconnect(() => {
        calls.push($gatewayActivationEpoch.get())

        return calls.length === 1 ? firstDial.promise : undefined
      })
    )

    const first = reconnectGateway()
    await Promise.resolve()
    await Promise.resolve()

    $gatewayActivationEpoch.set(1)
    const second = reconnectGateway()
    firstDial.reject(new Error('old-route-dial-failed'))

    const [firstResult, secondResult] = await Promise.allSettled([first, second])
    expect(firstResult.status).toBe('rejected')
    expect(secondResult.status).toBe('fulfilled')
    expect(calls).toEqual([0, 1])
  })

  it('re-dials a forced reconnect when the route changed while the first dial was pending', async () => {
    const calls: number[] = []
    const firstDial = deferred()

    disposers.push(
      registerGatewayReconnect(() => {
        calls.push($gatewayActivationEpoch.get())

        return calls.length === 1 ? firstDial.promise : undefined
      })
    )

    const first = reconnectGateway({ forceRevalidate: true })
    await Promise.resolve()
    await Promise.resolve()

    $gatewayActivationEpoch.set(1)
    const second = reconnectGateway({ forceRevalidate: true })

    firstDial.resolve()
    await Promise.all([first, second])
    expect(calls).toEqual([0, 1])
  })

  it('dials a replacement handler once the previous route dial settles', async () => {
    const calls: string[] = []
    const firstDial = deferred()

    disposers.push(
      registerGatewayReconnect(() => {
        calls.push(`A${$gatewayActivationEpoch.get()}`)

        return calls.length === 1 ? firstDial.promise : undefined
      })
    )

    const first = reconnectGateway()
    await Promise.resolve()
    await Promise.resolve()

    $gatewayActivationEpoch.set(1)
    disposers.push(
      registerGatewayReconnect(() => {
        calls.push(`B${$gatewayActivationEpoch.get()}`)
      })
    )
    const second = reconnectGateway()

    firstDial.resolve()
    await Promise.all([first, second])
    expect(calls).toEqual(['A0', 'B1'])
  })

  it('rejects rather than joining a dial whose handler was unregistered', async () => {
    const firstDial = deferred()
    const dispose = registerGatewayReconnect(() => firstDial.promise)

    const first = reconnectGateway()
    await Promise.resolve()
    await Promise.resolve()

    dispose()
    const second = reconnectGateway()
    firstDial.resolve()

    await expect(first).resolves.toBeUndefined()
    await expect(second).rejects.toThrow('Gateway reconnect is unavailable')
  })
})
