import { describe, expect, it } from 'vitest'
import { formatDuration } from './format'

describe('formatDuration', () => {
  it('formats seconds as m:ss', () => {
    expect(formatDuration(2.4)).toBe('0:02')
    expect(formatDuration(61)).toBe('1:01')
    expect(formatDuration(125.9)).toBe('2:05')
  })

  it('renders an em dash for missing or unusable values', () => {
    // 2026-12 之前的历史条目没有 duration 字段：不猜、不请求后端，直接显示 —
    expect(formatDuration(undefined)).toBe('—')
    expect(formatDuration(null)).toBe('—')
    expect(formatDuration(0)).toBe('—')
    expect(formatDuration(-1)).toBe('—')
    expect(formatDuration(Number.NaN)).toBe('—')
  })
})
