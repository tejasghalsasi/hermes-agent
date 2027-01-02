// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const gatewayMocks = vi.hoisted(() => {
  const instances: { close: ReturnType<typeof vi.fn>; connectionState: string }[] = []
  return { instances }
})

vi.mock('@/hermes', () => ({
  setApiRequestConnection: vi.fn(),
  HermesGateway: class {
    connectionState = 'closed'
    close = vi.fn(() => { this.connectionState = 'closed' })
    connect = async (): Promise<void> => { this.connectionState = 'open' }
    request = vi.fn(async () => ({}))
    onEvent = vi.fn(() => () => {})
    onState = vi.fn(() => () => {})
    constructor() { gatewayMocks.instances.push(this as never) }
  }
}))
vi.mock('@/store/session', () => ({ setConnection: vi.fn(), setGatewayState: vi.fn() }))
vi.mock('@/store/notify-baseline', () => ({ markNativeNotifyBaseline: vi.fn() }))
vi.mock('@/store/session-states', () => ({
  reconcileBusyStatesOnReconnect: vi.fn(),
  resetRouteOwnedTileRuntimeBindings: vi.fn(),
  resetTileRuntimeBindings: vi.fn()
}))

const { closeSecondaryGateways, configureGatewayRegistry, ensureGatewayForAgent, reconnectSecondaryGateways, setPrimaryGateway } =
  await import('./gateway')

const refusal = new Error(
  'Error invoking remote method \'hermes:connection:for\': Error: Profile "bot-a" runs through the made-up-plugin ' +
  "plugin, but this app has no connection to it. Hermes won't start it on this computer."
)

function descriptorFor(connectionId: string, profile: string) {
  return {
    authMode: 'token',
    baseUrl: `https://${connectionId}.invalid`,
    mode: 'remote',
    profile,
    token: 'fake-test-token',
    wsUrl: `wss://${connectionId}.invalid/api/ws?profile=${profile}`
  }
}

beforeEach(() => {
  configureGatewayRegistry({ onEvent: vi.fn() } as never)
  setPrimaryGateway({ connectionState: 'open' } as never, 'default')
})

afterEach(() => {
  closeSecondaryGateways()
  gatewayMocks.instances.length = 0
  vi.clearAllMocks()
  vi.useRealTimers()
  delete (window as unknown as { hermesDesktop?: unknown }).hermesDesktop
})

it('parks a profiles_run_elsewhere ensure refusal instead of redialing on the backoff loop', async () => {
  vi.useFakeTimers()
  const getConnectionFor = vi.fn().mockResolvedValueOnce(descriptorFor('homelab', 'bot-a')).mockRejectedValue(refusal)
  ;(window as unknown as { hermesDesktop: unknown }).hermesDesktop = { getConnectionFor }

  await ensureGatewayForAgent('homelab', 'bot-a')
  expect(gatewayMocks.instances).toHaveLength(1)
  const socket = gatewayMocks.instances[0] as unknown as { connectionState: string }
  socket.connectionState = 'closed'

  reconnectSecondaryGateways()
  await vi.advanceTimersByTimeAsync(0)
  for (let index = 0; index < 20; index += 1) {
    await vi.advanceTimersByTimeAsync(20_000)
  }

  // Initial dial + one refused redial; no backoff timer may keep spawning.
  expect(getConnectionFor.mock.calls.length).toBe(2)

  // An explicit open re-arms the parked scope.
  getConnectionFor.mockResolvedValue(descriptorFor('homelab', 'bot-a'))
  await ensureGatewayForAgent('homelab', 'bot-a')
  expect(getConnectionFor.mock.calls.length).toBe(3)
})
