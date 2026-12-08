import { getCurrentInstance, onScopeDispose, readonly, ref, type Ref } from 'vue'

/**
 * 两段式删除确认（「删除」→「确认删除 / 取消」）。
 *
 * 旧实现只是一个裸字符串：toast 告诉用户「取消就点别处或『详情』」，但代码里
 * 除了删除成功之外没有任何复位路径。于是确认态会一直挂着，用户以为已取消，
 * 之后某次单击「删除」就直接永久删掉整张声线卡。
 *
 * 这里的契约：只认同一个 key 的第二次确认；超时自动复位；调用方在展开详情、
 * 切换其它卡片、离开页面时显式 cancel，保证「确认删除」按钮不会一直留在界面上。
 */
export type DeleteConfirmController = {
  /** 当前处于「等待确认」的 key；空串 = 无。 */
  armed: Readonly<Ref<string>>
  isArmed: (key: string) => boolean
  /** 进入待确认状态（同一个 key 再次 arm 只是续期）。 */
  arm: (key: string) => void
  cancel: () => void
}

export function createDeleteConfirm(timeoutMs = 6000): DeleteConfirmController {
  const armed = ref('')
  let timer: number | undefined

  function clearTimer() {
    if (timer !== undefined) {
      window.clearTimeout(timer)
      timer = undefined
    }
  }

  function cancel() {
    clearTimer()
    armed.value = ''
  }

  function arm(key: string) {
    if (!key) return
    clearTimer()
    armed.value = key
    if (timeoutMs > 0) timer = window.setTimeout(cancel, timeoutMs)
  }

  return {
    armed: readonly(armed),
    isArmed: (key: string) => Boolean(key) && armed.value === key,
    arm,
    cancel,
  }
}

/** 组件作用域版本：卸载时自动复位，避免计时器在卸载后仍在跑。 */
export function useDeleteConfirm(timeoutMs = 6000): DeleteConfirmController {
  const controller = createDeleteConfirm(timeoutMs)
  if (getCurrentInstance()) onScopeDispose(controller.cancel)
  return controller
}
