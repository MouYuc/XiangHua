import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import BootstrapApp from './BootstrapApp.vue'
import type { BootstrapStatus } from './types'

type BridgeApi = {
  win_min: ReturnType<typeof vi.fn>
  win_close: ReturnType<typeof vi.fn>
  resize_to: ReturnType<typeof vi.fn>
  enter_app: ReturnType<typeof vi.fn>
}

/** 聚合段 mock（融合版契约：rows 唯一真相源）。 */
function mkAgg(
  items: Array<{ key: string; stage: string; present?: boolean; ok?: boolean | null; got?: number; total?: number; error?: string }>,
  pct = 0,
  extra: Partial<NonNullable<BootstrapStatus['agg']>> = {},
): NonNullable<BootstrapStatus['agg']> {
  return {
    pct,
    done_bytes: 0,
    total_bytes: 0,
    speed_mbps: null,
    eta_min: null,
    enter_ready: false,
    blockers: [],
    free_bytes: 0,
    items: items.map((i) => ({
      key: i.key,
      label: i.key,
      stage: i.stage,
      present: i.present ?? false,
      ok: i.ok ?? null,
      got: i.got ?? 0,
      total: i.total ?? 0,
      note: '',
      error: i.error ?? '',
    })),
    ...extra,
  }
}

function makeBridge(): BridgeApi {
  return {
    win_min: vi.fn(async () => ({ ok: true })),
    win_close: vi.fn(async () => ({ ok: true })),
    resize_to: vi.fn(async () => ({ ok: true })),
    enter_app: vi.fn(async () => ({ ok: true })),
  }
}

type World = {
  status: BootstrapStatus
  statusOk: boolean
  installCalls: string[]
  downloadCalls: string[]
  enterCalls: string[]
  retryCalls: string[]
  installPostOk: boolean
}

function installFetch(world: World) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input)
    if (path.includes('/api/bootstrap/status')) {
      return {
        ok: world.statusOk,
        status: world.statusOk ? 200 : 503,
        json: async () => world.status,
        text: async () => 'bootstrap unavailable',
      } as Response
    }
    if (path.includes('/api/bootstrap/deps/install')) {
      world.installCalls.push(path)
      return { ok: world.installPostOk, status: world.installPostOk ? 200 : 500, json: async () => ({}), text: async () => 'boom' } as Response
    }
    if (path.includes('/api/bootstrap/backend/retry')) {
      world.retryCalls.push(path)
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, ready: true, port: 7861, error: '' }),
        text: async () => '',
      } as Response
    }
    if (path.includes('/download')) {
      world.downloadCalls.push(path)
      return { ok: true, status: 200, json: async () => ({}), text: async () => '' } as Response
    }
    if (path.includes('/api/bootstrap/enter')) {
      world.enterCalls.push(path)
      return { ok: true, status: 200, json: async () => ({ url: 'http://127.0.0.1:7860/' }), text: async () => '' } as Response
    }
    throw new Error(`unrouted fetch: ${path}`)
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function asset(key: string, overrides: Partial<BootstrapStatus['assets'][number]> = {}) {
  return { key, label: key, present: false, stage: 'idle', ok: false, got: null, total: null, note: null, error: "", ...overrides }
}

function mountApp(bridge: BridgeApi | null) {
  if (bridge) window.pywebview = { api: bridge }
  const wrapper = mount(BootstrapApp)
  return wrapper
}

async function bootBridge(wrapper: ReturnType<typeof mount>) {
  // connectBridge 首次探针在 150ms（pywebviewready 事件之外的后备轮询）
  await vi.advanceTimersByTimeAsync(150)
  await wrapper.vm.$nextTick()
}

