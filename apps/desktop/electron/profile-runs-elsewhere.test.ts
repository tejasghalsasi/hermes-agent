// @vitest-environment node
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { afterEach, expect, it } from 'vitest'

import { assertProfileMayRunLocally, PROFILES_RUN_ELSEWHERE_DIR } from './profile-runs-elsewhere'

const roots: string[] = []

afterEach(() => {
  for (const root of roots.splice(0)) {
    fs.rmSync(root, { force: true, recursive: true })
  }
})

it('names the profile, plugin and local computer in the refusal text', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'hermes-elsewhere-'))
  roots.push(root)
  const dir = path.join(root, PROFILES_RUN_ELSEWHERE_DIR)
  fs.mkdirSync(dir)
  fs.writeFileSync(path.join(dir, 'default.json'), JSON.stringify({ plugin: 'made-up-plugin' }))

  expect(() => assertProfileMayRunLocally(root, 'default')).toThrow(
    'Profile "default" runs through the made-up-plugin plugin, but this app has no connection to it. Hermes won\'t start it on this computer.'
  )
})
