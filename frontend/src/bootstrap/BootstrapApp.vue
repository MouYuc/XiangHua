<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import type { BootstrapStatus, ShellBridgeApi } from './types'
import { downloadAll, downloadAsset, enterBackend, fetchStatus, installDeps, retryBackend } from './api'
import { connectBridge, runBridgeTask, type BridgeHandle } from './bridge'
import { installEdgeResize } from './edgeResize'
import { usePolling } from '@/composables/usePolling'

defineOptions({ name: 'BootstrapApp' })

/** 首启最少需要的数据根空间（运行环境 ~6GB + 引擎 7.6GB + whisper 2.9GB + 读回 0.9GB）。 */
const DISK_MIN_BYTES = 17 * 1024 ** 3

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

/** 人工「重试启动后端」：后端连崩到上限后自动重试会停，这是恢复入口。 */
const retryingBackend = ref(false)
async function retryBackendNow(): Promise<void> {
  actionError.value = ''
  retryingBackend.value = true
  try {
    const result = await retryBackend()
    if (result.error && !result.ready) actionError.value = result.error
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : String(error)
  } finally {
    retryingBackend.value = false
  }
}

/** 资产行的「下载」按钮：待下载或上次失败，均显式开跑（断点续传）。 */
async function startDownload(key: string): Promise<void> {
  actionError.value = ''
  try {
    await downloadAsset(key)
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : String(error)
  }
}

/** 一键全部下载：所有待下载/失败的资产并发开跑（多连接分段下载在资产内生效）。 */
const anyDownloadable = computed(() => rows.value.some((it) => canDownloadRow(it)))
async function startAll(): Promise<void> {
  actionError.value = ''
  try {
    await downloadAll()
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : String(error)
  }
}

