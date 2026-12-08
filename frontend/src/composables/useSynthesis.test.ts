import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'

const toastSuccess = vi.fn()
const toastError = vi.fn()
const streamClose = vi.fn()

vi.mock('@/lib/api', () => ({
  // The composable branches on `error instanceof ApiError`, so the mock has to
  // expose the real shape rather than a bare object.
  ApiError: class ApiError extends Error {
    status: number
    code: string
    constructor(message: string, status = 0, code = '') {
      super(message)
      this.status = status
      this.code = code
    }
  },
  api: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/lib/synthesisStream', () => ({
  shouldApplySynthesisRevision: (revision: unknown, latest: number) => !Number.isFinite(Number(revision)) || Number(revision) > latest,
  createSynthesisStream: vi.fn(() => ({ close: streamClose })),
}))

vi.mock('./useConfig', () => ({
  useConfig: () => ({
    config: {
      ref_audio: 'ref.wav',
      speed: 1,
      // 后端激活声线卡后会把这些字段写进保存配置；合成请求不得原样回传。
      voice_card_id: 'vc_deleted_card',
      voice_card_version: '2026-10-25.1',
      style_id: 'natural',
    },
    loaded: { value: true },
  }),
}))

vi.mock('./useToast', () => ({
  useToast: () => ({ success: toastSuccess, error: toastError, info: vi.fn() }),
}))

async function setup() {
  vi.resetModules()
  const { api } = await import('@/lib/api')
  const stream = await import('@/lib/synthesisStream')
  const { useSynthesis } = await import('./useSynthesis')
  return { api, stream, synthesis: useSynthesis() }
}

