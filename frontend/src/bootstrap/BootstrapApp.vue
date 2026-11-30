<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import type { AssetStatus, BootstrapStatus, ShellBridgeApi } from './types'
import { downloadAsset, enterBackend, fetchStatus, installDeps } from './api'
import { connectBridge, runBridgeTask, type BridgeHandle } from './bridge'
import { installEdgeResize } from './edgeResize'
import { usePolling } from '@/composables/usePolling'

defineOptions({ name: 'BootstrapApp' })

/** 桥 api（window.pywebview.api；ready 后可用）。 */
const bridgeApi = ref<ShellBridgeApi | null>(null)
/** 看门狗文案（桥迟迟未建时的可行动提示）。 */
const bridgeMsg = ref('')
/** 桥调用失败的兜底显示（任何桥方法 reject 都进这里）。 */
const bridgeError = ref('')
/** status 轮询失败显示（失败要 UI 显示而非静默）。 */
const pollError = ref('')
/** 用户主动动作（下载/重试/进入）的失败显示。 */
const actionError = ref('')
const status = ref<BootstrapStatus | null>(null)
const entering = ref(false)
/** 每会话只自动触发一次依赖安装；失败后交给人工「重试下载安装」。 */
const autoInstallDone = ref(false)

let bootStop: BridgeHandle | null = null
let edgeStop: (() => void) | null = null

// —— 数据流：每 1s 轮询 status（同源 fetch，r.ok 显式检查；失败显示在 UI） ——
const poll = usePolling({
  interval: 1000,
  failLimit: 0, // 引导页永不放弃轮询：失败显示，下个 tick 继续
  run: async () => {
    try {
      const s = await fetchStatus()
      status.value = s
      pollError.value = ''
      maybeAutoInstall(s)
    } catch (error) {
      pollError.value = error instanceof Error ? error.message : String(error)
    }
  },
})

/** deps 缺失且未在安装 → 自动调一次 POST /deps/install（每会话一次）。 */
function maybeAutoInstall(s: BootstrapStatus): void {
  if (autoInstallDone.value) return
  if (s.deps.missing.length === 0 || s.deps.stage === 'running') return
  autoInstallDone.value = true
  void installDeps().catch((error: unknown) => {
    // 自动安装请求本身失败：交给人工重试入口 + 日志区显示
    actionError.value = error instanceof Error ? error.message : String(error)
  })
}

/** 人工「重试下载安装」按钮（自动安装失败后的唯一入口）。 */
async function retryDeps(): Promise<void> {
  actionError.value = ''
  try {
    await installDeps()
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : String(error)
  }
}

/** 资产行的「下载」按钮：待下载或上次失败，均显式开跑（断点续传）。 */
async function startDownload(a: AssetStatus): Promise<void> {
  actionError.value = ''
  try {
    await downloadAsset(a.key)
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : String(error)
  }
}

/** 进入像话：POST /enter 拿 url → 桥 enter_app(url)（壳负责开新窗口）。 */
async function enter(): Promise<void> {
  const api = bridgeApi.value
  if (!api || entering.value || !status.value?.backend.ready) return
  entering.value = true
  actionError.value = ''
  try {
    const { url } = await enterBackend()
    runBridgeTask(api.enter_app(url), showBridgeError)
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : String(error)
  } finally {
    entering.value = false
  }
}

function showBridgeError(message: string): void {
  bridgeError.value = message
}

// —— 无边框标题栏按钮：桥调用统一兜底显示 ——
function winMin(): void {
  if (!bridgeApi.value) return
  runBridgeTask(bridgeApi.value.win_min(), showBridgeError)
}

function winClose(): void {
  if (!bridgeApi.value) return
  runBridgeTask(bridgeApi.value.win_close(), showBridgeError)
}

// —— 派生展示 ——
const deps = computed(() => status.value?.deps ?? null)
const depsRunning = computed(() => deps.value?.stage === 'running')
const depsMissing = computed(() => deps.value?.missing ?? [])
const depsError = computed(() => deps.value?.error ?? null)
/** 依赖安装的失败现场：后端报 error、或本页动作失败。 */
const depsFailed = computed(() => Boolean(depsError.value) || Boolean(actionError.value))
const assets = computed(() => status.value?.assets ?? [])
const backendReady = computed(() => status.value?.backend.ready ?? false)
const backendPort = computed(() => status.value?.backend.port ?? null)

function fmtGB(n: number | null): string {
  if (n === null) return '—'
  return (n / 1073741824).toFixed(2) + ' GB'
}