/** 进入像话：POST /enter 拿 url → 桥 enter_app(url)（壳负责开新窗口）。 */
async function enter(): Promise<void> {
  const api = bridgeApi.value
  if (!api || entering.value || !canEnter.value) return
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

// —— 派生展示（融合版：聚合为唯一真相源，deps/assets 仅作回退） ——
const deps = computed(() => status.value?.deps ?? null)
const depsRunning = computed(() => deps.value?.stage === 'running')
const depsError = computed(() => deps.value?.error ?? null)
const depsFailed = computed(() => Boolean(depsError.value) || Boolean(actionError.value))
const agg = computed(() => status.value?.agg ?? null)
const items = computed(() => agg.value?.items ?? [])
const backendReady = computed(() => status.value?.backend.ready ?? false)
const backendPort = computed(() => status.value?.backend.port ?? null)
/** 后端启动失败/进行中的原因（后端反复起不来时唯一可读的状态）。 */
const backendError = computed(() => status.value?.backend.error ?? '')
/** 后端正在启动（正常加载阶段，不是失败，别染红）。 */
const backendStarting = computed(() => status.value?.backend.starting === true)
/** 还没满足进入条件的原因（中文，后端给的可行动文案）。 */
const blockers = computed(() => agg.value?.blockers ?? [])
/** 数据根剩余空间（0 = 未知，不做提示）。 */
const freeBytes = computed(() => agg.value?.free_bytes ?? 0)
const diskLow = computed(() => freeBytes.value > 0 && freeBytes.value < DISK_MIN_BYTES)

/** 大标题：只有真的能进入才说「准备就绪」（不再用 pct 撒谎）。 */
const headline = computed(() => {
  if (!agg.value) return '正在获取状态…'
  if (canEnter.value) return '准备就绪'
  if (blockers.value.length > 0) return '还有未完成项'
  if (agg.value.eta_min !== null && agg.value.eta_min !== undefined)
    return `还需约 ${agg.value.eta_min} 分钟`
  if (depsRunning.value) return '正在安装运行环境'
  return '正在准备'
})

/** 进度百分比（0-100）。 */
const pct = computed(() => agg.value?.pct ?? 0)
/** 全局速度（MB/s，可能为 null）。 */
const speed = computed(() => agg.value?.speed_mbps ?? null)
/** 已完成 / 总量（GB 字符串）。 */
const doneGB = computed(() => fmtGB((agg.value?.done_bytes ?? 0) || null))
const totalGB = computed(() => fmtGB((agg.value?.total_bytes ?? 0) || null))

/** 进入条件只用后端聚合判定（运行环境 + 必需资产 present + 后端 ready）；
 *  旧后端不带 agg 时回落到 backend.ready（保持向后兼容）。 */
const canEnter = computed(() => (agg.value ? Boolean(agg.value.enter_ready) : backendReady.value))

/** 极简列表的行：present/ok/stage 归一 + 「可选」标注（whisper/ffmpeg 进入后可补）。 */
const OPTIONAL = new Set(['whisper', 'ffmpeg'])
const rows = computed(() =>
  items.value.map((it) => {
    const optional = OPTIONAL.has(it.key)
    const failed = it.stage === 'done' && it.ok === false
    // 下载"成功"但本机检不出完整文件（例如引擎仓里缺权重）：也当问题行，
    // 否则会显示成「已就绪」却没下载入口、进入按钮永远灰（死路）。
    const mismatch = !it.present && it.stage === 'done' && it.ok === true
    let state: string
    let cls: 'ok' | 'run' | 'idle' | 'bad'
    // 失败必须优先于 present：引擎半个身子下完时 present 也会是 true（旧判据），
    // 显示「已就绪」会把失败藏掉、连重试按钮都不给（2026-12-01 审查 P0）。
    if (failed) {
      state = `失败：${it.error ?? ''}`
      cls = 'bad'
    } else if (mismatch) {
      state = '已下载但本机未检出完整文件'
      cls = 'bad'
    } else if (it.present || (it.stage === 'done' && it.ok)) {
      state = optional ? '已就绪（可选）' : '已就绪'
      cls = 'ok'
    } else if (it.stage === 'running') {
      state = '下载中'
      cls = 'run'
    } else {
      state = optional ? '可选 · 后补' : '排队'
      cls = 'idle'
    }
    return { ...it, optional, state, cls, failed, mismatch }
  }),
)

/** 行内值列：失败原因、体积进度或状态说明（失败优先，别只显示体积）。 */
function rowValue(it: (typeof rows.value)[number]): string {
  if (it.failed) {
    const detail = (it.error || '未知原因').trim()
    const short = detail.length > 36 ? `${detail.slice(0, 36)}…` : detail
    return `下载失败 · 点「下载」重试（${short}）`
  }
  if (it.mismatch) return '下载完成但文件不完整 · 点「下载」重试'
  if (it.key === 'deps') {
    if (it.stage === 'running') return '下载安装中…'
    if (it.present || (it.stage === 'done' && it.ok)) return '就绪'
    return '待安装'
  }
  if (it.total) return `${fmtGB(it.got)} / ${fmtGB(it.total)}`
  if (it.present) return '就绪'
  return `${fmtGB(it.total)}`
}

/** 待下载或上次失败的行给显式「下载」按钮（运行环境行除外——自动/重试语义）。 */
function canDownloadRow(it: (typeof rows.value)[number]): boolean {
  // 上次失败的即使 present 也要能重下（引擎半截下载会被旧判据标成就绪）
  if (it.failed || it.mismatch) return true
  return it.key !== 'deps' && !it.present && it.stage === 'idle'
}

/** 运行环境行：有缺失且未在安装 → 显式「安装」按钮（自动安装之外的兜底入口）。 */
const canInstallDeps = (it: (typeof rows.value)[number]): boolean =>
  it.key === 'deps' && it.stage === 'idle' && (deps.value?.missing.length ?? 0) > 0 && !depsRunning.value

function fmtGB(n: number | null): string {
  if (n === null || n === undefined || n === 0) return '0 GB'
  return (n / 1073741824).toFixed(2) + ' GB'
}

// —— 波形进度（品牌母题：64 根确定性柱，f 已灌满 / c 当前 / e 轮廓 / bad 失败红） ——
const WAVE_N = 64
const waveBars = Array.from({ length: WAVE_N }, (_, i) => {
  const h = 14 + Math.abs(Math.sin(i * 1.7) * 58 + Math.sin(i * 0.53) * 26)
  return { h: `${h.toFixed(0)}%`, pos: ((i + 0.5) / WAVE_N) * 100 }
})
const waveState = (pos: number): 'f' | 'c' | 'e' | 'bad' => {
  const p = pct.value
  if (depsFailed.value && pos >= p - 1.5 && pos <= p + 1.5) return 'bad'
  if (pos < p - 1.5) return 'f'
  if (pos <= p + 1.5) return 'c'
  return 'e'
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

  <div class="stage">
    <div class="boot-line" :class="{ err: Boolean(bridgeMsg || bridgeError || pollError || actionError || backendError) }">
      <template v-if="bridgeMsg">{{ bridgeMsg }}</template>
      <template v-else-if="actionError">{{ actionError }}</template>
      <template v-else-if="pollError">状态轮询失败：{{ pollError }}</template>
      <template v-else-if="bridgeError">桥调用失败：{{ bridgeError }}</template>
      <template v-else-if="backendError">{{ backendError }}</template>
      <template v-else-if="backendStarting">后端正在启动（首次加载约 10-20 秒），请稍候…</template>
      <template v-else>&nbsp;</template>
    </div>

    <div class="kicker">PREPARING</div>
    <h1 class="headline" :class="{ ok: canEnter }">{{ headline }}</h1>
    <div class="sub">全部在本机完成，不上传任何数据。可随时关闭，下次开机从断点继续。</div>

    <div v-if="diskLow" class="disk-warn">
      数据根所在磁盘只剩 {{ fmtGB(freeBytes) }}，首次准备至少需要约 17 GB（运行环境 + 引擎 + 模型）。
      请先清理磁盘；清理后可继续从断点续传。
    </div>

    <div class="wave" aria-hidden="true">
      <i
        v-for="(b, i) in waveBars"
        :key="i"
        :class="waveState(b.pos)"
        :style="{ '--h': b.h }"
      ></i>
    </div>
    <div class="waveaxis">
      <span>0</span>
      <span><b>{{ doneGB }} / {{ totalGB }}</b> · {{ pct.toFixed(0) }}%<template v-if="speed"> · {{ speed }} MB/s</template></span>
      <span>{{ speed ? '' : '速度待测量' }}</span>
    </div>

    <div class="rows">
      <div v-if="anyDownloadable" class="r all-row">
        <span class="s idle"></span>
        <span class="t">还有 {{ rows.filter((x) => canDownloadRow(x)).length }} 项待下载</span>
        <span class="v">多连接并发 · 断点续传</span>
        <button type="button" class="mini pri" :disabled="diskLow" @click="startAll">全部下载</button>
      </div>
      <div v-for="it in rows" :key="it.key" class="r">
        <span class="s" :class="it.cls"></span>
        <span class="t">{{ it.label }}<template v-if="it.optional">（可选）</template></span>
        <span class="v" :title="it.error || it.note || ''">{{ rowValue(it) }}</span>
        <button
          v-if="canDownloadRow(it)"
          type="button"
          class="mini"
          @click="startDownload(it.key)"
        >下载</button>
        <button
          v-if="canInstallDeps(it)"
          type="button"
          class="mini"
          @click="retryDeps"
        >安装</button>
        <button v-if="it.key === 'deps' && depsFailed" type="button" class="mini" @click="retryDeps">重试</button>
      </div>
    </div>

    <div class="actions">
      <button
        id="enter"
        type="button"
        class="primary"
        :disabled="!canEnter || entering"
        @click="enter"
      >{{ entering ? '正在进入…' : '进入像话' }}</button>
      <button
        v-if="backendError && !canEnter"
        type="button"
        class="mini"
        :disabled="retryingBackend"
        @click="retryBackendNow"
      >{{ retryingBackend ? '正在重试…' : '重试启动后端' }}</button>
      <span class="tip">
        <template v-if="canEnter">后端已就绪{{ backendPort ? `（端口 ${backendPort}）` : '' }}，点击进入完整 WebUI。</template>
        <template v-else-if="blockers.length">{{ blockers.join('；') }}</template>
        <template v-else>运行环境 + 引擎 + 读回就绪后自动点亮；转写/ffmpeg 可进入后补</template>
      </span>
    </div>

    <details class="tech">
      <summary>技术详情（排障用）</summary>
      <pre>{{ (deps?.lines ?? []).join('\n') }}</pre>
    </details>
  </div>
</template>

<!-- 纸面设计（融合版 X1）：tokens.css 变量 + 波形母题 + 极简列表。 -->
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

/* 居中舞台：细纸面肌理 */
.stage {
  position: fixed;
  inset: 36px 0 0 0;
  overflow-y: auto;
  scrollbar-width: none;
  background: var(--bg);
  color: var(--text);
  font: 14px/1.7 var(--font);
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 22px 40px 30px;
}
.stage::before {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  opacity: 0.35;
  background-image: radial-gradient(var(--border) 0.5px, transparent 0.5px);
  background-size: 22px 22px;
}
.stage > * { position: relative; z-index: 1; }
.stage::-webkit-scrollbar { display: none; }

.boot-line { font-size: 12px; color: var(--text3); min-height: 18px; max-width: 720px; width: 100%; text-align: center; }
.boot-line.err { color: var(--err); }

/* 磁盘预检：首启 17GB 级下载前先把"盘不够"说清楚，别下到一半才报 Errno 28 */
.disk-warn {
  width: min(640px, 92%);
  margin-top: 14px;
  padding: 8px 12px;
  border: 1px solid var(--err);
  border-radius: var(--r);
  color: var(--err);
  font-size: 12.5px;
  line-height: 1.6;
}

.kicker { font: 11px var(--mono); letter-spacing: 0.28em; color: var(--text3); text-transform: uppercase; }
.headline {
  font-size: 38px;
  font-weight: 700;
  letter-spacing: -0.5px;
  margin: 8px 0 4px;
  font-variant-numeric: tabular-nums;
  text-align: center;
}
.headline.ok { color: var(--text); }
.sub { font-size: 13.5px; color: var(--text3); text-align: center; max-width: 520px; }

/* 波形：进度即声波 */
.wave {
  width: min(760px, 86%);
  height: 104px;
  margin: 26px 0 10px;
  display: flex;
  align-items: center;
  gap: 3px;
}
.wave i {
  flex: 1;
  height: var(--h);
  border-radius: 1.5px;
  transition: background 0.3s;
}
.wave i.f { background: var(--text); }
.wave i.c { background: var(--warn); animation: pulse 1s infinite; }
.wave i.e { background: transparent; border: 1px solid var(--border); }
.wave i.bad { background: var(--err); }
@keyframes pulse { 50% { opacity: 0.45; } }
.waveaxis {
  width: min(760px, 86%);
  display: flex;
  justify-content: space-between;
  font: 10.5px var(--mono);
  color: var(--text3);
  letter-spacing: 0.06em;
}
.waveaxis b { color: var(--text); font-size: 12px; }

/* 极简列表 */
.rows { width: min(640px, 92%); margin-top: 26px; border-top: 1px solid var(--border); }
.r { display: flex; align-items: center; gap: 12px; padding: 9px 2px; border-bottom: 1px solid var(--border); }
.r.all-row { background: var(--surface2); border: 1px solid var(--border); margin-bottom: 4px; }
.r.all-row .t { font-weight: 600; }
.r .s { width: 9px; height: 9px; border-radius: 50%; flex: none; }
.r .s.ok { background: var(--ok); }
.r .s.run { background: var(--warn); animation: pulse 1s infinite; }
.r .s.idle { border: 1px solid var(--border); background: var(--surface); }
.r .s.bad { background: var(--err); }
.r .t { flex: 1; font-size: 13.5px; }
.r .v { font: 11.5px var(--mono); color: var(--text3); white-space: nowrap; }

.actions { margin-top: 24px; display: flex; align-items: center; gap: 14px; }
button {
  font: 12.5px/1 var(--font);
  padding: 9px 16px;
  cursor: pointer;
  border: 2px solid var(--text);
  border-radius: var(--r);
  background: transparent;
  color: var(--text);
}
button.primary {
  font-size: 13.5px;
  padding: 12px 30px;
  letter-spacing: 0.06em;
  background: var(--primary);
  color: var(--on-primary);
}
button.primary:disabled { opacity: 0.35; cursor: default; }
button.primary:hover:not(:disabled) { background: var(--primary-hover); }
button.mini { padding: 4px 10px; font-size: 11px; border-width: 1px; }
button.mini:disabled { opacity: 0.4; cursor: default; }
button.mini.pri { background: var(--primary); color: var(--on-primary); }
button.mini.pri:hover:not(:disabled) { background: var(--primary-hover); }
.tip { color: var(--text3); font-size: 12px; }

.tech { width: min(640px, 92%); margin-top: 20px; }
.tech summary { font: 11px var(--mono); color: var(--text3); cursor: pointer; letter-spacing: 0.04em; }
.tech pre {
  font: 11px/1.5 var(--mono);
  color: var(--text3);
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: var(--rs);
  padding: 8px 10px;
  margin-top: 6px;
  max-height: 110px;
  overflow-y: auto;
  white-space: pre-wrap;
}
</style>

<!-- 边缘缩放热区挂在 body 上（scoped 够不着），bh- 前缀防碰撞。 -->
<style>
.bh-edge { position: fixed; z-index: 200; }
.bh-edge-r { top: 0; right: 0; width: 6px; height: 100%; cursor: e-resize; }
.bh-edge-b { bottom: 0; left: 0; height: 6px; width: 100%; cursor: s-resize; }
.bh-edge-br { bottom: 0; right: 0; width: 14px; height: 14px; cursor: nwse-resize; }
</style>
