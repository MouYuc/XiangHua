import type { ShellBridgeApi } from './types'

/**
 * pywebview 桥等待逻辑——照抄旧向导页 boot() 的语义（spike S1 结论 §3.1）：
 *
 * - 每个文档独立注入桥，早期探针可能 false（~0.4s 内）——一切桥交互必须等
 *   `pywebviewready` 事件，或轮询到 window.pywebview.api 出现为止。
 * - 8 秒看门狗：超时给出可行动的提示文案，而不是无限静默等待。
 * - 桥上的任何调用结果必须 .catch 兜底显示（本文件提供 runBridgeTask）。
 */

export const BRIDGE_READY_EVENT = 'pywebviewready'

/** 桥轮询节奏（ms），与旧向导页一致。 */
export const BRIDGE_POLL_MS = 150
/** 看门狗阈值（秒）：正常应数秒内建桥。 */
export const BRIDGE_WATCHDOG_S = 8

export function watchdogText(elapsedSeconds: number): string {
  return (
    `正在连接壳…（已等 ${elapsedSeconds} 秒，正常应数秒内完成；` +
    '若一直如此请关闭程序重新打开，反复出现请把 app\\shell.log 发给开发者）'
  )
}

export type BridgeHandle = {
  /** 取消等待（组件卸载时调用）。 */
  stop: () => void
}

export function connectBridge(
  onReady: (api: ShellBridgeApi) => void,
  onWatchdog: (message: string | null) => void,
): BridgeHandle {
  const t0 = Date.now()
  let booted = false
  let stopped = false
  let timer: number | undefined

  const boot = (): void => {
    if (booted || stopped) return
    const api = window.pywebview?.api
    if (api) {
      booted = true
      onWatchdog(null)
      onReady(api)
      return
    }
    // 看门狗：正常应在数秒内建桥；超时给出可行动的提示而不是无限静默等待。
    const elapsed = Math.round((Date.now() - t0) / 1000)
    if (elapsed >= BRIDGE_WATCHDOG_S) onWatchdog(watchdogText(elapsed))
    timer = window.setTimeout(boot, BRIDGE_POLL_MS)
  }

  window.addEventListener(BRIDGE_READY_EVENT, boot)
  timer = window.setTimeout(boot, BRIDGE_POLL_MS)

  return {
    stop() {
      stopped = true
      window.removeEventListener(BRIDGE_READY_EVENT, boot)
      if (timer !== undefined) window.clearTimeout(timer)
    },
  }
}

/**
 * 桥调用兜底：pywebview 桥的 Promise 在异常时是 reject，直接调用不 catch
 * 就是静默失败——所有桥调用统一走这里，失败把错误交给 onBridgeError 显示。
 *
 * 注意 resolve 值：壳的 js_api 方法**失败时也 resolve** `{ok:false, error}`（只有
 * 真异常才 reject）。只处理 reject 等于把「进入像话/关闭窗口没反应」吞成静默
 * 死点击——所以这里连 resolve 的 ok===false 一起上报。
 */
export function runBridgeTask(task: Promise<unknown>, onBridgeError: (message: string) => void): void {
  Promise.resolve(task).then(
    (value: unknown) => {
      const result = value as { ok?: unknown; error?: unknown } | null | undefined
      if (result && typeof result === 'object' && result.ok === false) {
        const detail = typeof result.error === 'string' && result.error !== ''
          ? result.error
          : '桌面壳拒绝了该操作'
        onBridgeError(detail)
        return
      }
      onBridgeError('')
    },
    (error: unknown) => onBridgeError(error instanceof Error ? error.message : String(error)),
  )
}