function assetState(a: AssetStatus): string {
  if (a.present) return '已就绪'
  if (a.stage === 'running') return '下载中'
  if (a.stage === 'done') return a.ok ? '完成' : `失败：${a.error ?? ''}`
  return '待下载'
}

/** 待下载或上次下载失败的行，给出显式「下载」按钮（断点续传）。 */
function canDownload(a: AssetStatus): boolean {
  return !a.present && (a.stage === 'idle' || (a.stage === 'done' && !a.ok))
}

function assetPct(a: AssetStatus): number {
  if (!a.total) return 0
  return Math.min(100, Math.round((a.got ?? 0) * 100 / a.total))
}

onMounted(() => {
  bootStop = connectBridge(
    (api) => {
      bridgeApi.value = api
      edgeStop = installEdgeResize(api)
    },
    (message) => {
      bridgeMsg.value = message ?? ''
    },
  )
  poll.start()
})

onUnmounted(() => {
  bootStop?.stop()
  edgeStop?.()
})
</script>

<template>
  <div class="titlebar">
    <div class="pywebview-drag-region tb-name">像话 XiangHua · 首启引导</div>
    <div class="tb-btns">
      <button type="button" title="最小化" aria-label="最小化" @click="winMin">&#x2500;</button>
      <button type="button" title="关闭" aria-label="关闭" @click="winClose">&#x2715;</button>
    </div>
  </div>

  <div class="body-wrap">
    <div class="sub">环境与模型在本机下载（断点续传，可随时关闭重开继续）。</div>

    <div class="boot-line" :class="{ err: Boolean(bridgeMsg || bridgeError || pollError) }">
      <template v-if="bridgeMsg">{{ bridgeMsg }}</template>
      <template v-else-if="pollError">状态轮询失败：{{ pollError }}</template>
      <template v-else-if="bridgeError">桥调用失败：{{ bridgeError }}</template>
      <template v-else>&nbsp;</template>
    </div>

    <h2 class="lbl">① 运行环境体检</h2>
    <div v-if="!deps" class="row muted">正在获取状态…</div>
    <template v-else>
      <div v-if="depsMissing.length === 0" class="row ok">
        <span class="dot"></span><span class="name">Python 运行环境</span>
        <span class="badge">就绪</span>
      </div>
      <div v-else-if="depsRunning" class="row warn">
        <span class="dot"></span><span class="name">Python 运行环境</span>
        <span class="badge">安装中</span>
        <span class="detail">正在下载并安装缺失依赖（断点续传）…</span>
      </div>
      <div v-else-if="depsFailed" class="row bad">
        <span class="dot"></span><span class="name">Python 运行环境</span>
        <span class="badge">失败</span>
        <span class="detail" :title="depsError ?? actionError ?? ''">{{ depsError ?? actionError }}</span>
      </div>
      <div v-else class="row warn">
        <span class="dot"></span><span class="name">Python 运行环境</span>
        <span class="badge">缺失</span>
        <span class="detail">将自动补装：{{ depsMissing.join('、') }}</span>
      </div>

      <div v-if="depsRunning || depsFailed" class="log">
        {{ (deps.lines ?? []).join('\n') }}
      </div>
      <div class="actions">
        <button v-if="depsFailed" type="button" @click="retryDeps">重试下载安装</button>
      </div>
    </template>

    <h2 class="lbl">② 模型与组件下载</h2>
    <div v-if="assets.length === 0" class="row muted">正在获取状态…</div>
    <template v-else>
      <template v-for="a in assets" :key="a.key">
        <div class="row" :class="a.present ? 'ok' : 'warn'">
          <span class="dot"></span>
          <span class="name">{{ a.label }}</span>
          <span class="badge">{{ assetState(a) }}</span>
          <span class="detail" :title="a.note ?? ''">{{ a.note ?? '' }}</span>
          <button v-if="canDownload(a)" type="button" class="mini" @click="startDownload(a)">下载</button>
        </div>
        <div v-if="a.stage === 'running' && a.total" class="bar">
          <div class="t"><span>{{ a.label }}</span><span>{{ fmtGB(a.got) }} / {{ fmtGB(a.total) }}</span></div>
          <div class="track"><div class="fill" :style="{ width: assetPct(a) + '%' }"></div></div>
        </div>
      </template>
    </template>

    <div class="actions enter-row">
      <button id="enter" type="button" class="primary" :disabled="!backendReady || entering" @click="enter">
        {{ entering ? '正在进入…' : '进入像话' }}
      </button>
      <span class="enter-note">
        <template v-if="backendReady">后端已就绪{{ backendPort ? `（端口 ${backendPort}）` : '' }}，点击进入完整 WebUI。</template>
        <template v-else>等待环境与模型就绪后开放进入…</template>
      </span>
    </div>
    <div class="note">进入后即完整 WebUI（合成 / 声音库 / 记录）。关窗即退出并结束后端。</div>
  </div>
