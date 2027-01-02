/** Manage members offers a Bot on a saved Machine not yet in the room, and seats it on Save. */

import type * as HermesSdk from '@hermes/plugin-sdk'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { PEER_HOME, peerRosterRow } from './canonical-group-contract-test-utils'
import { CanonicalGroupMemberEditor } from './canonical-group-member-editor'
import type { CanonicalRoom } from './canonical-groups'
import { $lastRoster } from './data'
import { translateBots } from './i18n-test-helper'

const { request } = vi.hoisted(() => ({ request: vi.fn() }))

vi.mock('@hermes/plugin-sdk', async importOriginal => {
  const sdk = await importOriginal<typeof HermesSdk>()
  const { en } = await import('@/i18n/en')

  return {
    ...sdk,
    host: { ...sdk.host, requestProfile: request },
    useI18n: () => ({ locale: 'en', t: en }),
    usePluginI18n: () => translateBots
  }
})

const binding = { connectionId: 'local', profile: 'default', roomId: 'team' }
const HOME = {
  ...PEER_HOME,
  seatable_profiles: ['default', 'alpha'],
  methods: [...PEER_HOME.methods, 'groups.peer.reachable', 'groups.peer.seat']
}
const DIGEST = 'c'.repeat(64)
const remote = peerRosterRow('mini', 'Mac Mini', 'boss')

const room = {
  room_id: 'team', name: 'Team', revision: 1, latest_seq: 0,
  authority_gateway_id: 'install:a18b0000000000000000000000000000', authority_epoch: 1,
  members: [
    { member_id: 'default', profile: 'default', handle: 'hermes', target: { kind: 'local', profile: 'default' } },
    { member_id: 'alpha', profile: 'alpha', handle: 'alpha', target: { kind: 'local', profile: 'alpha' } }
  ]
} as unknown as CanonicalRoom

beforeEach(() => {
  request.mockReset().mockImplementation(async (route, method, params) => {
    const connection = route?.connectionId ?? 'local'

    if (connection === 'local' && method === 'groups.capabilities') {return HOME}
    if (connection === 'local' && method === 'groups.peer.reachable') {
      return { mini: { ready: true, installation_id: 'install:3f2a0000000000000000000000000000', catalogs: { boss: { catalog_digest: DIGEST } } } }
    }
    if (connection === 'local' && method === 'groups.members.update') {
      return { room: { ...room, revision: 2, members: params.members } }
    }
    if (connection === 'local' && method === 'groups.peer.seat') {return { registered: true }}
    throw new Error(`Unexpected RPC: ${connection} ${method}`)
  })
  $lastRoster.set([])
})
afterEach(() => {
  cleanup()
  $lastRoster.set([])
})

it('offers and seats a Bot on a saved Machine that is not in the room yet', async () => {
  $lastRoster.set([{ name: 'default', connectionId: 'local' }, { name: 'alpha', connectionId: 'local' }, remote])
  render(<CanonicalGroupMemberEditor binding={binding} onClose={vi.fn()} onSaved={async () => undefined} room={room} />)

  const boss = await screen.findByRole('checkbox', { name: /Boss.*@boss|Boss/ })
  expect(boss).toBeTruthy()

  const search = screen.queryByRole('searchbox') ?? screen.getAllByRole('textbox')[0]
  fireEvent.change(search, { target: { value: 'boss' } })
  expect(screen.getByRole('checkbox', { name: /Boss/ })).toBeTruthy()
  fireEvent.click(screen.getByRole('checkbox', { name: /Boss/ }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Save members' })) })

  await waitFor(() => expect(request.mock.calls.some(call => call[1] === 'groups.members.update')).toBe(true))
  const update = request.mock.calls.find(call => call[1] === 'groups.members.update')![2]
  expect(update.members).toEqual(expect.arrayContaining([
    expect.objectContaining({ member_id: 'boss', profile: 'boss', handle: 'boss', target: expect.objectContaining({ kind: 'peer', profile: 'boss', capability_digest: DIGEST }) })
  ]))
  await waitFor(() => expect(request.mock.calls.some(call => call[1] === 'groups.peer.seat')).toBe(true))
  expect(request.mock.calls.find(call => call[1] === 'groups.peer.seat')![2]).toMatchObject({ connection_id: 'mini', member_id: 'boss' })
})
