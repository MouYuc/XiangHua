/** 展示用格式化：只做"值 → 文案"，不碰业务判定。 */

import { formatClock } from './waveshape'

/**
 * 记录页「时长」列：秒 → `m:ss`，缺失/非法/非正数 → `—`。
 *
 * 旧历史条目没有 `duration` 字段（2026-12 起后端才落盘），这里不猜、不请求后端，
 * 直接给「—」；文件缺失与时长缺失是两件事，用 `exists` 单独表达。
 */
export function formatDuration(seconds: number | null | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return '—'
  return formatClock(seconds)
}
