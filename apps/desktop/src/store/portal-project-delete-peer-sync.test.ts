// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type * as GatewayStore from '@/store/gateway'
import type * as ProjectsStore from '@/store/projects'

const requestGatewayForAgent = vi.fn().mockResolvedValue({ projects: [] })
const refreshProjects = vi.fn().mockResolvedValue(undefined)
const refreshProjectTree = vi.fn().mockResolvedValue(undefined)

vi.mock('@/store/gateway', async importOriginal => ({
  ...(await importOriginal<typeof GatewayStore>()),
  activeGatewayConnectionId: () => null,
  requestGatewayForAgent: (...args: unknown[]) => requestGatewayForAgent(...args)
}))
vi.mock('@/store/projects', async importOriginal => ({
  ...(await importOriginal<typeof ProjectsStore>()),
  refreshProjects: (...args: unknown[]) => refreshProjects(...args),
  refreshProjectTree: (...args: unknown[]) => refreshProjectTree(...args)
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

const owner = { connectionId: null as string | null, profile: 'default' }
const ownerKey = JSON.stringify([null, 'default'])

const seedStores = async () => {
  const portal = await import('./portal-projects')
  const trees = await import('./portal-project-trees')
  portal.$portalAgentProjects.set({
    [ownerKey]: {
      projects: [
        { createdAt: 1, id: 'p1', name: 'Project One' },
        { createdAt: 2, id: 'p2', name: 'Project Two' }
      ],
      sessionProject: { s1: 'p1', s2: 'p2' }
    }
  })
  portal.$portalProjectExpanded.set({ p1: true, p2: false })
  portal.$portalProjectSessions.set({
    [portal.portalProjectCacheKey(owner, 'p1')]: { loading: false, loaded: true } as never,
    [portal.portalProjectCacheKey(owner, 'p2')]: { loading: false, loaded: true } as never
  })
  trees.$portalProjectTrees.set({
    [ownerKey]: {
      p1: { node: { id: 'p1' } as never, hydrated: false },
      p2: { node: { id: 'p2' } as never, hydrated: false }
    }
  })
}

beforeEach(() => {
  window.localStorage.clear()
  FakeBroadcastChannel.instances = []
  FakeBroadcastChannel.posted = []
  requestGatewayForAgent.mockClear()
  refreshProjects.mockClear()
  refreshProjectTree.mockClear()
  vi.stubGlobal('BroadcastChannel', FakeBroadcastChannel as never)
  vi.resetModules()
})

describe('Desktop peer project deletion sync on hermes:sessions', () => {
  it('deletePortalProjectSynced broadcasts one typed project-deleted message after the local delete', async () => {
    await seedStores()
    const portal = await import('./portal-projects')
    const sync = await import('./portal-projects-sync')
    await import('./session-sync')

    sync.deletePortalProjectSynced(owner, { id: 'p1', agents: [], backend: true })
    await Promise.resolve()

    const entry = portal.agentPortalProjectsFor(portal.$portalAgentProjects.get(), owner)
    expect(entry.projects.map(project => project.id)).toEqual(['p2'])
    expect(entry.sessionProject).toEqual({ s2: 'p2' })
    expect(Object.hasOwn(portal.$portalProjectSessions.get(), portal.portalProjectCacheKey(owner, 'p1'))).toBe(false)
    expect(FakeBroadcastChannel.posted).toHaveLength(1)
    expect(FakeBroadcastChannel.posted[0]).toEqual({
      name: 'hermes:sessions',
      data: { owner: { connectionId: null, profile: 'default' }, projectId: 'p1', type: 'project-deleted' }
    })
  })

  it('peer listener drops the project from local stores with no RPC and no full-list refresh', async () => {
    await seedStores()
    const portal = await import('./portal-projects')
    const trees = await import('./portal-project-trees')
    const peerSync = await import('./portal-project-delete-peer')
    const sessionSync = await import('./session-sync')

    const channelSync = sessionSync as unknown as {
      onPeerProjectDeleted?: (handler: (message: unknown) => void) => () => void
    }
    const projectSync = peerSync as unknown as {
      applyPeerProjectDeleted?: (message: unknown) => void
    }
    expect(typeof channelSync.onPeerProjectDeleted).toBe('function')
    expect(typeof projectSync.applyPeerProjectDeleted).toBe('function')
    if (!channelSync.onPeerProjectDeleted || !projectSync.applyPeerProjectDeleted) {
      return
    }

    let legacyCalls = 0
    const offLegacy = sessionSync.onSessionsChanged(() => {
      legacyCalls += 1
    })
    const offProject = channelSync.onPeerProjectDeleted(message => projectSync.applyPeerProjectDeleted!(message))
    expect(FakeBroadcastChannel.instances[0]).toBeDefined()

    FakeBroadcastChannel.instances[0].deliver({
      owner: { connectionId: null, profile: 'default' },
      projectId: 'p1',
      type: 'project-deleted'
    })

    const entry = portal.agentPortalProjectsFor(portal.$portalAgentProjects.get(), owner)
    expect(entry.projects.map(project => project.id)).toEqual(['p2'])
    expect(entry.sessionProject).toEqual({ s2: 'p2' })
    expect(Object.hasOwn(portal.$portalProjectSessions.get(), portal.portalProjectCacheKey(owner, 'p1'))).toBe(false)
    expect(Object.hasOwn(trees.$portalProjectTrees.get()[ownerKey] ?? {}, 'p1')).toBe(false)
    expect(Object.hasOwn(trees.$portalProjectTrees.get()[ownerKey] ?? {}, 'p2')).toBe(true)
    expect(requestGatewayForAgent).not.toHaveBeenCalled()
    expect(refreshProjects).not.toHaveBeenCalled()
    expect(refreshProjectTree).not.toHaveBeenCalled()
    expect(legacyCalls).toBe(0)

    FakeBroadcastChannel.instances[0].deliver(1)
    expect(legacyCalls).toBe(1)
    offProject()
    offLegacy()
  })

  it('broadcastSessionsChanged still posts the legacy bare 1 ping', async () => {
    const sync = await import('./session-sync')
    sync.broadcastSessionsChanged()
    expect(FakeBroadcastChannel.posted).toEqual([{ name: 'hermes:sessions', data: 1 }])
  })
})
