import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createDeleteConfirm } from './deleteConfirm'

describe('deleteConfirm', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('arms one key at a time and reports only that key as armed', () => {
    const confirm = createDeleteConfirm()
    expect(confirm.isArmed('vc_a')).toBe(false)

    confirm.arm('vc_a')
    expect(confirm.isArmed('vc_a')).toBe(true)
    expect(confirm.isArmed('vc_b')).toBe(false)
    expect(confirm.armed.value).toBe('vc_a')

    // 点另一张卡的删除：确认态转移到新卡，旧卡不会保持待删。
    confirm.arm('vc_b')
    expect(confirm.isArmed('vc_a')).toBe(false)
    expect(confirm.isArmed('vc_b')).toBe(true)
  })

  it('cancels on demand (详情/切换/取消按钮), so a later single click can never delete', () => {
    const confirm = createDeleteConfirm()
    confirm.arm('vc_a')
    confirm.cancel()
    expect(confirm.isArmed('vc_a')).toBe(false)
    expect(confirm.armed.value).toBe('')
  })

  it('auto-cancels after the timeout instead of staying armed forever', () => {
    const confirm = createDeleteConfirm(6000)
    confirm.arm('vc_a')
    expect(confirm.isArmed('vc_a')).toBe(true)

    vi.advanceTimersByTime(5999)
    expect(confirm.isArmed('vc_a')).toBe(true)
    vi.advanceTimersByTime(1)
    expect(confirm.isArmed('vc_a')).toBe(false)
  })

  it('re-arming the same key restarts the timeout', () => {
    const confirm = createDeleteConfirm(6000)
    confirm.arm('vc_a')
    vi.advanceTimersByTime(5000)
    confirm.arm('vc_a')
    vi.advanceTimersByTime(5000)
    expect(confirm.isArmed('vc_a')).toBe(true)
    vi.advanceTimersByTime(1000)
    expect(confirm.isArmed('vc_a')).toBe(false)
  })

  it('ignores an empty key', () => {
    const confirm = createDeleteConfirm()
    confirm.arm('')
    expect(confirm.armed.value).toBe('')
    expect(confirm.isArmed('')).toBe(false)
  })
})
