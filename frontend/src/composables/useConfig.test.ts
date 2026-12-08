import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

const toastError = vi.fn()

vi.mock('@/lib/api', () => ({
  api: { get: vi.fn(), put: vi.fn() },
}))

vi.mock('./useToast', () => ({
  useToast: () => ({ success: vi.fn(), error: toastError, info: vi.fn() }),
}))

const configPayload = {
  gpt_sovits_root: 'G:\\GPT-SoVITS',
  gpt_model: 's1.ckpt',
  sovits_model: 's2.pth',
  ref_audio: 'ref.wav',
  ref_text: '参考文本',
  text_lang: 'zh',
  prompt_lang: 'zh',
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
  theme: 'focus',
  orb_synthesis_token_color: '#fff',
  orb_settled_color: '#fff',
  orb_playback_token_color: '#fff',
}

async function setup() {
  vi.resetModules()
  const { api } = await import('@/lib/api')
  // `vi.mock` 的工厂对象在 resetModules 之间是复用的：不清调用记录，前一个用例的
  // PUT 次数会算到当前用例头上（本文件只清了 toastError，历史上一直靠"恰好"
  // 每个用例只看自己那一次调用才没暴露）。
  vi.mocked(api.get).mockReset()
  vi.mocked(api.put).mockReset()
  const { useConfig } = await import('./useConfig')
  const store = useConfig()
  return { api, store }
}

describe('useConfig', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    toastError.mockClear()
  })

  it('loads config and normalizes legacy theme/accent values without an immediate save', async () => {
    const { api, store } = await setup()
    vi.mocked(api.get).mockResolvedValue(configPayload)
    await store.loadConfig()

    expect(store.loaded.value).toBe(true)
    expect(store.config.theme).toBe('workbench')
    expect(store.config.ref_audio).toBe('ref.wav')

    await vi.advanceTimersByTimeAsync(800)
    expect(api.put).not.toHaveBeenCalled()
  })

  it('debounces edits and persists once with the new value', async () => {
    const { api, store } = await setup()
    vi.mocked(api.get).mockResolvedValue(configPayload)
    vi.mocked(api.put).mockResolvedValue(configPayload)
    await store.loadConfig()

    store.config.speed = 1.2
    await nextTick()
    await vi.advanceTimersByTimeAsync(400)
    expect(api.put).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(400)
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.put).mock.calls[0][1]).toMatchObject({ speed: 1.2 })
    expect(store.savedAt.value).not.toBeNull()
  })

  it('reports load failures through the toast channel', async () => {
    const { api, store } = await setup()
    vi.mocked(api.get).mockRejectedValue(new Error('连不上后端'))
    await store.loadConfig()

    expect(store.loaded.value).toBe(false)
    expect(store.loadError.value).toBe('连不上后端')
    expect(toastError).toHaveBeenCalledWith('读取配置失败：连不上后端')
  })

  // —— 「自动」不是配置里的值：zh 就是自动，选择器必须从这里派生 ——
  it('derives the language selector key from prompt_lang instead of a local flag', async () => {
    const { promptLangKey } = await import('./useConfig')
    expect(promptLangKey('zh')).toBe('auto')
    expect(promptLangKey('')).toBe('auto')
    expect(promptLangKey(undefined)).toBe('auto')
    expect(promptLangKey('en')).toBe('en')
    expect(promptLangKey('yue')).toBe('yue')
  })

  // —— P2：保存失败必须自己救一次，且不能再显示「已自动保存」 ——
  it('retries a failed autosave once and clears saveFailed after the retry succeeds', async () => {
    const { api, store } = await setup()
    vi.mocked(api.get).mockResolvedValue(configPayload)
    await store.loadConfig()

    vi.mocked(api.put).mockRejectedValueOnce(new Error('连不上后端'))
    store.config.speed = 1.2
    await nextTick()
    await vi.advanceTimersByTimeAsync(700) // 650ms 防抖到期，第一次保存失败

    expect(store.saveFailed.value).toBe(true)
    expect(store.saveRetrying.value).toBe(true)
    expect(store.savedAt.value).toBeNull()
    expect(toastError).toHaveBeenLastCalledWith(expect.stringContaining('2 秒后自动重试'))

    vi.mocked(api.put).mockResolvedValueOnce(configPayload)
    await vi.advanceTimersByTimeAsync(2100) // 自动重试

    expect(api.put).toHaveBeenCalledTimes(2)
    expect(store.saveFailed.value).toBe(false)
    expect(store.saveRetrying.value).toBe(false)
    expect(store.savedAt.value).not.toBeNull()
  })

  it('stops after one retry and asks the user to act when the retry also fails', async () => {
    const { api, store } = await setup()
    vi.mocked(api.get).mockResolvedValue(configPayload)
    await store.loadConfig()

    vi.mocked(api.put).mockRejectedValue(new Error('后端没起来'))
    store.config.speed = 1.2
    await nextTick()
    await vi.advanceTimersByTimeAsync(700)
    await vi.advanceTimersByTimeAsync(2100)
    await vi.advanceTimersByTimeAsync(5000) // 不再有第三次

    expect(api.put).toHaveBeenCalledTimes(2)
    expect(store.saveFailed.value).toBe(true)
    expect(store.saveRetrying.value).toBe(false)
    expect(store.savedAt.value).toBeNull()
    expect(toastError).toHaveBeenLastCalledWith(expect.stringContaining('改动尚未保存'))
  })

  it('does not claim a save happened when a keepalive flush fails', async () => {
    const { api, store } = await setup()
    vi.mocked(api.get).mockResolvedValue(configPayload)
    await store.loadConfig()

    vi.mocked(api.put).mockRejectedValue(new Error('keepalive 失败'))
    store.config.speed = 1.2
    await nextTick()
    store.flushSave({ keepalive: true })
    await vi.advanceTimersByTimeAsync(0)

    expect(store.saveFailed.value).toBe(true)
    expect(store.saveRetrying.value).toBe(false)
    expect(store.savedAt.value).toBeNull()
  })
})
