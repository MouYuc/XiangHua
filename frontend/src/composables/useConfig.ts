import { computed, reactive, ref, watch } from 'vue'
import { api, type AccentLevel, type Config, type SynthesisLanguage } from '@/lib/api'
import { useToast } from './useToast'

export const LANGUAGE_OPTIONS: { value: SynthesisLanguage; label: string }[] = [
  { value: 'zh', label: '中文' },
  { value: 'yue', label: '粤语' },
  { value: 'en', label: '英语' },
  { value: 'ja', label: '日语' },
  { value: 'ko', label: '韩语' },
]

export const ACCENT_OPTIONS: { value: AccentLevel; label: string; hint: string }[] = [
  { value: 'off', label: '关闭', hint: '标准普通话' },
  { value: 'light', label: '轻', hint: '只替换无歧义短语' },
  { value: 'medium', label: '中', hint: '口语词替换' },
  { value: 'heavy', label: '浓', hint: '完整广普写法' },
]

/**
 * 「参考音语种」选择器应高亮哪一项。
 *
 * 配置里没有「自动」这个值——自动就是默认的 zh。此前检查器用一个恒为 true 的
 * 本地 ref 表示"自动"，于是选项高亮与真正发给后端的 `prompt_lang` 各说各话：
 * 点回「自动」不会把 en 改回 zh，重开应用后已存的 en 也显示成「自动」。
 */
export function promptLangKey(promptLang: string | null | undefined): string {
  const lang = String(promptLang || '').trim()
  return !lang || lang === 'zh' ? 'auto' : lang
}

const DEFAULT_CONFIG: Config = {
  gpt_sovits_root: '',
  gpt_model: '',
  sovits_model: '',
  ref_audio: '',
  ref_text: '',
  text_lang: 'zh',
  prompt_lang: 'zh',
  voice_profile_id: 'current',
  accent_id: 'standard',
  top_k: 30,
  top_p: 0.88,
  temperature: 0.95,
  sample_steps: 64,
  speed: 1,
  pause_second: 0.15,
  mixed_eos_floor: null,
  mixed_token_cap: null,
  auto_lightmid: false,
  accent_level: 'off',
  theme: 'workbench',
  orb_synthesis_token_color: '#75BBFF',
  orb_settled_color: '#69DDA4',
  orb_playback_token_color: '#F8FBFF',
}

/** 只有这些字段参与自动保存，避免把后端回填的只读字段写回去。 */
const AUTOSAVE_KEYS = [
  'gpt_sovits_root',
  'gpt_model',
  'sovits_model',
  'ref_audio',
  'ref_text',
  'prompt_lang',
  'voice_profile_id',
  'accent_id',
  'top_k',
  'top_p',
  'temperature',
  'sample_steps',
  'speed',
  'pause_second',
  'mixed_eos_floor',
  'mixed_token_cap',
  'accent_level',
] as const

const config = reactive<Config>({ ...DEFAULT_CONFIG })
const loaded = ref(false)
const saving = ref(false)
const savedAt = ref<number | null>(null)
const loadError = ref('')
/** 最近一次自动保存失败且尚未救回来：界面不能再显示「已自动保存」。 */
const saveFailed = ref(false)
/** 失败后正在等那一次自动重试。 */
const saveRetrying = ref(false)
const toast = useToast()

let hydrating = true
let saveTimer: number | null = null
let retryTimer: number | null = null
let retryCount = 0
let persistedSignature = ''

const SAVE_RETRY_DELAY_MS = 2000
const SAVE_RETRY_LIMIT = 1

const signature = computed(() => AUTOSAVE_KEYS.map((key) => String(config[key] ?? '')).join('\u0001'))
const voiceConfigured = computed(() => Boolean(config.ref_audio?.trim()))

function normalize() {
  config.text_lang = 'zh'
  config.theme = 'workbench'
  if (!ACCENT_OPTIONS.some((option) => option.value === config.accent_level)) {
    config.accent_level = config.auto_lightmid ? 'medium' : 'off'
  }
}

async function loadConfig() {
  try {
    const data = await api.get<Config>('/api/config')
    hydrating = true
    Object.assign(config, data)
    normalize()
    loaded.value = true
    loadError.value = ''
    saveFailed.value = false
    persistedSignature = signature.value
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error)
    toast.error(`读取配置失败：${loadError.value}`)
  } finally {
    hydrating = false
  }
}

function clearRetry() {
  if (retryTimer !== null) {
    window.clearTimeout(retryTimer)
    retryTimer = null
  }
  saveRetrying.value = false
}

async function persistConfig(keepalive = false) {
  if (!loaded.value) return
  clearRetry()
  saving.value = keepalive ? saving.value : true
  try {
    await api.put<Config>('/api/config', { ...config }, { keepalive, timeoutMs: keepalive ? 5000 : 30000 })
    savedAt.value = Date.now()
    persistedSignature = signature.value
    saveFailed.value = false
    retryCount = 0
  } catch (error) {
    saveFailed.value = true
    // 失败后必须自己救一次：650ms 防抖已经过去、saveTimer 也清了，如果用户
    // 不再编辑，这次改动就永远不会写回（pagehide 的 flush 也要看定时器）。
    const willRetry = !keepalive && retryCount < SAVE_RETRY_LIMIT
    if (willRetry) {
      retryCount += 1
      saveRetrying.value = true
      retryTimer = window.setTimeout(() => {
        retryTimer = null
        saveRetrying.value = false
        void persistConfig()
      }, SAVE_RETRY_DELAY_MS)
    }
    const message = error instanceof Error ? error.message : String(error)
    // 同一轮失败只播报一次；自动重试也失败才升级成"需要人处理"。
    toast.error(
      willRetry
        ? `保存配置失败：${message}（${SAVE_RETRY_DELAY_MS / 1000} 秒后自动重试）`
        : `保存配置失败：${message}。改动尚未保存，请检查后端后重新编辑。`,
    )
  } finally {
    saving.value = false
  }
}

function scheduleSave() {
  if (hydrating || !loaded.value) return
  if (signature.value === persistedSignature) {
    // 已与服务器一致（例如用户把刚才的改动撤回去了）：之前的失败提示不再成立。
    saveFailed.value = false
    return
  }
  clearRetry()
  retryCount = 0
  if (saveTimer !== null) window.clearTimeout(saveTimer)
  saveTimer = window.setTimeout(() => {
    saveTimer = null
    void persistConfig()
  }, 650)
}

watch(signature, scheduleSave)

function flushSave(options: { keepalive?: boolean } = {}) {
  clearRetry()
  if (saveTimer !== null) {
    window.clearTimeout(saveTimer)
    saveTimer = null
    void persistConfig(options.keepalive === true)
  }
}

// A 650 ms debounce plus "close the tab" is a data-loss window: the change was
// shown as applied but never reached the server. Internet Explorer and modern
// browsers both fire `pagehide` on unload, and `keepalive` lets the request
// outlive the page.
if (typeof window !== 'undefined') {
  window.addEventListener('pagehide', () => flushSave({ keepalive: true }))
}

export function useConfig() {
  return {
    config,
    loaded,
    saving,
    savedAt,
    saveFailed,
    saveRetrying,
    loadError,
    voiceConfigured,
    loadConfig,
    persistConfig,
    flushSave,
  }
}
