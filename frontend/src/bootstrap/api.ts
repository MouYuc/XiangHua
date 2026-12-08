import type { AssetStatus, BootstrapStatus, DepsStatus, EnterResult } from './types'

/**
 * bootstrap 迷你后端的 HTTP 面。API base = 同源（页面由 bootstrap 后端在
 * http://127.0.0.1:<随机端口>/ 直接服务，无跨域）。
 *
 * spike S1 的教训：fetch().catch() 会吞 HTTP 错误码——所有请求都必须
 * 显式检查 r.ok，失败把错误抛出去送进 UI，不能只 catch。
 */

/** 统一的错误抛出：带状态码与响应片段，方便日志区展示。 */
async function assertOk(r: Response, what: string): Promise<void> {
  if (r.ok) return
  let detail = ''
  try {
    detail = (await r.text()).slice(0, 200)
  } catch {
    // 正文读不到就只报状态码
  }
  throw new Error(`${what}失败（HTTP ${r.status}）${detail ? `：${detail}` : ''}`)
}

export async function fetchStatus(): Promise<BootstrapStatus> {
  const r = await fetch('/api/bootstrap/status')
  await assertOk(r, '状态查询')
  const body = (await r.json()) as BootstrapStatus
  // 契约字段做一次形状收敛，后端字段缺省时不至于把模板渲染炸掉。
  return {
    deps: body.deps ?? { missing: [], stage: 'idle', lines: [], error: null },
    assets: body.assets ?? [],
    backend: body.backend ?? { ready: false, port: null },
    agg: body.agg,
  }
}

/** 依赖安装：POST /api/bootstrap/deps/install（uv pip install torch→requirements）。 */
export async function installDeps(): Promise<DepsStatus | null> {
  const r = await fetch('/api/bootstrap/deps/install', { method: 'POST' })
  await assertOk(r, '依赖安装')
  if (r.status === 204) return null
  const body = (await r.json().catch(() => null)) as ({ ok?: boolean; error?: string }) | null
  // HTTP 200 但 ok:false（如"依赖检测进行中"拒绝盲装）：按失败处理送进 UI
  if (body && body.ok === false) {
    throw new Error(`依赖安装被拒：${body.error ?? '未知原因'}`)
  }
  return (body as DepsStatus | null)
}

/** 资产下载：POST /api/bootstrap/assets/{key}/download（ffmpeg|whisper|sensevoice|engine）。 */
export async function downloadAsset(key: string): Promise<AssetStatus | null> {
  const r = await fetch(`/api/bootstrap/assets/${encodeURIComponent(key)}/download`, {
    method: 'POST',
  })
  await assertOk(r, `下载 ${key}`)
  if (r.status === 204) return null
  const body = (await r.json().catch(() => null)) as ({ ok?: boolean; error?: string }) | null
  if (body && body.ok === false) {
    throw new Error(`下载 ${key} 被拒：${body.error ?? '未知原因'}`)
  }
  return (body as AssetStatus | null)
}

/** 一键全部下载：所有「待下载/上次失败」资产并发开跑（各资产独立线程）。 */
export async function downloadAll(): Promise<{ ok: boolean; started: string[]; skipped: string[] } | null> {
  const r = await fetch('/api/bootstrap/assets/download_all', { method: 'POST' })
  await assertOk(r, '全部下载')
  const body = (await r.json().catch(() => null)) as
    | ({ ok?: boolean; started?: string[]; skipped?: string[] } & Record<string, unknown>)
    | null
  if (body && body.ok === false) {
    throw new Error(`全部下载被拒：${(body as { error?: string }).error ?? '未知原因'}`)
  }
  return (body as { ok: boolean; started: string[]; skipped: string[] } | null)
}

/** 拉起真后端：POST /api/bootstrap/enter → { url }。壳负责开新窗口。 */
export async function enterBackend(): Promise<EnterResult> {
  const r = await fetch('/api/bootstrap/enter', { method: 'POST' })
  await assertOk(r, '进入像话')
  const body = (await r.json()) as { url?: string }
  if (typeof body.url !== 'string' || body.url === '') {
    throw new Error('进入像话失败：后端未返回 url')
  }
  return { url: body.url }
}

/**
 * 人工「重试启动后端」：POST /api/bootstrap/backend/retry。
 * 后端连崩到上限后自动重试会停（防拉起风暴），这是唯一的恢复入口。
 */
export async function retryBackend(): Promise<{ ready: boolean; port: number | null; error?: string }> {
  const r = await fetch('/api/bootstrap/backend/retry', { method: 'POST' })
  await assertOk(r, '重试启动后端')
  const body = (await r.json().catch(() => null)) as
    | { ok?: boolean; error?: string; ready?: boolean; port?: number | null }
    | null
  if (body && body.ok === false) {
    throw new Error(`重试启动后端失败：${body.error ?? '未知原因'}`)
  }
  return { ready: Boolean(body?.ready), port: body?.port ?? null, error: body?.error }
}
