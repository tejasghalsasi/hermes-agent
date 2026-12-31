import { describe, expect, it } from 'vitest'

import { preprocessMarkdown } from './markdown-preprocess'

// #181046: every `$` outside inline code asked the span list whether it sat
// inside a code span by rescanning from the first span. A reply of inline-code
// names with prices, still below the 200,000-character cutoff, went
// quadratic: 16,000 rows took about 1.5 s here and 128M span comparisons for
// 8,000. The same rows now finish in tens of milliseconds. The budget is
// loose on purpose; the old cost misses it by more than three times.
describe('preprocessMarkdown with inline code beside prices', () => {
  it('escapes prices outside code spans in linear time', () => {
    const rows = '`sku` $5\n'
    const text = rows.repeat(16000)

    const started = performance.now()
    const output = preprocessMarkdown(text)
    const elapsed = performance.now() - started

    expect(output).toBe('`sku` \\$5\n'.repeat(16000))
    expect(elapsed).toBeLessThan(400)
  })
})
