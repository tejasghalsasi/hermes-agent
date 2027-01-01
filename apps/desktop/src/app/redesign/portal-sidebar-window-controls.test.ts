import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { expect, it } from 'vitest'

// The Chats sidebar head is the top bar of the headerless sessions zone (it has no
// [data-panel-header]), so the window-controls reserve the panel-header rules give never selects
// it. jsdom cannot resolve max() against the layout, so this reads the stylesheet rule text
// (#181423).
const css = readFileSync(resolve(process.cwd(), 'src/app/redesign/portal-shell.css'), 'utf8')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/\s+/g, ' ')

it('the Chats sidebar head reserves the window controls at the window end', () => {
  expect(css).toContain(
    ":root[data-shell='portal'] [data-tree-group][data-window-top][data-window-end] .portal-sidebar-head { " +
      'padding-inline-end: max(var(--portal-sidebar-head-end), var(--window-controls-right, 0px)); }'
  )
})

it('a sidebar the window controls reach into stops its actions the same way a panel header does', () => {
  expect(css).toContain(
    ":root[data-shell='portal'] [data-tree-group][data-window-controls-reach='part']:not([data-window-end]) " +
      '.portal-sidebar-head { padding-inline-end: max(var(--portal-sidebar-head-end), var(--zone-controls-reach)); }'
  )
})
