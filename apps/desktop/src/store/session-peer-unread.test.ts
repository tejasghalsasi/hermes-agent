import { beforeEach, describe, expect, it, vi } from 'vitest'

const patch = vi.fn(async () => ({ ok: true }))
vi.mock('@/hermes', () => ({
  setApiRequestProfile: () => {},
  setSessionUnreadRemote: () => patch()
}))

class FakeBroadcastChannel {
  static instances: FakeBroadcastChannel[] = []
  static posted: Array<{ name: string; data: unknown }> = []
  private listeners = new Set<(event: MessageEvent) => void>()

  constructor(public name: string) {
    FakeBroadcastChannel.instances.push(this)
  }

  postMessage(data: unknown) {
    FakeBroadcastChannel.posted.push({ name: this.name, data })
    for (const peer of FakeBroadcastChannel.instances) {
      if (peer !== this) {
        peer.deliver(data)
      }
    }
  }

  deliver(data: unknown) {
    for (const listener of this.listeners) {
      listener({ data } as MessageEvent)
    }
  }

  addEventListener(type: string, listener: (event: MessageEvent) => void) {
    if (type === 'message') {
      this.listeners.add(listener)
    }
  }

  removeEventListener(type: string, listener: (event: MessageEvent) => void) {
    if (type === 'message') {
      this.listeners.delete(listener)
    }
  }

  close() {
    this.listeners.clear()
  }
}

type Row = Record<string, unknown>

const row = (id: string, extra: Row = {}): Row => ({
  id,
  connection_id: 'conn',
  profile: 'p1',
  unread: true,
  last_read_at: 100,
  message_count: 2,
  source: 'cli',
  started_at: 0,
  title: id,
  ...extra
})

beforeEach(() => {
  FakeBroadcastChannel.instances = []
  FakeBroadcastChannel.posted = []
  patch.mockClear()
  vi.stubGlobal('BroadcastChannel', FakeBroadcastChannel as never)
  vi.resetModules()
})

describe('Desktop peer unread sync on hermes:sessions', () => {
  it('markSessionUnread broadcasts exactly one typed unread message after the optimistic patch', async () => {
    const { $sessions } = await import('./session')
    const unread = await import('./session-unread-remote')
    await import('./session-sync')

    $sessions.set([row('s1')] as never)
    await unread.markSessionUnread('s1', false)

    expect($sessions.get()[0].unread).toBe(false)
    expect(patch).toHaveBeenCalledTimes(1)
    expect(FakeBroadcastChannel.posted).toHaveLength(1)
    expect(FakeBroadcastChannel.posted[0].name).toBe('hermes:sessions')
    expect(FakeBroadcastChannel.posted[0].data).toMatchObject({
      type: 'unread',
      owner: JSON.stringify(['conn', 'p1']),
      id: 's1',
      unread: false,
      lastReadAt: 100
    })
  })

  it('clearUnreadOnOpen emits through stampRead/markSessionUnread with no extra emit', async () => {
    const { $sessions } = await import('./session')
    const unread = await import('./session-unread-remote')
    await import('./session-sync')
    unread.$unreadWriteGuard.set(new Map())
    $sessions.set([row('s2', { last_read_at: 0, unread: true })] as never)

    await unread.clearUnreadOnOpen('s2')

    expect(patch).toHaveBeenCalledTimes(1)
    expect($sessions.get()[0].unread).toBe(false)
    expect(FakeBroadcastChannel.posted).toHaveLength(1)
    expect(FakeBroadcastChannel.posted[0].data).toMatchObject({
      type: 'unread',
      owner: JSON.stringify(['conn', 'p1']),
      id: 's2',
      unread: false
    })
    expect(typeof (FakeBroadcastChannel.posted[0].data as { lastReadAt?: number }).lastReadAt).toBe('number')
  })

  it('peer listener applies unread to all three slices with no PATCH and no full-list handler', async () => {
    const { $cronSessions, $messagingSessions, $sessions } = await import('./session')
    const unread = await import('./session-unread-remote')
    const sync = await import('./session-sync')

    const owner = JSON.stringify(['conn', 'p1'])
    $sessions.set([row('s3')] as never)
    $messagingSessions.set([row('s3')] as never)
    $cronSessions.set([row('s3')] as never)

    let legacyCalls = 0
    const offLegacy = sync.onSessionsChanged(() => {
      legacyCalls += 1
    })
    const onPeerUnread = (sync as unknown as { onPeerUnread?: (h: (message: unknown) => void) => () => void })
      .onPeerUnread
    const applyPeerUnread = (unread as unknown as { applyPeerUnread?: (message: unknown) => void }).applyPeerUnread
    expect(typeof onPeerUnread).toBe('function')
    expect(typeof applyPeerUnread).toBe('function')
    if (!onPeerUnread || !applyPeerUnread) {
      return
    }

    const offPeer = onPeerUnread(message => applyPeerUnread(message))
    expect(FakeBroadcastChannel.instances[0]).toBeDefined()
    FakeBroadcastChannel.instances[0].deliver({ type: 'unread', owner, id: 's3', unread: false, lastReadAt: 456 })

    expect(legacyCalls).toBe(0)
    expect(patch).not.toHaveBeenCalled()
    for (const store of [$sessions, $messagingSessions, $cronSessions]) {
      expect(store.get()[0]).toMatchObject({ id: 's3', unread: false, last_read_at: 456 })
    }

    // Legacy bare-1 pings still invoke onSessionsChanged.
    FakeBroadcastChannel.instances[0].deliver(1)
    expect(legacyCalls).toBe(1)
    offPeer()
    offLegacy()
  })

  it('broadcastSessionsChanged keeps posting the legacy bare 1 ping', async () => {
    const sync = await import('./session-sync')
    sync.broadcastSessionsChanged()
    expect(FakeBroadcastChannel.posted).toEqual([{ name: 'hermes:sessions', data: 1 }])
  })
})
