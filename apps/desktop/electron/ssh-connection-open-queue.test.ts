import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'

import { test } from 'vitest'

import { SshConnection } from './ssh-connection'
import { createControlMasterHolders } from './ssh-control-master-holders'

// A fake child process that emits a scripted result on next tick.
function fakeChild({ code = 0, stdout = '', stderr = '' }: any = {}) {
  const child: any = new EventEmitter()
  child.stdout = new EventEmitter()
  child.stderr = new EventEmitter()
  child.kill = () => {}

  process.nextTick(() => {
    if (stdout) {
      child.stdout.emit('data', Buffer.from(stdout))
    }

    if (stderr) {
      child.stderr.emit('data', Buffer.from(stderr))
    }

    child.emit('close', code, null)
  })

  return child
}

function scriptedSpawn(scripts) {
  const calls: any[] = []
  let i = 0

  const fn: any = (_cmd, args) => {
    calls.push(args)
    const script = typeof scripts === 'function' ? scripts(args, i) : scripts[Math.min(i, scripts.length - 1)]
    i += 1

    return fakeChild(script || {})
  }

  fn.calls = calls

  return fn
}

test('concurrent open() on one ControlPath dials a single master', async () => {
  // Two connections for the same scope/host hash to one ControlPath. Opened
  // together, each used to see "not alive" and spawn its own `ssh -M -N -f`.
  // The loser of the ControlSocket race stays connected with no socket and no
  // ControlPersist timer, holding an sshd session on the remote until reboot.
  let masterUp = false
  let masters = 0

  const spawnFn = scriptedSpawn(args => {
    if (args.includes('check')) {
      return masterUp ? { code: 0 } : { code: 255, stderr: 'no control path' }
    }

    if (args.includes('-M')) {
      masters += 1
      masterUp = true
    }

    return { code: 0 }
  })

  const opts = { spawnFn, mux: true, controlDir: '/tmp/d', controlMasterHolders: createControlMasterHolders() }
  const first = new SshConnection({ host: 'box', user: 'me' }, opts)
  const second = new SshConnection({ host: 'box', user: 'me' }, opts)
  assert.equal(first.controlPath, second.controlPath)

  await Promise.all([first.open(), second.open()])
  assert.equal(masters, 1, 'the second opener attaches to the master the first one dialed')
})

test('a failed open() does not block the next opener of the same ControlPath', async () => {
  let attempt = 0

  const spawnFn = scriptedSpawn(args => {
    if (args.includes('check')) {
      return { code: 255, stderr: 'no control path' }
    }

    attempt += 1

    return attempt === 1 ? { code: 255, stderr: 'Connection refused' } : { code: 0 }
  })

  const opts = { spawnFn, mux: true, controlDir: '/tmp/d', controlMasterHolders: createControlMasterHolders() }
  const first = new SshConnection({ host: 'box', user: 'me' }, opts)
  const second = new SshConnection({ host: 'box', user: 'me' }, opts)
  const results = await Promise.allSettled([first.open(), second.open()])

  assert.deepEqual(
    results.map(r => r.status),
    ['rejected', 'fulfilled']
  )
})

test('distinct ControlPaths dial their masters at the same time', async () => {
  // The open queue is per ControlPath: two hosts must not wait on each other.
  const mastersStarted: string[] = []
  let releaseMasters: () => void = () => {}
  const bothDialing = new Promise<void>(resolve => {
    releaseMasters = resolve
  })

  const spawnFn: any = (_cmd: string, args: string[]) => {
    if (args.includes('check')) {
      return fakeChild({ code: 255, stderr: 'no control path' })
    }

    if (args.includes('-M')) {
      mastersStarted.push(args.join(' '))

      if (mastersStarted.length === 2) {
        releaseMasters()
      }

      const child: any = new EventEmitter()
      child.stdout = new EventEmitter()
      child.stderr = new EventEmitter()
      child.kill = () => {}
      void bothDialing.then(() => process.nextTick(() => child.emit('close', 0, null)))

      return child
    }

    return fakeChild({ code: 0 })
  }

  const opts = {
    spawnFn,
    mux: true,
    controlDir: '/tmp/d',
    connectTimeoutMs: 400,
    controlMasterHolders: createControlMasterHolders()
  }
  const a = new SshConnection({ host: 'box-a', user: 'me' }, opts)
  const b = new SshConnection({ host: 'box-b', user: 'me' }, opts)
  assert.notEqual(a.controlPath, b.controlPath)

  await Promise.all([a.open(), b.open()])
  assert.equal(mastersStarted.length, 2, 'a queue for one ControlPath must not serialize other ControlPaths')
})

test('an open() aborted while queued rejects without dialing its own master', async () => {
  let masters = 0
  const firstMaster: any = new EventEmitter()
  firstMaster.stdout = new EventEmitter()
  firstMaster.stderr = new EventEmitter()
  firstMaster.kill = () => {}

  const spawnFn: any = (_cmd: string, args: string[]) => {
    if (args.includes('check')) {
      return fakeChild({ code: 255, stderr: 'no control path' })
    }

    if (args.includes('-M')) {
      masters += 1

      return firstMaster
    }

    return fakeChild({ code: 0 })
  }

  const opts = { spawnFn, mux: true, controlDir: '/tmp/d', controlMasterHolders: createControlMasterHolders() }
  const first = new SshConnection({ host: 'box', user: 'me' }, opts)
  const second = new SshConnection({ host: 'box', user: 'me' }, opts)
  assert.equal(first.controlPath, second.controlPath)

  const controller = new AbortController()
  const openingFirst = first.open()
  const openingSecond = second.open({ signal: controller.signal })

  // The first opener is dialing its master; the second is waiting behind it in
  // the queue when the caller aborts.
  await new Promise(resolve => setTimeout(resolve, 10))
  controller.abort()
  firstMaster.emit('close', 0, null)

  await openingFirst
  await assert.rejects(openingSecond, (error: any) => error.kind === 'superseded')
  assert.equal(masters, 1, 'an aborted queued opener never dials a second master')
})
