import { afterEach, describe, expect, it, vi } from 'vitest'
import { downloadAsset, enterBackend, fetchStatus, installDeps, retryBackend } from './api'

type FetchHandler = (path: string, init?: RequestInit) => unknown

function stubFetch(handler: FetchHandler) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input)
    const body = handler(path, init)
    if (body instanceof Response) return body
    return { ok: true, status: 200, json: async () => body } as Response
  })
}

function okStatus() {
  return {
    deps: { missing: [], stage: 'done', lines: [], error: null },
    assets: [],
    backend: { ready: true, port: 7860 },
  }
}

describe('bootstrap api', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('fetchStatus 同源 GET /api/bootstrap/status 并返回解析后的契约对象', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, status: 200, json: async () => okStatus() }) as Response)
    vi.stubGlobal('fetch', fetchMock)
    const status = await fetchStatus()
    expect(fetchMock).toHaveBeenCalledWith('/api/bootstrap/status')
    expect(status.backend.ready).toBe(true)
    expect(status.deps.stage).toBe('done')
  })

  it('fetchStatus 对非 ok 响应显式抛错（HTTP 状态码进错误信息）', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503, text: async () => '服务未启动' }) as Response))
    await expect(fetchStatus()).rejects.toThrow('HTTP 503')
    await expect(fetchStatus()).rejects.toThrow('状态查询失败')
  })

  it('fetchStatus 对网络异常原样向上抛（调用方负责 UI 显示）', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('network down') }))
    await expect(fetchStatus()).rejects.toThrow('network down')
  })

  it('fetchStatus 收敛缺失字段，不让模板炸掉', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }) as Response))
    const status = await fetchStatus()
    expect(status.deps.missing).toEqual([])
    expect(status.assets).toEqual([])
    expect(status.backend.ready).toBe(false)
  })

  it('installDeps POST /api/bootstrap/deps/install；非 ok 显式抛错', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }) as Response)
    vi.stubGlobal('fetch', fetchMock)
    await installDeps()
    expect(fetchMock).toHaveBeenCalledWith('/api/bootstrap/deps/install', { method: 'POST' })

    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 500, text: async () => 'pip died' }) as Response))
    await expect(installDeps()).rejects.toThrow('依赖安装失败（HTTP 500）：pip died')
  })

  it('downloadAsset POST /api/bootstrap/assets/{key}/download；非 ok 显式抛错', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }) as Response)
    vi.stubGlobal('fetch', fetchMock)
    await downloadAsset('whisper')
    expect(fetchMock).toHaveBeenCalledWith('/api/bootstrap/assets/whisper/download', { method: 'POST' })

    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 404, text: async () => 'no asset' }) as Response))
    await expect(downloadAsset('engine')).rejects.toThrow('下载 engine失败（HTTP 404）')
  })

  it('enterBackend 返回 { url }；非 ok 或缺 url 均显式抛错', async () => {
    vi.stubGlobal('fetch', stubFetch(() => ({ url: 'http://127.0.0.1:7860/' })))
    const result = await enterBackend()
    expect(result.url).toBe('http://127.0.0.1:7860/')

    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 409, text: async () => 'busy' }) as Response))
    await expect(enterBackend()).rejects.toThrow('进入像话失败（HTTP 409）')

    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ ready: true }) }) as Response))
    await expect(enterBackend()).rejects.toThrow('后端未返回 url')
  })

  it('retryBackend POST /api/bootstrap/backend/retry；ok:false 显式抛错', async () => {
    const fetchMock = stubFetch(() => ({ ok: true, ready: false, port: 7861, error: '后端启动超时' }))
    vi.stubGlobal('fetch', fetchMock)
    const result = await retryBackend()
    expect(fetchMock).toHaveBeenCalledWith('/api/bootstrap/backend/retry', { method: 'POST' })
    expect(result.ready).toBe(false)
    expect(result.error).toBe('后端启动超时')

    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true, status: 200, json: async () => ({ ok: false, error: '无可用端口' }),
    }) as Response))
    await expect(retryBackend()).rejects.toThrow('无可用端口')
  })
})
