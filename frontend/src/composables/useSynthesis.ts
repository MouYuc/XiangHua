import { computed, ref } from 'vue'
import {
  ApiError,
  api,
  type ReadbackStatus,
  type SynthesisOutput,
  type SynthesisReadiness,
  type SynthesisSnapshot,
  type SynthesisStreamEvent,
} from '@/lib/api'
import { createSynthesisStream, shouldApplySynthesisRevision, type SynthesisStreamController } from '@/lib/synthesisStream'
import { createPolling } from './usePolling'
import { useConfig } from './useConfig'
import { useToast } from './useToast'

const POLL_FAILURE_LIMIT = 5
/** Statuses after which the job will never change again. */
const TERMINAL_STATUSES = new Set(['done', 'failed', 'cancelled'])
const configStore = useConfig()
const toast = useToast()

// 保存的配置里带着后端写入的声线卡/风格字段（激活卡时会落盘）。它们是
// "上次显式选择"的记录，不是本次请求的显式选择：原样回传会在卡片被删除后
// 让每次合成都 400。只有用户真正按卡/按风格发起合成时才显式传这两个字段。
const SERVER_MANAGED_CONFIG_KEYS = ['voice_card_id', 'voice_card_version', 'style_id'] as const

function synthesisRequestBody(text: string): Record<string, unknown> {
  const body: Record<string, unknown> = { ...configStore.config, text }
  for (const key of SERVER_MANAGED_CONFIG_KEYS) delete body[key]
  return body
}

const busy = ref(false)
const outputs = ref<SynthesisOutput[]>([])
const job = ref<SynthesisSnapshot | null>(null)
const retryingIndex = ref<number | null>(null)
const readiness = ref<SynthesisReadiness>({ status: 'warming', message: '模型预热中。', error: '' })
/** 读回判定（SenseVoice）可用性；不可用时选 take 已静默降级，原因要能看见。 */
const readback = ref<ReadbackStatus | null>(null)

/**
 * 整集任务 id：`start()` 那次「整集生成」提交的任务。
 *
 * 单句重试会另起一个 1 行任务并覆盖 `job.value`，但「导出整集」必须仍然按最初的
 * 整集任务打包——否则重试过一句之后导出只剩那 1 句（SRT 与整集音轨被静默截断）。
 */
const episodeJobId = ref('')
/** 整集任务最后一次看到的终态（done / cancelled / failed 都可能允许导出已完成部分）。 */
const episodeStatus = ref('')

/**
 * 逐行语义 token 进度（SSE `semantic_token`）。每行合成要十几秒，而快照里的
 * `progress` 只在整集结束（1.0）或 `completed/total`（行边界）时变，所以行内
 * 进度条此前一行里一动不动。这里用 token 数 / 预估 token 数做一个诚实的估算。
 */
const lineProgress = ref<{ outputIndex: number; tokenCount: number; frameRate: number } | null>(null)
const ESTIMATED_SECONDS_PER_CHAR = 0.22

let stream: SynthesisStreamController | null = null
let latestRevision = -1
// The job id this composable is currently following. A status response or SSE
// event for any other job is discarded: without this, a poll issued 500 ms
// before `start()` resolved for the *previous* job and its `done` snapshot killed
// the new job's poller and EventSource while that job was still running.
let trackedJobId = ''

/** Non-empty, non-comment lines this run was asked to synthesise, in order. */
const generatedLines = ref<string[]>([])

function parseScriptLines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line !== '' && !line.startsWith('#'))
}

const progress = computed(() => {
  const total = Number(job.value?.total || 0)
  const completed = Number(job.value?.completed || 0)
  const streamProgress = job.value?.progress
  if (typeof streamProgress === 'number' && Number.isFinite(streamProgress)) {
    return Math.round(Math.min(100, Math.max(0, streamProgress * 100)))
  }
  return total ? Math.round(Math.min(100, Math.max(0, (completed / total) * 100))) : 0
})

const failedCount = computed(() => outputs.value.filter((item) => Boolean(item.error)).length)
const ready = computed(() => readiness.value.status === 'ready')
const statusLabel = computed(() => {
  if (busy.value) return '正在生成'
  if (readiness.value.status === 'warming') return '引擎预热中'
  if (readiness.value.status === 'failed') return '引擎未就绪'
  if (readiness.value.status === 'ready') return '引擎就绪'
  return '引擎待机'
})
const statusTone = computed<'ready' | 'busy' | 'failed' | 'idle'>(() => {
  if (busy.value) return 'busy'
  if (readiness.value.status === 'ready') return 'ready'
  if (readiness.value.status === 'failed') return 'failed'
  return 'idle'
})