</template>

<!-- 纸面设计：tokens.css 变量 + 2px 直角 + 细线分隔 + 等宽小标签。 -->
<style scoped>
.titlebar {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  height: 36px;
  z-index: 100;
  display: flex;
  align-items: center;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
}
.tb-name {
  flex: 1;
  height: 100%;
  display: flex;
  align-items: center;
  padding: 0 14px;
  font-size: 12.5px;
  color: var(--text2);
}
.tb-btns { display: flex; height: 100%; }
.tb-btns button {
  border: none;
  border-left: 1px solid var(--border);
  background: var(--surface);
  color: var(--text3);
  width: 44px;
  height: 100%;
  padding: 0;
  font-size: 12px;
  line-height: 1;
  cursor: pointer;
}
.tb-btns button:hover { color: var(--text); background: var(--surface2); }
.tb-btns button[title='关闭']:hover { background: var(--err); color: var(--on-primary); }

.body-wrap {
  padding: 50px 32px 26px;
  height: 100%;
  overflow-y: auto;
  scrollbar-width: none;
  background: var(--bg);
  color: var(--text);
  font: 14px/1.6 var(--font);
}
.body-wrap::-webkit-scrollbar { display: none; }

.lbl {
  font: 11px/1 var(--mono);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--text3);
  margin: 18px 0 4px;
}
.sub { color: var(--text3); font-size: 12px; margin-bottom: 10px; }
.boot-line { font-size: 12px; color: var(--text3); min-height: 16px; }
.boot-line.err { color: var(--err); }

.row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 8px 0;
  border-top: 1px solid var(--border);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--text3);
  flex: none;
  transform: translateY(-1px);
}
.ok .dot { background: var(--ok); }
.warn .dot { background: var(--warn); }
.bad .dot { background: var(--err); }
.name { min-width: 230px; }
.badge {
  font: 11px var(--mono);
  padding: 1px 7px;
  border: 1px solid var(--border);
  border-radius: var(--rs);
}
.detail {
  color: var(--text3);
  font-size: 12px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.muted { color: var(--text3); font-size: 12px; }

.bar { margin: 6px 0; }
.bar .t { display: flex; justify-content: space-between; font-size: 12px; }
.bar .track { height: 9px; background: var(--surface2); border: 1px solid var(--border); }
.bar .fill { height: 100%; width: 0%; background: var(--text); transition: width 0.3s; }

.log {
  font: 11px/1.5 var(--mono);
  color: var(--text3);
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: var(--rs);
  padding: 8px 10px;
  height: 96px;
  overflow-y: auto;
  margin-top: 8px;
  white-space: pre-wrap;
}

.actions { margin-top: 12px; display: flex; gap: 10px; flex-wrap: wrap; }
button {
  font: 12.5px/1 var(--font);
  padding: 9px 16px;
  cursor: pointer;
  border: 2px solid var(--text);
  border-radius: var(--r);
  background: transparent;
  color: var(--text);
}
button.primary { background: var(--primary); color: var(--on-primary); }
button.primary:hover:not(:disabled) { background: var(--primary-hover); }
button:disabled { opacity: 0.35; cursor: default; }
button.mini { padding: 4px 10px; font-size: 11px; border-width: 1px; }

.enter-row { margin-top: 16px; align-items: center; }
.enter-note { color: var(--text3); font-size: 12px; }
.note { margin-top: 12px; font-size: 11px; color: var(--text3); }
</style>

<!-- 边缘缩放热区挂在 body 上（scoped 够不着），bh- 前缀防碰撞。 -->
<style>
.bh-edge { position: fixed; z-index: 200; }
.bh-edge-r { top: 0; right: 0; width: 6px; height: 100%; cursor: e-resize; }
.bh-edge-b { bottom: 0; left: 0; height: 6px; width: 100%; cursor: s-resize; }
.bh-edge-br { bottom: 0; right: 0; width: 14px; height: 14px; cursor: nwse-resize; }
</style>
