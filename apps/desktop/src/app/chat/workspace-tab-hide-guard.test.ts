// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { $workspaceIsPage } from '@/app/routes'
import { group } from '@/components/pane-shell/tree/model'
import { tabStripVisibleForZone } from '@/components/pane-shell/tree/renderer/strip-visibility'
import { $hiddenTreePanes, $layoutTree, $narrowViewport, stripZoneNow } from '@/components/pane-shell/tree/store'
import { registry } from '@/contrib/registry'
import { $selectedStoredSessionId } from '@/store/session'
import { $shellChoice } from '@/store/shell-variant'

import { workspaceTabActions } from './session-tile'

let disposePanes: Array<() => void> = []

beforeEach(() => {
  disposePanes.push(
    registry.register({
      area: 'panes',
      id: 'workspace',
      title: 'Main chat',
      data: { placement: 'main', tabActions: undefined },
      render: () => null
    })
  )
  disposePanes.push(
    registry.register({
      area: 'panes',
      id: 'session-tile:s2',
      title: 'Trip plan',
      data: { placement: 'main' },
      render: () => null
    })
  )
  $layoutTree.set(null)
  $hiddenTreePanes.set(new Set())
  $narrowViewport.set(false)
  $workspaceIsPage.set(false)
  $shellChoice.set(null)
  $selectedStoredSessionId.set(null)
})

afterEach(() => {
  for (const dispose of disposePanes) dispose()
  disposePanes = []
  $layoutTree.set(null)
  $hiddenTreePanes.set(new Set())
  $narrowViewport.set(false)
  $workspaceIsPage.set(false)
  $shellChoice.set(null)
  $selectedStoredSessionId.set(null)
})

/** The main tab's shared factory (the phone picker/button menu); its element props carry the row. */
function workspaceTargetProps() {
  $selectedStoredSessionId.set('s1')
  const actions = workspaceTabActions()
  expect(actions).toBeTypeOf('function')
  const element = actions!({ onOpenChange: () => {}, open: true, trigger: null } as never) as {
    props?: { onHideTabBar?: () => void }
  }
  return element.props ?? {}
}

describe('workspace tab Hide tab bar guard', () => {
  it('omits the row in a Portal Engineer/stacked stripless conversation zone', () => {
    $shellChoice.set(true)
    $layoutTree.set({ ...group(['workspace', 'session-tile:s2'], { id: 'g', active: 'workspace', tabStrip: 'always' }) })

    expect(workspaceTargetProps().onHideTabBar).toBeUndefined()
  })

  it('omits the row on a Portal stripless single chat', () => {
    $shellChoice.set(true)
    $layoutTree.set({ ...group(['workspace'], { id: 'g', active: 'workspace', tabStrip: 'always' }) })

    expect(workspaceTargetProps().onHideTabBar).toBeUndefined()
  })

  it('omits the row in Classic when only the workspace pane is shown (hidden sibling)', () => {
    $shellChoice.set(false)
    $hiddenTreePanes.set(new Set(['session-tile:s2']))
    $layoutTree.set({ ...group(['workspace', 'session-tile:s2'], { id: 'g', active: 'workspace', tabStrip: 'always' }) })

    expect(workspaceTargetProps().onHideTabBar).toBeUndefined()
  })

  it('keeps the row in Classic with two shown chats and hides the strip when invoked', () => {
    $shellChoice.set(false)
    $layoutTree.set({ ...group(['workspace', 'session-tile:s2'], { id: 'g', active: 'workspace', tabStrip: 'always' }) })

    const onHideTabBar = workspaceTargetProps().onHideTabBar
    expect(onHideTabBar).toBeTypeOf('function')
    onHideTabBar?.()

    const groupNode = $layoutTree.get() as ReturnType<typeof group>
    expect(groupNode.tabStrip).toBe('never')
    expect(tabStripVisibleForZone(stripZoneNow(groupNode))).toBe(false)
  })
})
