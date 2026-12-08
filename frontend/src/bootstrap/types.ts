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
  /**
   * 后端起不来/还没就绪的原因（中文）。后端反复失败时这是页面唯一的解释来源——
   * 过去 status 只有 ready/port，用户看到全绿 + 灰按钮却没有任何线索。
   */
  error?: string
  /** 连续拉起失败次数（达到上限后不再自动重试，需要人工「重试启动后端」）。 */
  spawn_failures?: number
  /** 后端正在启动（首次加载 10-20 秒），不是失败——前端别把它染成红色。 */
  starting?: boolean
}

export interface BootstrapStatus {
  deps: DepsStatus
  assets: AssetStatus[]
  backend: BackendStatus
  /** 聚合（波形/极简列表共用的真相源）；旧后端缺省时 UI 走回退分支。 */
  agg?: AggStatus
}

/** 聚合状态：总量/速度/ETA/最小进入条件 + 归一后的条目列表。 */
export interface AggStatus {
  /** 总进度百分比（0-100）。 */
  pct: number
  done_bytes: number
  total_bytes: number
  /** 全局速度 MB/s；速度未知为 null。 */
  speed_mbps: number | null
  /** 预计剩余分钟；未知为 null。 */
  eta_min: number | null
  /** 最小进入条件（运行环境 + 必需资产 present + 后端 ready）；唯一权威判定。 */
  enter_ready: boolean
  /** 还没满足进入条件的原因（中文，可行动）；空数组 = 可进入。 */
  blockers?: string[]
  /** 数据根所在卷的剩余字节数（0/缺省 = 未知）。 */
  free_bytes?: number
  /** 归一条目：首项为 deps（运行环境），其后为 assets。 */
  items: AggItem[]
}

/** 聚合条目：deps 与 asset 的归一形状。 */
export interface AggItem {
  key: string
  label: string
  stage: string
  present: boolean
  ok: boolean | null
  got: number
  total: number
  note: string
  error: string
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
