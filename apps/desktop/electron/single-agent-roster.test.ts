import assert from 'node:assert/strict'

import { test } from 'vitest'

import { buildAgentRoster, parseRemoteProfileListing } from './connection-registry'
import { profileNamesFromApi } from './ssh-profile-inventory'

// #181369: a single-agent backend answers /api/profiles with exactly one named profile. That
// profile is the whole roster of the backend; a `default` row invented beside it is a phantom.
test('profileNamesFromApi: a sole named profile is the whole roster', () => {
  assert.deepEqual(profileNamesFromApi({ profiles: [{ name: 'stuart', display_name: 'Stuart' }] }), ['stuart'])
  assert.deepEqual(profileNamesFromApi({ profiles: [{ name: 'stuart' }, { name: 'stuart' }] }), ['stuart'])
})

test('profileNamesFromApi: empty, multi-profile and default-listing answers keep the default row', () => {
  assert.deepEqual(profileNamesFromApi({ profiles: [] }), ['default'])
  assert.deepEqual(profileNamesFromApi({}), ['default'])
  assert.deepEqual(profileNamesFromApi({ profiles: [{ name: 'stuart' }, { name: 'coder' }] }), [
    'default',
    'stuart',
    'coder'
  ])
  assert.deepEqual(profileNamesFromApi({ profiles: [{ name: 'default' }, { name: 'coder' }] }), [
    'default',
    'coder'
  ])
  assert.deepEqual(profileNamesFromApi({ profiles: [{ name: 'default' }] }), ['default'])
})

test('parseRemoteProfileListing: a one-name listing is a single-agent host', () => {
  assert.deepEqual(parseRemoteProfileListing('stuart\n'), ['stuart'])
  assert.deepEqual(parseRemoteProfileListing('stuart\nstuart\n'), ['stuart'])
  // A listing that names default is taken at its word.
  assert.deepEqual(parseRemoteProfileListing('default\nstuart\n'), ['default', 'stuart'])
  // Empty and multi-name listings still read as the default agent plus the named profiles.
  assert.deepEqual(parseRemoteProfileListing(''), ['default'])
  assert.deepEqual(parseRemoteProfileListing('\n.rollback\n'), ['default'])
  assert.deepEqual(parseRemoteProfileListing('bob\ndixie\n'), ['default', 'bob', 'dixie'])
})

test('buildAgentRoster: a sole-profile remote backend contributes one row, no phantom default', () => {
  const connection = { id: 'stuart', kind: 'remote' as const, label: 'Stuart', url: 'http://box:1' }
  const roster = buildAgentRoster([
    { connection, profiles: profileNamesFromApi({ profiles: [{ name: 'stuart', display_name: 'Stuart' }] }) }
  ])

  assert.deepEqual(
    roster.map(agent => ({ handle: agent.handle, profile: agent.profile })),
    [{ handle: 'stuart', profile: 'stuart' }]
  )
})