/** 引擎根目录已切换但进程还在跑旧环境：必须先重启后端，否则合成必失败。 */
const restartRequired = computed(() => Boolean(readiness.value.restart_required))

/**
 * 当前正在合成的那一行的估算完成度（1–95%）。
 *
 * `tokenCount / frameRate` 是已产出的音频秒数；分母用台词长度估一个期望时长。
 * 只用于让行内进度条动起来，不参与任何成功/失败判断，且在行结束时让位给真实百分比。
 */
const currentLinePercent = computed<number | null>(() => {
  const info = lineProgress.value
  if (!info || !(info.frameRate > 0) || !(info.tokenCount > 0)) return null
  const text = String(job.value?.current_text || '')
  if (!text.trim()) return null
  const speed = Math.min(3, Math.max(0.5, Number(configStore.config.speed) || 1))
  const expectedSeconds = Math.max(0.55, text.trim().length * ESTIMATED_SECONDS_PER_CHAR) / speed
  const expectedTokens = expectedSeconds * info.frameRate
  if (!Number.isFinite(expectedTokens) || expectedTokens <= 0) return null
  const percent = Math.round((info.tokenCount / expectedTokens) * 100)
  return Math.min(95, Math.max(1, percent))
})

/** 至少有一条可交付的音频（有 url 且没有行级错误）。全失败任务不该出现导出入口。 */
const hasDeliverableOutputs = computed(() =>
  outputs.value.some((item) => Boolean(String(item.url || '').trim()) && !item.error),
)

/** 「导出整集」应当使用的任务 id：优先最初那次整集任务。 */
const exportJobId = computed(() => episodeJobId.value || job.value?.job_id || '')

/** 当前跟踪的任务已不是整集任务（单句重试之后）：导出会按整集任务打包，需提示。 */
const exportJobMismatch = computed(() =>
  Boolean(episodeJobId.value && job.value?.job_id && job.value.job_id !== episodeJobId.value),
)

function normalizeSnapshot(data: Partial<SynthesisSnapshot> & { outputs?: unknown[] } | null | undefined): SynthesisSnapshot {
  const items = Array.isArray(data?.outputs) ? data?.outputs : []
  return {
    job_id: String(data?.job_id || ''),
    status: String(data?.status || 'running'),
    phase: String(data?.phase || 'prepare'),
    current: Number(data?.current || 0),
    total: Number(data?.total || 0),
    completed: Number(data?.completed || 0),
    progress: typeof data?.progress === 'number' ? data.progress : undefined,
    current_text: String(data?.current_text || ''),
    rendered_text: String(data?.rendered_text || ''),
    output_dir: String(data?.output_dir || ''),
    outputs: items.map((raw, index) => {
      const item = raw as Record<string, unknown>
      return {
        text: String(item?.text || ''),
        rendered_text: String(item?.rendered_text || ''),
        url: String(item?.url || ''),
        error: String(item?.error || ''),
        output_index: Number.isFinite(Number(item?.output_index)) ? Number(item.output_index) : index,
        semantic_token_count: Math.max(0, Number(item?.semantic_token_count) || 0),
        semantic_frame_rate: Math.max(0, Number(item?.semantic_frame_rate) || 0),
        // 后端为「产出异常短」的行带这两项；此前归一化时被丢掉，界面于是把
        // 0.08 s 的近静音文件照常标成「已完成」，黄色「时长偏短」分支永远不出现。
        warning: String(item?.warning || ''),
        duration: Number.isFinite(Number(item?.duration)) ? Number(item.duration) : undefined,
      }
    }),
    error: String(data?.error || ''),
    message: data?.message,
  }
}

function stopTracking() {
  trackedJobId = ''
  statusPoll.stop()
  stream?.close()
  stream = null
}

