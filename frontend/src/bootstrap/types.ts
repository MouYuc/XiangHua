/**
 * bootstrap 迷你后端的状态契约（docs/DESKTOP_SHELL_THIN_PLAN.md §2.1）。
 *
 * 真相源只有一份：bootstrap 后端的 GET /api/bootstrap/status。
 * 引导页只是该状态的投影，不做任何本地判定（「是否就绪」不在前端猜）。
 */

/** 依赖体检：missing 非空且 stage 非 running 时引导页会自动触发一次安装。 */
export interface DepsStatus {
  /** 缺失的依赖名列表（torch → requirements 的检测结论）。 */
  missing: string[]
  /** 安装阶段：idle（未开跑）/ running（安装中）/ done / error 等后端字符串。 */
  stage: string
  /** 安装过程的日志行（后端持续追加，前端直接展示）。 */
  lines: string[]
  /** 最近一次安装失败的错误信息；无错误为空串（与后端 wire 值一致）。 */
  error: string
}

/** 模型/组件下载项：ffmpeg、whisper、sensevoice、engine。 */
export interface AssetStatus {
  key: string
  label: string
  /** 本机文件已就绪。 */
  present: boolean
  /** 下载阶段：idle / running / done / error。 */
  stage: string
  /** 最近一次下载是否成功（stage=done 时有意义；idle/running 为 null，与后端 wire 值一致）。 */
  ok: boolean | null
  /** 已下载字节数；未开始为 null。 */
  got: number | null
  /** 总字节数；未知为 null。 */
  total: number | null
  /** 备注文案（如镜像、说明）。 */
  note: string | null
  /** 最近一次下载失败的错误信息；无错误为 null。 */
  error: string | null
}

/** 真后端（uvicorn backend.app）的拉起状态。 */
export interface BackendStatus {
  ready: boolean
  /** 后端端口；未拉起为 null。 */
  port: number | null
}

export interface BootstrapStatus {
  deps: DepsStatus
  assets: AssetStatus[]
  backend: BackendStatus
}

/** POST /api/bootstrap/enter 的响应：真后端的可导航地址。 */
export interface EnterResult {
  url: string
}

/**
 * pywebview 桥上引导页需要的壳方法（瘦壳 shell.py 的 js_api）。
 * 页面侧永远通过 window.pywebview.api 访问，调用结果必须 catch 兜底显示。
 */
export interface ShellBridgeApi {
  win_min: () => Promise<unknown>
  win_close: () => Promise<unknown>
  resize_to: (width: number, height: number) => Promise<unknown>
  enter_app: (url: string) => Promise<unknown>
}

declare global {
  interface Window {
    pywebview?: {
      api?: ShellBridgeApi
    }
  }
}
