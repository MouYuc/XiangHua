import type { ShellBridgeApi } from './types'

/**
 * 无边框窗口边缘缩放热区——从旧向导页 installEdgeResize() 整体移植：
 *
 * 右 / 下 / 右下角三条透明热区；拖动中节流提交（120ms 一次），
 * 松手再提交终值——避免 mousemove 每帧都灌进 JS 桥导致排队失效。
 * 最小尺寸 1024x700（与 shell create_window 的 min_size 一致）。
 */

export const EDGE_MIN_W = 1024
export const EDGE_MIN_H = 700
export const EDGE_THROTTLE_MS = 120

/** 热区 DOM 挂在 body 上（组件 scoped 样式够不着），用 bh- 前缀防碰撞。 */
export function installEdgeResize(api: ShellBridgeApi): () => void {
  const mk = (cls: string): HTMLDivElement => {
    const d = document.createElement('div')
    d.className = `bh-edge ${cls}`
    document.body.appendChild(d)
    return d
  }
  const zoneR = mk('bh-edge-r')
  const zoneB = mk('bh-edge-b')
  const zoneBr = mk('bh-edge-br')
  const zones = [zoneR, zoneB, zoneBr]

  let mode: 'r' | 'b' | 'br' | null = null
  let sx = 0
  let sy = 0
  let sw = 0
  let sh = 0
  let pendingW = 0
  let pendingH = 0
  let timer: number | null = null

  const flush = (): void => {
    if (pendingW && pendingH) {
      // 桥调用必须 .catch 兜底：缩放失败（窗已销毁等）不该打断拖拽。
      api.resize_to(pendingW, pendingH).catch(() => {})
    }
  }

  const onMouseDown = (e: MouseEvent): void => {
    const z = e.currentTarget
    if (!(z instanceof Element)) return
    mode = z.classList.contains('bh-edge-br') ? 'br' : z.classList.contains('bh-edge-r') ? 'r' : 'b'
    sx = e.screenX
    sy = e.screenY
    sw = document.documentElement.clientWidth
    sh = document.documentElement.clientHeight
    pendingW = sw
    pendingH = sh
    e.preventDefault()
    e.stopPropagation()
  }

  const onMouseMove = (e: MouseEvent): void => {
    if (!mode) return
    const dw = mode === 'b' ? 0 : e.screenX - sx
    const dh = mode === 'r' ? 0 : e.screenY - sy
    pendingW = Math.max(EDGE_MIN_W, sw + dw)
    pendingH = Math.max(EDGE_MIN_H, sh + dh)
    if (timer === null) {
      flush()
      timer = window.setInterval(flush, EDGE_THROTTLE_MS)
    }
  }

  const onMouseUp = (): void => {
    if (!mode) return
    mode = null
    if (timer !== null) {
      window.clearInterval(timer)
      timer = null
    }
    flush()
  }

  for (const z of zones) z.addEventListener('mousedown', onMouseDown)
  window.addEventListener('mousemove', onMouseMove)
  window.addEventListener('mouseup', onMouseUp)

  return () => {
    if (timer !== null) window.clearInterval(timer)
    for (const z of zones) z.removeEventListener('mousedown', onMouseDown)
    window.removeEventListener('mousemove', onMouseMove)
    window.removeEventListener('mouseup', onMouseUp)
    for (const z of zones) z.remove()
  }
}