function applySnapshot(data: Partial<SynthesisSnapshot> & { outputs?: unknown[] }) {
  const snapshot = normalizeSnapshot(data)
  // `readback` 只有快照顶层有（后端 `_public_synthesis_snapshot` 注入），归一化会
  // 丢掉未知字段，所以在归一化之前单独取一次；旧后端没有该字段时保留上次值。
  if (data && 'readback' in data) readback.value = (data.readback as ReadbackStatus | null) ?? null
  job.value = snapshot
  // 只有整集任务本身的快照才更新整集状态；单句重试的快照不覆盖它。
  if (episodeJobId.value && snapshot.job_id === episodeJobId.value) {
    episodeStatus.value = snapshot.status
  }

  const retryIndex = retryingIndex.value
  if (retryIndex === null) {
    outputs.value = snapshot.outputs
  } else if (snapshot.status === 'done' || snapshot.status === 'failed') {
    const replacement = snapshot.outputs[0]
    if (replacement) {
      outputs.value = outputs.value.map((item, index) => (index === retryIndex ? replacement : item))
    }
    retryingIndex.value = null
  }

  if (TERMINAL_STATUSES.has(snapshot.status)) {
    busy.value = false
    // 取消/结束都要收掉重试标记：否则下一轮 applySnapshot 会一直走「替换槽位」
    // 分支，outputs 再也不更新（旧实现只在 done/failed 里清，cancelled 会漏）。
    retryingIndex.value = null
    lineProgress.value = null
    stopTracking()
    const total = Number(snapshot.total || 0)
    const completed = Number(snapshot.completed || 0)
    // 行级失败不中止整批：`done` 但一句都没成功等于全失败（旧后端终态恒为 done，
    // 新后端会直接报 failed——两种都要按失败播报）。
    const allFailed = total > 0 && completed === 0
    if (snapshot.status === 'cancelled') {
      // Not an error: the user asked for this, and completed takes stay usable.
      toast.info(snapshot.message || '任务已取消。')
    } else if (retryIndex !== null) {
      // 单行重试：整集成功/失败的播报不适用于一次 1 行的任务。
      if (allFailed || snapshot.status === 'failed') toast.error('这一句重新生成失败，原因见行内。')
      else toast.success('这一句已重新生成。')
    } else if (snapshot.status === 'failed' || allFailed) {
      toast.error(
        snapshot.message
        || snapshot.error
        || `全部 ${total} 句合成失败，原因见行内。`,
      )
    } else if (completed < total) {
      toast.success(`完成 ${completed}/${total} 条配音，${total - completed} 句失败。`)
    } else {
      toast.success(`完成 ${completed}/${total} 条配音。`)
    }
  }
}

function applyStreamEvent(event: SynthesisStreamEvent) {
  if (event.type === 'snapshot') {
    applySnapshot(event.snapshot)
    return
  }
  // 逐行语义 token：只驱动行内估算进度，不参与 revision 判定（见 startTracking）。
  if (event.type === 'semantic_token') {
    const tokenCount = Number(event.token_index)
    const frameRate = Number(event.semantic_frame_rate)
    if (!Number.isFinite(tokenCount) || tokenCount <= 0) return
    lineProgress.value = {
      outputIndex: Number(event.output_index) || 0,
      tokenCount,
      frameRate: Number.isFinite(frameRate) && frameRate > 0 ? frameRate : 25,
    }
  }
}

// 500 ms status polling, kept alongside the SSE stream on purpose: the stream
// carries semantic-token progress, the poll is the fallback when it dies. Both
// go through the same revision guard, so a late poll cannot overwrite a newer
// stream event (and vice versa). `createPolling` supplies the no-overlap and
// retry behaviour the hand-rolled interval was missing.
const statusPoll = createPolling({
  interval: 500,
  immediate: false,
  failLimit: POLL_FAILURE_LIMIT,
  run: async () => {
    const jobId = trackedJobId
    if (!jobId) return false
    try {
      const data = await api.get<SynthesisSnapshot & { revision?: number }>(
        `/api/synthesis/status/${jobId}`,
      )
      if (trackedJobId !== jobId) return false
      if (!shouldApplySynthesisRevision(data.revision, latestRevision)) return true
      if (Number.isFinite(Number(data.revision))) latestRevision = Number(data.revision)
      applySnapshot(data)
      return true
    } catch (error) {
      if (trackedJobId !== jobId) return false
      // 404 means the job is really gone; anything else may be a transient blip.
      if (error instanceof ApiError && error.status === 404) {
        stopTracking()
        busy.value = false
        job.value = null
        toast.error('合成任务已不存在，请重新生成。')
        return false
      }
      throw error
    }
  },
  onGiveUp: () => {
    stopTracking()
    busy.value = false
    job.value = null
    toast.error('读取合成进度失败，请稍后重试。')
  },
})

function startTracking(jobId: string) {
  stopTracking()
  trackedJobId = jobId
  statusPoll.start()
  stream = createSynthesisStream({
    jobId,
    createEventSource: (url) => new EventSource(url),
    onEvent: (raw) => {
      if (trackedJobId !== jobId) return
      try {
        const event = JSON.parse(raw) as SynthesisStreamEvent & { snapshot?: SynthesisSnapshot }
        if (event.type !== 'snapshot') {
          // 语义 token 事件也带 revision，但它不是状态快照：若在这里推进
          // latestRevision，之后所有 revision 更低的轮询快照都会被当作"旧响应"
          // 丢掉——轮询兜底等于被自己的进度事件关掉。所以先应用、不推进。
          applyStreamEvent(event)
          return
        }
        const revision = event.revision ?? event.snapshot?.revision
        if (!shouldApplySynthesisRevision(revision, latestRevision)) return
        if (Number.isFinite(Number(revision))) latestRevision = Number(revision)
        applyStreamEvent(event)
      } catch {
        // 单条事件解析失败不打断轮询兜底。
      }
    },
  })
}