describe('useSynthesis', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    toastSuccess.mockClear()
    toastError.mockClear()
    streamClose.mockClear()
  })

  it('starts a job, tracks it, and applies a completion snapshot', async () => {
    const { api, stream, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-1',
      status: 'running',
      phase: 'generate',
      current: 0,
      total: 1,
      completed: 0,
      current_text: '你好',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
    })

    await synthesis.start('你好')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith('/api/synthesis', expect.objectContaining({ text: '你好' }))
    expect(synthesis.busy.value).toBe(true)
    expect(vi.mocked(stream.createSynthesisStream)).toHaveBeenCalledTimes(1)

    const options = vi.mocked(stream.createSynthesisStream).mock.calls[0][0]
    options.onEvent(JSON.stringify({
      type: 'snapshot',
      snapshot: {
        job_id: 'job-1',
        status: 'done',
        phase: 'done',
        current: 1,
        total: 1,
        completed: 1,
        current_text: '',
        rendered_text: '',
        output_dir: 'out',
        error: '',
        outputs: [{ text: '你好', url: '/api/files/1', error: '', output_index: 0 }],
      },
    }))
    await flushPromises()

    expect(synthesis.busy.value).toBe(false)
    expect(synthesis.outputs.value).toHaveLength(1)
    expect(synthesis.outputs.value[0].url).toBe('/api/files/1')
    expect(toastSuccess).toHaveBeenCalledWith('完成 1/1 条配音。')
    expect(streamClose).toHaveBeenCalled()
  })

  it('does not echo server-managed voice card fields back to the synthesis API', async () => {
    const { api, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-2',
      status: 'done',
      phase: 'done',
      current: 1,
      total: 1,
      completed: 1,
      current_text: '',
      rendered_text: '',
      output_dir: 'out',
      error: '',
      outputs: [],
    })

    await synthesis.start('你好')
    await flushPromises()

    const body = vi.mocked(api.post).mock.calls[0][1] as Record<string, unknown>
    expect(body.text).toBe('你好')
    expect(body.ref_audio).toBe('ref.wav')
    expect('voice_card_id' in body).toBe(false)
    expect('voice_card_version' in body).toBe(false)
    expect('style_id' in body).toBe(false)
  })

  it('keeps the line mapping intact when a single line is retried', async () => {
    const { api, synthesis } = await setup()
    // 三行全部跑完，第二行失败（界面因此显示「重试」）。
    vi.mocked(api.post).mockResolvedValueOnce({
      job_id: 'job-all',
      status: 'done',
      phase: 'done',
      current: 3,
      total: 3,
      completed: 3,
      current_text: '',
      rendered_text: '',
      output_dir: 'out',
      error: '',
      outputs: [
        { text: '第一句', url: '/api/files/a', error: '', output_index: 0 },
        { text: '第二句', url: '', error: '合成失败', output_index: 1 },
        { text: '第三句', url: '/api/files/c', error: '', output_index: 2 },
      ],
    })
    await synthesis.start('第一句\n第二句\n第三句')
    await flushPromises()
    expect(synthesis.generatedLines.value).toEqual(['第一句', '第二句', '第三句'])

    // 只重试第二行。`retry` 只替换 outputs 的一个槽位，所以映射用的键列表
    // 必须保持三行；一旦被缩成一行，其余行全部失配、被重试那行还会解析到
    // outputs[0]（第一句的音频）——这就是回归测试要钉住的行为。
    vi.mocked(api.post).mockResolvedValueOnce({
      job_id: 'job-retry',
      status: 'done',
      phase: 'done',
      current: 1,
      total: 1,
      completed: 1,
      current_text: '',
      rendered_text: '',
      output_dir: 'out',
      error: '',
      outputs: [{ text: '第二句', url: '/api/files/b', error: '', output_index: 0 }],
    })
    await synthesis.retry(1)
    await flushPromises()

    expect(synthesis.generatedLines.value).toEqual(['第一句', '第二句', '第三句'])
    expect(synthesis.outputs.value.map((item) => item.url)).toEqual([
      '/api/files/a',
      '/api/files/b',
      '/api/files/c',
    ])
    expect(synthesis.retryingIndex.value).toBeNull()
  })

  it('rejects empty text without calling the backend', async () => {
    const { api, synthesis } = await setup()
    await synthesis.start('   ')
    expect(api.post).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('请先输入台词。')
  })

  it('recovers when the submit request fails', async () => {
    const { api, synthesis } = await setup()
    vi.mocked(api.post).mockRejectedValue(new Error('显存不足'))

    await synthesis.start('测试')
    await flushPromises()

    expect(synthesis.busy.value).toBe(false)
    expect(toastError).toHaveBeenCalledWith('显存不足')
  })

  it('clears results and stops tracking', async () => {
    const { synthesis } = await setup()
    synthesis.outputs.value = [{
      text: '旧结果',
      rendered_text: '',
      url: '/api/files/old',
      error: '',
      output_index: 0,
      semantic_token_count: 0,
      semantic_frame_rate: 0,
    }]
    synthesis.clearResults()
    expect(synthesis.outputs.value).toHaveLength(0)
    expect(synthesis.job.value).toBeNull()
  })

  // —— P0：生成中点「清空」必须把 busy 收掉 ——
  // clearResults 会 stopTracking（轮询 + SSE 全停），而 busy 只由终态快照 / 404 /
  // 轮询放弃三处清零。此前它不清 busy，于是按钮永久停在「生成中…」、生成按钮
  // 永久禁用，只能重启应用。
  it('clears the busy flag when results are cleared mid-run', async () => {
    const { api, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-live',
      status: 'running',
      phase: 'generating',
      current: 1,
      total: 3,
      completed: 0,
      current_text: '第一句',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
    })

    await synthesis.start('第一句\n第二句\n第三句')
    await flushPromises()
    expect(synthesis.busy.value).toBe(true)
    expect(synthesis.episodeJobId.value).toBe('job-live')

    synthesis.clearResults()

    expect(synthesis.busy.value).toBe(false)
    expect(synthesis.retryingIndex.value).toBeNull()
    expect(synthesis.job.value).toBeNull()
    expect(synthesis.episodeJobId.value).toBe('')
  })

  // —— P1：全失败任务不得伪装成绿色成功 ——
  it('reports an all-failed job as an error instead of a success toast', async () => {
    const { api, stream, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-allfail',
      status: 'running',
      phase: 'generating',
      current: 1,
      total: 3,
      completed: 0,
      current_text: '第一句',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
    })
    await synthesis.start('第一句\n第二句\n第三句')
    await flushPromises()

    const options = vi.mocked(stream.createSynthesisStream).mock.calls[0][0]
    options.onEvent(JSON.stringify({
      type: 'snapshot',
      revision: 9,
      snapshot: {
        job_id: 'job-allfail',
        status: 'done',
        phase: 'done',
        current: 3,
        total: 3,
        completed: 0,
        current_text: '',
        rendered_text: '',
        output_dir: 'out',
        error: '',
        outputs: [
          { text: '第一句', url: '', error: '参考音缺失', output_index: 0 },
          { text: '第二句', url: '', error: '参考音缺失', output_index: 1 },
          { text: '第三句', url: '', error: '参考音缺失', output_index: 2 },
        ],
      },
    }))
    await flushPromises()

    expect(toastSuccess).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('全部 3 句合成失败，原因见行内。')
    expect(synthesis.busy.value).toBe(false)
    expect(synthesis.episodeStatus.value).toBe('done')
    // 没有成功输出 → 不应出现整集导出入口
    expect(synthesis.hasDeliverableOutputs.value).toBe(false)
  })

  // 新后端（2026-12）对全失败任务直接报 failed，消息里带输出目录：同样必须是错误 toast。
  it('reports a failed terminal snapshot as an error, never as success', async () => {
    const { api, stream, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-failed',
      status: 'running',
      phase: 'generating',
      current: 1,
      total: 2,
      completed: 0,
      current_text: '第一句',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
    })
    await synthesis.start('第一句\n第二句')
    await flushPromises()

    const options = vi.mocked(stream.createSynthesisStream).mock.calls[0][0]
    options.onEvent(JSON.stringify({
      type: 'snapshot',
      revision: 4,
      snapshot: {
        job_id: 'job-failed',
        status: 'failed',
        phase: 'failed',
        current: 2,
        total: 2,
        completed: 0,
        current_text: '',
        rendered_text: '',
        output_dir: 'out',
        error: '全部 2 句合成失败，请查看逐句原因。',
        message: '全部 2 句合成失败，输出目录：out',
        outputs: [],
      },
    }))
    await flushPromises()

    expect(toastSuccess).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('全部 2 句合成失败，输出目录：out')
    expect(synthesis.episodeStatus.value).toBe('failed')
    expect(synthesis.hasDeliverableOutputs.value).toBe(false)
  })

  // —— P1：单句重试不得把「整集任务」换掉 ——
  it('keeps the episode job id across a single-line retry', async () => {
    const { api, stream, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValueOnce({
      job_id: 'job-episode',
      status: 'running',
      phase: 'generating',
      current: 1,
      total: 3,
      completed: 0,
      current_text: '第一句',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
    })
    await synthesis.start('第一句\n第二句\n第三句')
    await flushPromises()

    const options = vi.mocked(stream.createSynthesisStream).mock.calls[0][0]
    options.onEvent(JSON.stringify({
      type: 'snapshot',
      revision: 5,
      snapshot: {
        job_id: 'job-episode',
        status: 'done',
        phase: 'done',
        current: 3,
        total: 3,
        completed: 2,
        current_text: '',
        rendered_text: '',
        output_dir: 'out',
        error: '',
        outputs: [
          { text: '第一句', url: '/api/files/a', error: '', output_index: 0 },
          { text: '第二句', url: '', error: '合成失败', output_index: 1 },
          { text: '第三句', url: '/api/files/c', error: '', output_index: 2 },
        ],
      },
    }))
    await flushPromises()
    expect(synthesis.exportJobId.value).toBe('job-episode')
    expect(synthesis.exportJobMismatch.value).toBe(false)

    vi.mocked(api.post).mockResolvedValueOnce({
      job_id: 'job-single-retry',
      status: 'done',
      phase: 'done',
      current: 1,
      total: 1,
      completed: 1,
      current_text: '',
      rendered_text: '',
      output_dir: 'out2',
      error: '',
      outputs: [{ text: '第二句', url: '/api/files/b', error: '', output_index: 0 }],
    })
    await synthesis.retry(1)
    await flushPromises()

    // 导出仍然指向最初那次整集任务，且界面能提示"当前任务已不是整集任务"。
    expect(synthesis.episodeJobId.value).toBe('job-episode')
    expect(synthesis.exportJobId.value).toBe('job-episode')
    expect(synthesis.exportJobMismatch.value).toBe(true)
    expect(synthesis.hasDeliverableOutputs.value).toBe(true)
    expect(synthesis.outputs.value.map((item) => item.url)).toEqual([
      '/api/files/a',
      '/api/files/b',
      '/api/files/c',
    ])
  })

  // —— P2：SSE 语义 token 驱动行内进度，且不得推进快照 revision ——
  it('uses semantic tokens for line progress without starving the polling fallback', async () => {
    const { api, stream, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-stream',
      status: 'running',
      phase: 'generating',
      current: 1,
      total: 2,
      completed: 0,
      current_text: '今天天气真不错',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
    })
    await synthesis.start('今天天气真不错\n我们出去走走吧')
    await flushPromises()
    expect(synthesis.currentLinePercent.value).toBeNull()

    const options = vi.mocked(stream.createSynthesisStream).mock.calls[0][0]
    // 语义 token 事件带着很高的 revision（后端每发一个 token 就把计数器 +1）
    options.onEvent(JSON.stringify({ type: 'semantic_token', output_index: 0, token_index: 40, semantic_frame_rate: 25, revision: 100 }))
    await flushPromises()
    expect(synthesis.currentLinePercent.value).not.toBeNull()
    expect(synthesis.currentLinePercent.value as number).toBeGreaterThan(0)

    // 随后一个 revision 更低的快照必须仍被应用：若 semantic_token 推进了
    // latestRevision，轮询兜底（revision 较小）会被永久丢掉。
    options.onEvent(JSON.stringify({
      type: 'snapshot',
      revision: 7,
      snapshot: {
        job_id: 'job-stream',
        status: 'done',
        phase: 'done',
        current: 2,
        total: 2,
        completed: 2,
        current_text: '',
        rendered_text: '',
        output_dir: 'out',
        error: '',
        outputs: [
          { text: '今天天气真不错', url: '/api/files/1', error: '', output_index: 0 },
          { text: '我们出去走走吧', url: '/api/files/2', error: '', output_index: 1 },
        ],
      },
    }))
    await flushPromises()
    expect(synthesis.busy.value).toBe(false)
    expect(synthesis.outputs.value).toHaveLength(2)
    expect(synthesis.currentLinePercent.value).toBeNull()
  })

  // —— 行级 warning 必须活到界面上（后端为"产出异常短"的行带 warning） ——
  it('keeps the per-line warning so the 时长偏短 state is reachable', async () => {
    const { api, stream, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-warn',
      status: 'running',
      phase: 'generating',
      current: 1,
      total: 1,
      completed: 0,
      current_text: '一句',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
    })
    await synthesis.start('一句')
    await flushPromises()

    const options = vi.mocked(stream.createSynthesisStream).mock.calls[0][0]
    options.onEvent(JSON.stringify({
      type: 'snapshot',
      revision: 3,
      snapshot: {
        job_id: 'job-warn',
        status: 'done',
        phase: 'done',
        current: 1,
        total: 1,
        completed: 1,
        current_text: '',
        rendered_text: '',
        output_dir: 'out',
        error: '',
        outputs: [{ text: '一句', url: '/api/files/w', error: '', output_index: 0, warning: '生成音频只有 0.08s，远短于应有的 2.10s', duration: 0.08 }],
      },
    }))
    await flushPromises()

    expect(synthesis.outputs.value[0].warning).toContain('0.08s')
    expect(synthesis.outputs.value[0].duration).toBe(0.08)
  })

  // —— P2：readback 降级原因必须从快照透传到界面 ——
  it('surfaces the readback availability reported by the snapshot', async () => {
    const { api, stream, synthesis } = await setup()
    vi.mocked(api.post).mockResolvedValue({
      job_id: 'job-readback',
      status: 'running',
      phase: 'generating',
      current: 1,
      total: 1,
      completed: 0,
      current_text: '一句',
      rendered_text: '',
      output_dir: '',
      outputs: [],
      error: '',
      readback: { available: false, attempted: true, reason: 'ImportError: no module named asr_readback' },
    })
    await synthesis.start('一句')
    await flushPromises()

    expect(synthesis.readback.value?.available).toBe(false)
    expect(synthesis.readback.value?.reason).toContain('asr_readback')

    const options = vi.mocked(stream.createSynthesisStream).mock.calls[0][0]
    options.onEvent(JSON.stringify({ type: 'semantic_token', output_index: 0, token_index: 5, semantic_frame_rate: 25, revision: 2 }))
    // 非快照事件不应清掉 readback
    expect(synthesis.readback.value?.available).toBe(false)

    // 收尾：停掉这次跟踪，避免轮询计时器活到测试之外。
    synthesis.clearResults()
  })
})
