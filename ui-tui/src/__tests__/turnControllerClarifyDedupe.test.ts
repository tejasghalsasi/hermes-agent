import { beforeEach, describe, expect, it } from 'vitest'

import { turnController } from '../app/turnController.js'
import { getTurnState, resetTurnState } from '../app/turnStore.js'
import { toolTrailLabel } from '../lib/text.js'

// Answering a clarify card persists its trail row when the answer is submitted; the
// tool.complete that arrives afterwards must not render the same call again (#121267).
describe('turnController.recordToolComplete — persisted clarify trail is not duplicated', () => {
  beforeEach(() => {
    resetTurnState()
    turnController.fullReset()
  })

  const trailTools = () => [
    ...getTurnState().streamPendingTools,
    ...getTurnState().streamSegments.flatMap(msg => msg.tools ?? [])
  ]

  it('drops the completion trail line for a label that was already persisted', () => {
    turnController.recordToolStart('clar-1', 'clarify', 'Which colour for zeta?')
    turnController.persistedToolLabels.add(toolTrailLabel('clarify'))
    turnController.recordToolComplete('clar-1', 'clarify', '', 0.5)

    expect(trailTools().some(line => line.includes('Clarify('))).toBe(false)
  })

  it('still renders the completion trail line when nothing was persisted for that label', () => {
    turnController.recordToolStart('clar-1', 'clarify', 'Which colour for zeta?')
    turnController.recordToolComplete('clar-1', 'clarify', '', 0.5)

    expect(trailTools().some(line => line.includes('Clarify('))).toBe(true)
  })
})