async function start(text: string) {
  if (busy.value) return
  if (!text.trim()) {
    toast.error('请先输入台词。')
    return
  }
  busy.value = true
  outputs.value = []
  job.value = null
  episodeJobId.value = ''
  episodeStatus.value = ''
  latestRevision = -1
  retryingIndex.value = null
  lineProgress.value = null
  generatedLines.value = parseScriptLines(text)
  stopTracking()
  try {
    const data = await api.post<SynthesisSnapshot>('/api/synthesis', synthesisRequestBody(text))
    // 这是整集任务：「导出整集」始终按它打包。单句重试（retry）不改这个 id。
    episodeJobId.value = String(data?.job_id || '')
    applySnapshot(data)
    if (data.job_id && !TERMINAL_STATUSES.has(data.status)) {
      startTracking(data.job_id)
    }
  } catch (error) {
    busy.value = false
    toast.error(error instanceof Error ? error.message : String(error))
  }
}

async function retry(index: number) {
  const item = outputs.value[index]
  if (!item || busy.value || !item.text.trim()) return
  busy.value = true
  retryingIndex.value = index
  job.value = null
  latestRevision = -1
  lineProgress.value = null
  // `generatedLines` is deliberately left alone. It is the key list the view maps
  // `outputs` against (text + ordinal), and a retry only replaces one slot:
  // shrinking the keys to the retried line made every other line unmappable and
  // made the retried line resolve to `outputs[0]` — i.e. the first line's audio.
  // `episodeJobId` is likewise untouched: 整集导出仍按最初的任务打包。
  stopTracking()
  try {
    const data = await api.post<SynthesisSnapshot>('/api/synthesis', synthesisRequestBody(item.text))
    applySnapshot(data)
    if (data.job_id && !TERMINAL_STATUSES.has(data.status)) {
      startTracking(data.job_id)
    }
  } catch (error) {
    retryingIndex.value = null
    busy.value = false
    toast.error(error instanceof Error ? error.message : String(error))
  }
}

function clearResults() {
  // No DOM poking from a composable: the view owns playback. It watches
  // `outputs` and stops its own <AudioPlayer> instances.
  outputs.value = []
  job.value = null
  episodeJobId.value = ''
  episodeStatus.value = ''
  latestRevision = -1
  generatedLines.value = []
  lineProgress.value = null
  // 这里必须把 busy 收掉：stopTracking 会停掉轮询与 SSE，而 busy 只由终态快照
  // （applySnapshot）、状态 404 或轮询放弃三处清零——全被切断后就永远停在
  // 「生成中…」，生成按钮永久禁用，只能重启应用。
  busy.value = false
  retryingIndex.value = null
  stopTracking()
}

// 模型预热状态。轮询在「已就绪/已失败」时收表，在 warming/idle（GPU 被占、
// 稍后自动重试）时继续，避免预热完成后界面还停在旧状态。
const readinessPoll = createPolling({
  interval: 1500,
  immediate: false,
  run: async () => {
    if (readiness.value.status === 'ready' || readiness.value.status === 'failed') return false
    await refreshReadiness()
    return true
  },
})

async function refreshReadiness() {
  try {
    readiness.value = await api.get<SynthesisReadiness>('/api/synthesis/readiness')
  } catch (error) {
    readiness.value = {
      status: 'failed',
      message: '无法读取模型状态。',
      error: error instanceof Error ? error.message : String(error),
    }
  }
}

async function retryWarmup() {
  try {
    readiness.value = await api.post<SynthesisReadiness>('/api/synthesis/readiness/retry')
    readinessPoll.start()
  } catch (error) {
    toast.error(error instanceof Error ? error.message : String(error))
  }
}

function initSynthesis() {
  void refreshReadiness()
  readinessPoll.start()
}

export function useSynthesis() {
  return {
    busy,
    outputs,
    generatedLines,
    job,
    retryingIndex,
    readiness,
    readback,
    restartRequired,
    progress,
    currentLinePercent,
    failedCount,
    ready,
    statusLabel,
    statusTone,
    episodeJobId,
    episodeStatus,
    exportJobId,
    exportJobMismatch,
    hasDeliverableOutputs,
    start,
    retry,
    clearResults,
    refreshReadiness,
    retryWarmup,
    initSynthesis,
  }
}
