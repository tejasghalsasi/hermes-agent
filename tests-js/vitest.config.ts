import path from 'node:path'

import { defineConfig } from 'vitest/config'

import { workerSlotLimit } from '../scripts/vitest-worker-slots.mjs'

export default defineConfig(async () => ({
  resolve: {
    alias: {
      '@': path.resolve(__dirname, '../apps/desktop/src'),
      '@hermes/shared': path.resolve(__dirname, '../apps/shared/src')
    }
  },
  test: {
    maxWorkers: await workerSlotLimit(),
    environment: 'node',
    include: ['**/*.test.ts', '**/*.test.mjs'],
  },
}))
