import { expect, it } from 'vitest'

import { isPermanentLocalGatewayEnsureError } from './local-gateway-ensure-failure'

const REFUSAL =
  'Error invoking remote method \'hermes:connection:for\': Error: Profile "default" runs through the made-up-plugin ' +
  "plugin, but this app has no connection to it. Hermes won't start it on this computer."

it('classifies the profiles_run_elsewhere local refusal as permanent across the IPC wrapper', () => {
  expect(isPermanentLocalGatewayEnsureError(REFUSAL)).toBe(true)
  expect(isPermanentLocalGatewayEnsureError(new Error(REFUSAL))).toBe(true)
})

it('keeps a genuinely transient plugin connection error retryable', () => {
  for (const transient of [
    new Error('Plugin made-up-plugin connection refused: ECONNREFUSED'),
    new Error('Error invoking remote method \'hermes:connection:for\': Error: Failed to connect to Hermes gateway'),
    new Error('Plugin made-up-plugin socket closed unexpectedly')
  ]) {
    expect(isPermanentLocalGatewayEnsureError(transient), transient.message).toBe(false)
  }
})
