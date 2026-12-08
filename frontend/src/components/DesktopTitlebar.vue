<script setup lang="ts">
/**
 * 壳内运行的桌面标题栏：仅当页面运行在像话桌面壳里（window.pywebview 存在）时
 * 由 App.vue 条件渲染。无边框窗的拖拽/最小化/关闭/边缘缩放都经桥走壳。
 * 浏览器直开（开发/远程访问）时不渲染——浏览器有自己的窗口框。
 */
import { onMounted, onUnmounted, ref } from 'vue'
import { installEdgeResize } from '@/bootstrap/edgeResize'

defineOptions({ name: 'DesktopTitlebar' })

const inShell = ref(false)
const error = ref('')
let edgeStop: (() => void) | null = null

function call(method: 'win_min' | 'win_close'): void {
  const api = (window as unknown as { pywebview?: { api?: Record<string, (p?: unknown) => Promise<unknown>> } }).pywebview?.api
  if (!api) return
  void api[method]().catch((e: unknown) => {
    error.value = e instanceof Error ? e.message : String(e)
  })
}

onMounted(() => {
  // 桥注入有先后（pywebviewready），轮询至多 3 秒决定是否渲染
  const started = Date.now()
  const timer = window.setInterval(() => {
    const api = (window as unknown as { pywebview?: { api?: unknown } }).pywebview?.api
    if (api) {
      inShell.value = true
      edgeStop = installEdgeResize(api as never)
      window.clearInterval(timer)
    } else if (Date.now() - started > 3000) {
      window.clearInterval(timer) // 非壳环境：静默不渲染
    }
  }, 150)
})

onUnmounted(() => {
  edgeStop?.()
})
</script>

<template>
  <div v-if="inShell" class="dsk-titlebar">
    <div class="pywebview-drag-region dsk-name">像话 XiangHua</div>
    <div class="dsk-btns">
      <button type="button" title="最小化" aria-label="最小化" @click="call('win_min')">─</button>
      <button type="button" title="关闭" aria-label="关闭（同时结束后端）" @click="call('win_close')">✕</button>
    </div>
    <span v-if="error" class="dsk-err">{{ error }}</span>
  </div>
</template>

<style scoped>
.dsk-titlebar {
  height: 32px;
  display: flex;
  align-items: center;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  flex: none;
}
.dsk-name {
  flex: 1;
  height: 100%;
  display: flex;
  align-items: center;
  padding: 0 14px;
  font-size: 12px;
  color: var(--text2);
}
.dsk-btns { display: flex; height: 100%; }
.dsk-btns button {
  border: none;
  border-left: 1px solid var(--border);
  background: var(--surface);
  color: var(--text3);
  width: 42px;
  height: 100%;
  cursor: pointer;
  font-size: 12px;
  line-height: 1;
}
.dsk-btns button:hover { color: var(--text); background: var(--surface2); }
.dsk-btns button[title*='关闭']:hover { background: var(--err); color: var(--on-primary); }
.dsk-err { font-size: 11px; color: var(--err); padding: 0 8px; }
</style>