describe('BootstrapApp', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    delete window.pywebview
    document.querySelectorAll('.bh-edge').forEach((el) => el.remove())
  })

  it('deps 缺失且 stage 非 running → 自动 install 只调一次，后续轮询不再重复', async () => {
    const world: World = {
      status: {
        deps: { missing: ['torch'], stage: 'idle', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null },
        agg: mkAgg([{ key: 'deps', stage: 'idle' }]),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)

    // 第一轮 status 触发自动安装
    await vi.advanceTimersByTimeAsync(0)
    expect(world.installCalls).toHaveLength(1)

    // 安装已开跑：status 翻到 running（换新对象以触发响应式），再跑 12+ 轮（12 秒）也不该再发 install
    world.status = {
      ...world.status,
      deps: { ...world.status.deps, stage: 'running' },
      agg: mkAgg([{ key: 'deps', stage: 'running' }], 50),
    }
    await vi.advanceTimersByTimeAsync(12_000)
    await wrapper.vm.$nextTick()
    expect(world.installCalls).toHaveLength(1)
    expect(wrapper.text()).toContain('下载安装中')
  })

  it('deps 自动安装的 POST 失败 → 页面显示失败并给「重试」入口', async () => {
    const world: World = {
      status: {
        deps: { missing: ['torch'], stage: 'idle', lines: ['traceback...'], error: "" },
        assets: [],
        backend: { ready: false, port: null },
        agg: mkAgg([{ key: 'deps', stage: 'idle' }]),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: false,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(world.installCalls).toHaveLength(1)
    expect(wrapper.text()).toContain('失败')
    expect(wrapper.text()).toContain('重试')

    // 人工重试走同一个 POST
    const retry = wrapper.findAll('button').find((b) => b.text() === '重试')
    expect(retry).toBeTruthy()
    await retry!.trigger('click')
    await flushPromises()
    expect(world.installCalls).toHaveLength(2)
  })

  it('backend.ready → 进入按钮点亮；点击 → POST /enter → 桥 enter_app(url)', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: true, port: 7860 },
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const bridge = makeBridge()
    const wrapper = mountApp(bridge)
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    const enterBtn = wrapper.find('#enter')
    expect(enterBtn.attributes('disabled')).toBeUndefined()
    await enterBtn.trigger('click')
    await flushPromises()

    expect(world.enterCalls).toEqual(['/api/bootstrap/enter'])
    expect(bridge.enter_app).toHaveBeenCalledTimes(1)
    expect(bridge.enter_app).toHaveBeenCalledWith('http://127.0.0.1:7860/')
  })

  it('backend 未就绪 → 进入按钮禁用；桥 enter_app 失败 → 兜底显示', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null },
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const bridge = makeBridge()
    bridge.enter_app.mockRejectedValueOnce(new Error('窗口创建失败'))
    const wrapper = mountApp(bridge)
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    expect(wrapper.find('#enter').attributes('disabled')).toBeDefined()

    // 强行满足 ready 后点击（换新对象以触发响应式），桥 reject 必须显示出来
    world.status = { ...world.status, backend: { ready: true, port: 7860 } }
    await vi.advanceTimersByTimeAsync(1_000)
    await wrapper.vm.$nextTick()
    await wrapper.find('#enter').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('窗口创建失败')
  })

  it('assets：present 就绪；idle 给「下载」按钮并 POST 对应 key；running 显示体积进度', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [
          asset('ffmpeg', { present: true, stage: 'done', ok: true }),
          asset('whisper'),
          asset('sensevoice', { stage: 'running', got: 1_073_741_824, total: 3_221_225_472, note: '镜像 A' }),
        ],
        backend: { ready: false, port: null },
        agg: mkAgg([
          { key: 'deps', stage: 'done', present: true, ok: true },
          { key: 'ffmpeg', stage: 'done', present: true, ok: true },
          { key: 'whisper', stage: 'idle' },
          { key: 'sensevoice', stage: 'running', got: 1_073_741_824, total: 3_221_225_472 },
        ]),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    const text = wrapper.text()
    expect(text).toContain('就绪')
    // running 行以体积进度表达状态（琥珀点 + GB），不再有"下载中"字样
    expect(text).toContain('1.00 GB / 3.00 GB')
    // 波形进度存在（进度可视化母题），64 根
    expect(wrapper.findAll('.wave i').length).toBe(64)

    const dl = wrapper.findAll('button').find((b) => b.text() === '下载')
    expect(dl).toBeTruthy()
    await dl!.trigger('click')
    await flushPromises()
    expect(world.downloadCalls).toEqual(['/api/bootstrap/assets/whisper/download'])
  })

  it('status 轮询非 ok → UI 显式显示错误而不是静默；恢复后继续轮询', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null },
      },
      statusOk: false,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('HTTP 503')

    world.statusOk = true
    await vi.advanceTimersByTimeAsync(1_000)
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).not.toContain('HTTP 503')
  })

  it('桥就绪后标题栏按钮经桥调用；桥 reject 时兜底显示', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null },
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const bridge = makeBridge()
    bridge.win_min.mockRejectedValueOnce(new Error('win32 api failed'))
    const wrapper = mountApp(bridge)
    await bootBridge(wrapper)

    await wrapper.find('button[title="最小化"]').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()
    expect(bridge.win_min).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('win32 api failed')

    await wrapper.find('button[title="关闭"]').trigger('click')
    await flushPromises()
    expect(bridge.win_close).toHaveBeenCalledTimes(1)
  })

  it('桥 8 秒未建 → 看门狗文案出现；window.pywebview.api 就绪后清空', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null },
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(null)
    // 精确推进到 8100ms：最后一轮探针在 8100ms，Math.round(8.1)=8 秒
    await vi.advanceTimersByTimeAsync(8_100)
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('已等 8 秒')

    // 桥姗姗来迟：注入后下一轮 150ms 探针应点亮并清空看门狗
    const bridge = makeBridge()
    window.pywebview = { api: bridge }
    await vi.advanceTimersByTimeAsync(200)
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).not.toContain('正在连接壳…（已等')

    // 边缘缩放热区已装上（3 条），且卸载时清理
    expect(document.querySelectorAll('.bh-edge').length).toBe(3)
    wrapper.unmount()
    expect(document.querySelectorAll('.bh-edge').length).toBe(0)
  })

  // ------------------------------------------------ 2026-12-01 审查修复回归

  it('失败的引擎即使 present 也显示失败 + 给「下载」按钮（不再显示已就绪）', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null },
        agg: mkAgg(
          [
            { key: 'deps', stage: 'done', present: true, ok: true },
            // 半个身子下载完的引擎：旧判据 present=True，必须让失败态优先
            { key: 'engine', stage: 'done', present: true, ok: false, error: 'HTTP 404 仓库不存在' },
          ],
          60,
          { pct: 99, blockers: ['引擎 上次下载失败，需要重试'] },
        ),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    const text = wrapper.text()
    expect(text).toContain('下载失败')
    expect(text).not.toContain('已就绪\n')
    const dl = wrapper.findAll('button').find((b) => b.text() === '下载')
    expect(dl).toBeTruthy()
    await dl!.trigger('click')
    await flushPromises()
    expect(world.downloadCalls).toEqual(['/api/bootstrap/assets/engine/download'])
  })

  it('下载成功但本机检不出完整文件（ok=true/present=false）→ 也当问题行并给下载', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: true, port: 7860 },
        agg: mkAgg([
          { key: 'deps', stage: 'done', present: true, ok: true },
          { key: 'engine', stage: 'done', present: false, ok: true },
        ], 100, { enter_ready: false, blockers: ['引擎 尚未就绪'] }),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    expect(wrapper.text()).toContain('下载完成但文件不完整')
    const dl = wrapper.findAll('button').find((b) => b.text() === '下载')
    expect(dl).toBeTruthy()
    expect(wrapper.find('#enter').attributes('disabled')).toBeDefined()
  })

  it('pct=100 但 blocked → 大标题不说「准备就绪」，改为显示 blockers 文案', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: true, port: 7860 },
        agg: mkAgg([{ key: 'deps', stage: 'done', present: true, ok: true }], 100, {
          enter_ready: false,
          blockers: ['引擎下载源未配置（xianghua.conf 缺少 engine_repo），无法下载引擎'],
        }),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    const headline = wrapper.find('.headline').text()
    expect(headline).not.toContain('准备就绪')
    expect(headline).toContain('还有未完成项')
    expect(wrapper.text()).toContain('engine_repo')
    expect(wrapper.find('#enter').attributes('disabled')).toBeDefined()
  })

  it('后端 error 显示在顶栏 + 「重试启动后端」按钮 POST /backend/retry', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null, error: '无可用端口（7860-7868 均被占用且无活后端）' },
        agg: mkAgg([{ key: 'deps', stage: 'done', present: true, ok: true }], 100, {
          enter_ready: false,
          blockers: ['后端未就绪'],
        }),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    expect(wrapper.text()).toContain('无可用端口')
    const retry = wrapper.findAll('button').find((b) => b.text() === '重试启动后端')
    expect(retry).toBeTruthy()
    await retry!.trigger('click')
    await flushPromises()
    expect(world.retryCalls).toEqual(['/api/bootstrap/backend/retry'])
  })

  it('数据根剩余空间不足 → 顶部中文提示 + 禁用「全部下载」', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: false, port: null },
        agg: mkAgg(
          [{ key: 'engine', stage: 'idle' }],
          10,
          { free_bytes: 6 * 1024 ** 3 },   // 只剩 6GB，首启要 17GB
        ),
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const wrapper = mountApp(makeBridge())
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    expect(wrapper.text()).toContain('首次准备至少需要约 17 GB')
    const all = wrapper.findAll('button').find((b) => b.text() === '全部下载')
    expect(all).toBeTruthy()
    expect(all!.attributes('disabled')).toBeDefined()
  })

  it('桥 resolve {ok:false} → 显示壳给的理由（不再静默死点击）', async () => {
    const world: World = {
      status: {
        deps: { missing: [], stage: 'done', lines: [], error: "" },
        assets: [],
        backend: { ready: true, port: 7860 },
      },
      statusOk: true,
      installCalls: [],
      downloadCalls: [],
      enterCalls: [],
      retryCalls: [],
      installPostOk: true,
    }
    installFetch(world)
    const bridge = makeBridge()
    bridge.enter_app.mockResolvedValueOnce({ ok: false, error: '窗口不存在' })
    const wrapper = mountApp(bridge)
    await bootBridge(wrapper)
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.vm.$nextTick()

    await wrapper.find('#enter').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('窗口不存在')
  })
})

