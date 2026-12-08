import type { EnvironmentScanResult, EnvironmentSelectResult } from './types'
import { api } from './client'

// —— 引擎环境：扫描只报告，采纳要显式 ——
//
// 后端把「扫描」和「采纳」拆成两条路由（`/environment/scan` 只读，
// `/environment/select` 落盘），因为检查器里点一次「重新检测」就偷偷改掉
// gpt_sovits_root 会让已导入旧环境的进程拒绝所有合成。前端这里保持同一语义：
// 扫描结果只用于展示候选与推荐，用户点「使用这个环境」才发 select。

/** 扫描本机的 GPT-SoVITS 环境；**只读**，不会改配置。 */
export const scanEnvironments = () => api.post<EnvironmentScanResult>('/api/environment/scan')

/** 采纳一个扫描到的环境（后端只接受扫描发现的候选目录）。 */
export const selectEnvironment = (path: string) =>
  api.post<EnvironmentSelectResult>('/api/environment/select', { path })
