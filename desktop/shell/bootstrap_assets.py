"""资产下载器（纯模块：不 import pywebview；由瘦壳 / bootstrap 后端共用）。

自 desktop/legacy/app_launcher_v2.py（旧壳已退役）整体平移（2026-11-30，步骤 2）：
_ASSET_SPECS / asset_rows / _download_resumable / _ms_api / _engine_skip /
_install_engine / _install_item / dl_start / dl_status。
断点续传、镜像轮换、ModelScope 引擎下载、占位 blob 容错、跳过清单——逻辑逐行保持；
差异仅有两处接线：
  * 路径常量经 configure(ShellConfig) 注入（原为模块级 conf 推导）；
  * 日志经 log 钩子注入（原为写 PREVIEW_DIR/shell.log）。
"""

import json
import os
import shutil
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from bootstrap_config import ShellConfig

#: 下载项：label / 目标结构 / (url, 相对文件名)。目标结构与 backend 解析逻辑对齐。
ASSET_SPECS: dict[str, dict] = {
    "ffmpeg": {
        "label": "ffmpeg（MP3/整集拼接/媒体入库）",
        "kind": "zip",
        "urls": (
            "https://ghfast.top/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
            "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
        ),
        "dest": None,  # 下载到临时 zip，解压成员 → <root>\\bin
        "members": {"ffmpeg.exe", "ffprobe.exe"},
        "required_bytes": 50 * 1024 * 1024,
    },
    "whisper": {
        "label": "Whisper large-v3（转写/读回，约 2.9GB）",
        "kind": "files",
        "base": "https://hf-mirror.com/Systran/faster-whisper-large-v3/resolve/main",
        "mirror": "https://huggingface.co/Systran/faster-whisper-large-v3/resolve/main",
        "dest_dir": None,  # configure 后按 data_home 计算
        "files": ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json", "vocabulary.json"),
    },
    "sensevoice": {
        "label": "SenseVoiceSmall（读回判定，约 0.9GB）",
        "kind": "files",
        "base": "https://hf-mirror.com/FunAudioLLM/SenseVoiceSmall/resolve/main",
        "mirror": "https://modelscope.cn/models/iic/SenseVoiceSmall/resolve/master",
        "dest_dir": None,
        "files": ("model.pt", "config.yaml", "am.mvn", "tokens.json",
                  "chn_jpn_yue_eng_ko_spectok.bpe.model", "configuration.json"),
    },
}

_CFG: ShellConfig | None = None
_log_hook = None
_DL_STATE: dict[str, dict] = {}
_DL_LOCK = threading.Lock()

#: 资产站会 403 掉默认的 ``Python-urllib/3.x`` UA（2026-12-01 实测 hf-mirror：
#: 不带 UA 一律 403、带浏览器 UA 立刻 200）。Whisper 那 4 个小文件因此每次都
#: 失败，而大文件在别的路径上是好的——现象就是「点下载没反应」。
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

#: 引擎「装完」标记：_install_engine 把清单里 293 个文件全部落位后才写。
#: 判据必须能区分「权重先到、其余还在下」——ModelScope 清单按上传顺序下发，
#: s1v3/s2Gv2Pro 落在前 140 个文件里；只看它们会让 82% 的引擎显示「已就绪」
#: 并放行进入（R4 空白机 e2e 抓到：进入后预热 ModuleNotFoundError: No module
#: named 'utils'）。
ENGINE_MARKER = ".download-complete"
#: 标记 + 这几个文件同时存在才算就绪（防「标记还在、树被删/被隔离」）；
#: 它们在下载早期就会出现，所以**不能**单独当完整判据（见 engine_present）。
ENGINE_SANITY_FILES: tuple[tuple[str, ...], ...] = (
    ("GPT_SoVITS", "TTS_infer_pack", "TTS.py"),
    ("GPT_SoVITS", "pretrained_models", "s1v3.ckpt"),
    ("GPT_SoVITS", "pretrained_models", "v2Pro", "s2Gv2Pro.pth"),
)

#: 停滞看门狗：连接建立超过 STALL_SECONDS 后，平均速率低于 STALL_MIN_RATE 即判停滞。
#: 只看「有没有新字节」不够：涓流连接（每几秒几 KB）能让 read1 永不超时、socket
#: timeout 永不触发，进度定格却一直在"下载"。判定停滞只是关掉当前连接重试
#: （.part 断点续传不丢字节），所以宁可严格——但要低于「慢速但可用」的带宽
#: （32KB/s ≈ 256kbps），避免把慢网络误杀。
STALL_SECONDS = 90
STALL_MIN_RATE = 32 * 1024

#: 浏览器 UA 与分段能力记忆：同一会话里已证明不支持 Range 的主机不再先失败一轮。
_NO_SEGMENT_HOSTS: set[str] = set()


class RangeUnsupported(RuntimeError):
    """源站对 Range 请求回了非 206（剥 Range 的代理/CDN）：可以安全回落单连接。"""


class DownloadStalled(RuntimeError):
    """连接长时间没有有效进展（涓流/代理保活）：关闭后按断点续传重试。"""


class _StallGuard:
    """下载停滞看门狗（速率口径，见 STALL_SECONDS / STALL_MIN_RATE）。"""

    def __init__(self, limit: float = STALL_SECONDS, min_rate: int = STALL_MIN_RATE) -> None:
        self.limit = limit
        self.min_rate = min_rate
        self._start = time.monotonic()
        self._total = 0

    def feed(self, n: int) -> None:
        self._total += n

    def check(self) -> None:
        elapsed = time.monotonic() - self._start
        if elapsed >= self.limit and self._total / elapsed < self.min_rate:
            raise DownloadStalled(
                f"下载停滞：{int(elapsed)} 秒只收到 {self._total} 字节"
                f"（低于 {self.min_rate // 1024} KB/s），正在重试"
            )


class _ProgressView(dict):
    """单文件下载的临时进度视图：自己收单文件进度，同时把累计值镜像进 sink。

    多文件资产（引擎 294 个文件、whisper 5 个文件）此前共用一个 state 给每个
    文件下载，单文件一开跑就把累计进度覆盖成"当前文件进度"——行内体积与总进度
    每隔一个文件就掉回 0（2026-12-01 审查 P1）。这里把两件事拆开：
      * got：sink["got"] = base + 本文件已收字节（只增不减）；
      * total：mirror_total=True 时 sink["total"] = base_total + 本文件已知总量，
        否则由调用方自己维护（引擎=清单总大小）。
    """

    def __init__(self, sink: dict, base: int = 0, base_total: int = 0,
                 mirror_total: bool = False) -> None:
        super().__init__(got=0, total=0)
        self.sink = sink
        self.base = base
        self.base_total = base_total
        self.mirror_total = mirror_total

    def __setitem__(self, key: str, value: int) -> None:
        super().__setitem__(key, value)
        if key == "got":
            self.sink["got"] = self.base + int(value)
        elif key == "total" and self.mirror_total:
            self.sink["total"] = self.base_total + int(value)


def _request(url: str, headers: dict[str, str] | None = None) -> urllib.request.Request:
    """带浏览器 UA 的请求构造器；资产下载统一走这里，别再裸建 Request。"""
    req = urllib.request.Request(url)
    req.add_header("User-Agent", _USER_AGENT)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    return req


class _Redirect308Handler(urllib.request.HTTPRedirectHandler):
    """让 urllib 也跟随 308。

    Python 3.10 的 ``HTTPRedirectHandler`` 只处理 301/302/303/307——hf-mirror 现在对
    绝大多数文件返回 ``308 Permanent Redirect``（跳到 huggingface.co），不跟随就会把
    “镜像可用”误判成 ``HTTP Error 308``，whisper/SenseVoice 的小文件因此必失败。
    308 对 GET 的语义与 307 相同（保留方法、跟随 Location），但父类的
    ``redirect_request`` 会按 code 白名单拒绝 308，所以先把 code 归一成 307 再交给父类。
    """

    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code == 308:
            code = 307
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(req: urllib.request.Request, timeout: float):
    """每次请求重建 opener（而不是模块级缓存）。

    ``build_opener`` 会在**构建那一刻**把代理设置快照进 ProxyHandler：模块级缓存
    的话，用户中途关掉梯子/改代理后，所有请求会继续打向已死的 127.0.0.1:7890，
    报 ``WinError 10061 由于目标计算机积极拒绝``，且只能重启应用才恢复（R4 空白机
    e2e 实际撞到：关梯子后引擎重试永远失败，直连却是好的）。每次重建让新的
    HTTP(S)_PROXY / 系统代理立刻生效，点「下载」重试即可续上。
    """
    return urllib.request.build_opener(_Redirect308Handler).open(req, timeout=timeout)


def configure(cfg: ShellConfig, log_hook=None) -> None:
    """注入配置与日志宿主；多次调用以最后一次为准（宿主进程内单次语义）。"""
    global _CFG, _log_hook
    _CFG = cfg
    ASSET_SPECS["whisper"]["dest_dir"] = (
        cfg.data_home / ".guangpu_webui" / "models" / "models" / "Systran--faster-whisper-large-v3"
    )
    ASSET_SPECS["sensevoice"]["dest_dir"] = (
        cfg.data_home / ".guangpu_webui" / "models" / "models" / "iic--SenseVoiceSmall" / "snapshots" / "master"
    )
    _log_hook = log_hook or (lambda _msg: None)


def _log(msg: str) -> None:
    if _log_hook is not None:
        try:
            _log_hook(msg)
        except Exception:  # noqa: BLE001 - 日志宿主故障不拖垮下载
            pass


def _safe(fn, default):
    """路径检查的统一兜底：OSError（含 Win11 24H2 junction 穿越拒绝 WinError 448）
    都吞掉返回缺省值——体检与下载状态绝不能因单点路径异常崩掉。"""
    try:
        return fn()
    except OSError:
        return default


def _fmt_gb(n: int) -> str:
    return f"{n / (1024 ** 3):.2f} GB"


def _dir_size(path: Path) -> int:
    total = 0
    for base, _dirs, files in os.walk(path, onerror=lambda _e: None):
        for name in files:
            try:
                total += (Path(base) / name).stat().st_size
            except OSError:
                pass
    return total


def write_engine_marker(root: Path) -> bool:
    """写引擎完成标记（原子替换）；写失败返回 False，不影响下载本身。"""
    try:
        root.mkdir(parents=True, exist_ok=True)
        files = sum(1 for path in root.rglob("*") if path.is_file())
        payload = json.dumps(
            {"files": files, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, ensure_ascii=False
        )
        tmp = root / (ENGINE_MARKER + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(root / ENGINE_MARKER)
        return True
    except OSError:
        return False


def engine_present(root: Path) -> bool:
    """引擎是否**完整落位（下载已完成）**——唯一判据是完成标记。

    为什么不再用「权重齐 / 结构齐」：ModelScope 清单按上传顺序下发，权重落在前
    140 个文件里；只看它们会让 82% 的引擎显示「已就绪」并放行进入，随后预热
    ``ModuleNotFoundError: No module named 'utils'``（R4 空白机 e2e 抓到）。
    也不能用「结构齐 + 无残片」兜旧安装：下载器是按文件串行落盘的，两次文件之间
    被杀就一个残片都没有，照样是半截引擎（e2e 实际撞到：175/293 个文件、0 残片）。

    旧版本下好的完整安装没有标记，会先显示未就绪；引导页会把「引擎目录已有内容但
    没有完成标记」视为待续传（``resume_candidates``），自动跑一遍清单核对——已完整
    的文件按大小跳过，秒级补写标记，不会重下 7.6GB。
    """
    if not _safe(lambda: (root / ENGINE_MARKER).is_file(), False):
        return False
    # 标记之外再核几份最小文件：防「标记还在、树被删/被杀软隔离」的假就绪。
    return _safe(
        lambda: all(root.joinpath(*parts).is_file() for parts in ENGINE_SANITY_FILES),
        False,
    )


def _engine_needs_verify(root: Path) -> bool:
    """引擎目录已有内容但缺完成标记：值得自动跑一遍清单核对/续传。"""
    try:
        if (root / ENGINE_MARKER).is_file() or not root.is_dir():
            return False
        for child in root.iterdir():
            if child.is_file() or child.is_dir():
                return True
        return False
    except OSError:
        return False


def free_bytes(path: Path) -> int:
    """数据根所在卷的剩余空间（路径不存在时向上找已存在的祖先；失败返回 0）。"""
    target = path
    while not _safe(target.exists, False) and target != target.parent:
        target = target.parent
    try:
        return int(shutil.disk_usage(target).free)
    except OSError:
        return 0


def asset_target(key: str) -> Path | None:
    """资产的落点（目录或文件），用于残片扫描与磁盘占用统计；无落点返回 None。"""
    spec = ASSET_SPECS.get(key)
    if spec is None:
        if _CFG is not None and key == "engine" and _CFG.engine_repo:
            return _CFG.data_home / "GPT-SoVITS"
        return None
    if spec["kind"] == "zip":
        return _CFG.data_home / "downloads" / "ffmpeg.zip" if _CFG is not None else None
    if spec["kind"] == "modelscope":
        return _CFG.data_home / "GPT-SoVITS" if _CFG is not None else None
    return spec.get("dest_dir")


def cleanup_parts(dest: Path) -> int:
    """删掉 dest 的全部临时残片（.part / .partN / .assembling），返回删除字节数。

    单连接用 ``dest.part``、分段用 ``dest.part0..N``——两套命名互不识别，成功后
    必须按前缀一次清干净，否则数据根里会留下 GB 级残片（2026-12-01 审查 P2）。
    """
    removed = 0
    for leftover in dest.parent.glob(dest.name + ".*"):
        if leftover == dest or not leftover.is_file():
            continue
        mark = leftover.name[len(dest.name):]
        if not (mark.startswith(".part") or mark == ".assembling"):
            continue
        try:
            removed += leftover.stat().st_size
            leftover.unlink()
        except OSError:
            pass
    return removed


def part_residue(dest: Path) -> int:
    """dest 现存临时残片的字节数（0 = 没有可续传的进度）。"""
    total = 0
    for leftover in dest.parent.glob(dest.name + ".*"):
        if leftover == dest or not leftover.is_file():
            continue
        mark = leftover.name[len(dest.name):]
        if not (mark.startswith(".part") or mark == ".assembling"):
            continue
        total += _safe(lambda p=leftover: p.stat().st_size, 0)
    return total


def resume_candidates() -> list[str]:
    """上次会话下到一半、本会话还没起跑、值得自动续传/核对的资产。

    用来自动续传——引导页副标题承诺「下次开机从断点继续」，此前只有人工点
    「下载」才会续（2026-12-01 审查 P2）。引擎额外按「目录已有内容但缺完成标记」
    判定：下载器按文件串行落盘，两次文件之间被杀时一个 .part 都没有（e2e 实际
    撞到 175/293 个文件、0 残片），只看残片会漏掉这种半截引擎。
    """
    rows = asset_rows()
    try:
        status = {row["key"]: row for row in dl_status()}
    except Exception:  # noqa: BLE001 - 状态算不出就不自动续传
        return []
    found: list[str] = []
    for key in rows:
        row = status.get(key)
        if row is None or row["present"] or row["stage"] != "idle":
            continue
        spec = rows[key]
        if spec["kind"] == "modelscope":
            root = _CFG.data_home / "GPT-SoVITS" if _CFG is not None else None
            if root is not None and _engine_needs_verify(root):
                found.append(key)
            continue
        if spec["kind"] == "zip":
            target = asset_target(key)
            if target is not None and part_residue(target) > 0:
                found.append(key)
            continue
        dest_dir: Path = spec["dest_dir"]
        if any(part_residue(dest_dir / name) > 0 for name in spec["files"]):
            found.append(key)
    return found


def _friendly_error(exc: BaseException) -> str:
    """下载失败的中文行内提示（错误原文仍保留在末尾，便于排障）。"""
    text = str(exc) or exc.__class__.__name__
    errno = getattr(exc, "errno", None)
    if errno == 28 or "No space left" in text:
        return f"磁盘空间不足（{text}）。请清理数据根所在磁盘后点「下载」续传"
    if isinstance(exc, DownloadStalled):
        return f"{text}。点「下载」从断点续传"
    if isinstance(exc, urllib.error.HTTPError):
        return f"服务器返回 HTTP {exc.code}：{text}"
    if isinstance(exc, urllib.error.URLError):
        return f"网络不可用：{text}"
    return text


def asset_rows() -> dict[str, dict]:
    """下载项注册表：引擎项仅在配置了 engine_repo 时出现。"""
    assert _CFG is not None, "configure() 未调用"
    rows = dict(ASSET_SPECS)
    if _CFG.engine_repo:
        rows["engine"] = {
            "label": f"引擎 GPT-SoVITS（ModelScope {_CFG.engine_repo}，约 7.6GB）",
            "kind": "modelscope",
        }
    return rows


# ---------------------------------------------------------------- 断点续传

def download_resumable(url: str, dest: Path, state: dict, chunk: int = 8 * 1024 * 1024) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    done = part.stat().st_size if part.is_file() else 0
    total_header = None
    req = _request(url)
    if done:
        req.add_header("Range", f"bytes={done}-")
    guard = _StallGuard()
    with _open(req, 60) as resp:
        # 服务器不支持 Range 时会返回 200 全量：放弃续传，从零重写，避免错位拼接。
        if done and getattr(resp, "status", 200) != 206:
            done = 0
            state["got"] = 0
        total_header = int(resp.headers.get("Content-Length", 0)) + done
        with open(part, "ab" if done else "wb") as fh:
            while True:
                # read1 = 单次系统读即返回；read(chunk) 会等到凑满整块，
                # 涓流连接能让它挂住几分钟（实测 s1v3.ckpt 卡死）。
                block = resp.read1(chunk) if hasattr(resp, "read1") else resp.read(chunk)
                if not block:
                    break
                fh.write(block)
                done += len(block)
                state["got"] = done
                state["total"] = total_header or done
                guard.feed(len(block))
                guard.check()   # 停滞 → DownloadStalled，外层按 .part 续传重试
    if total_header and done < total_header:
        raise RuntimeError(f"下载不完整 {done}/{total_header}")
    part.replace(dest)
    cleanup_parts(dest)   # 清掉另一条路径留下的 .partN/.assembling（成功后不该再有残片）
    state["got"] = done
    state["total"] = done


# ---------------------------------------------------------------- 多连接分段下载

#: 单文件分段连接数（源站对单连接限速时，多连接并发可提速数倍）；
#: XIANGHUA_DL_CONNECTIONS 可调。小于此字节数的文件直接走单连接。
DL_CONNECTIONS = max(1, min(12, int(os.environ.get("XIANGHUA_DL_CONNECTIONS", "6") or 6)))
SEGMENT_MIN_BYTES = 64 * 1024 * 1024


def _probe_total(url: str) -> int:
    """取文件总大小（Range: bytes=0-0 探针的 Content-Range 总长；失败返回 0）。"""
    req = _request(url, {"Range": "bytes=0-0"})
    try:
        with _open(req, 30) as resp:
            cr = resp.headers.get("Content-Range", "")
            if "/" in cr:
                tail = cr.rsplit("/", 1)[1].strip()
                if tail.isdigit():
                    return int(tail)
            return int(resp.headers.get("Content-Length", 0) or 0)
    except Exception:  # noqa: BLE001 - 探针失败 → 回落单连接
        return 0


def download_segmented(url: str, dest: Path, state: dict,
                       connections: int = DL_CONNECTIONS,
                       chunk: int = 8 * 1024 * 1024,
                       total: int | None = None) -> None:
    """单文件 N 连接分段下载（每段独立 .part 断点续传，完成后拼接落位）。

    任何一段拿不到 206 → 抛 RangeUnsupported，由 download_auto 回落单连接
    （此前注释声称会回落、代码其实直接抛错，2026-12-01 审查 P1）。
    进度：state["got"] = 各段已收字节之和（多线程下逐 chunk 聚合）。
    """
    from concurrent.futures import ThreadPoolExecutor

    if total is None:
        total = _probe_total(url)
    if total < SEGMENT_MIN_BYTES:
        return download_resumable(url, dest, state)
    n = max(1, min(connections, total // (16 * 1024 * 1024) or 1))
    seg_size = total // n
    bounds = [(i * seg_size, (total - (n - 1 - i) * 0) if i == n - 1 else (i + 1) * seg_size)
              for i in range(n)]
    bounds = [(s, e) for s, e in bounds]

    part_files = [dest.with_suffix(dest.suffix + f".part{i}") for i in range(n)]
    agg_lock = threading.Lock()

    def part_done(i: int) -> int:
        return part_files[i].stat().st_size if part_files[i].is_file() else 0

    def update_state() -> None:
        with agg_lock:
            state["got"] = sum(part_done(i) for i in range(n))
            state["total"] = total

    def worker(i: int) -> None:
        start, end = bounds[i]  # end 含头不含尾
        done = part_done(i)
        if done >= end - start:
            return
        req = _request(url, {"Range": f"bytes={start + done}-{end - 1}"})
        # 每段独占一条连接，速率上限是总带宽的 1/n，看门狗阈值同比缩放
        guard = _StallGuard(min_rate=max(8 * 1024, STALL_MIN_RATE // n))
        with _open(req, 60) as resp:
            if getattr(resp, "status", 200) != 206:
                raise RangeUnsupported(f"段 {i} 源站不支持 Range（HTTP {getattr(resp, 'status', '?')}）")
            with open(part_files[i], "ab" if done else "wb") as fh:
                while True:
                    block = resp.read1(chunk) if hasattr(resp, "read1") else resp.read(chunk)
                    if not block:
                        break
                    fh.write(block)
                    done += len(block)
                    update_state()
                    guard.feed(len(block))
                    guard.check()
        if done < end - start:
            raise RuntimeError(f"段 {i} 下载不完整 {done}/{end - start}")

    update_state()
    with ThreadPoolExecutor(max_workers=n) as pool:
        errors = list(pool.map(lambda i: worker(i), range(n)))  # None = 成功
    failures = [e for e in errors if e is not None]
    if failures:
        # 保留各段 .part（断点续传），抛出首个错误
        raise failures[0]

    # 拼接落位（临时文件 → 原子替换）
    tmp = dest.with_suffix(dest.suffix + ".assembling")
    with open(tmp, "wb") as out:
        for pf in part_files:
            with open(pf, "rb") as src:
                shutil.copyfileobj(src, out, 1024 * 1024)
    tmp.replace(dest)
    cleanup_parts(dest)   # 段文件 + 可能存在的 .part 一并清掉
    state["got"] = total
    state["total"] = total


def download_auto(url: str, dest: Path, state: dict) -> None:
    """下载入口路由：源站支持 Range 且文件够大 → 分段多连接；否则单连接续传。

    回落保证：分段路径拿不到 206（源站/代理剥掉 Range）时**必须**回落到
    单连接——单连接对 200 全量响应有正确的重写处理。同一会话里已证明不支持
    分段的 host 先记住，后续文件不再白失败一轮。
    """
    host = urlsplit(url).netloc.lower()
    if host and host in _NO_SEGMENT_HOSTS:
        return download_resumable(url, dest, state)
    total = _probe_total(url)
    if total < SEGMENT_MIN_BYTES:
        return download_resumable(url, dest, state)
    try:
        return download_segmented(url, dest, state, total=total)
    except RangeUnsupported as exc:
        if host:
            _NO_SEGMENT_HOSTS.add(host)
        _log(f"{host or url} 不支持分段下载（{exc}），回落单连接")
        # 分段可能已落下 .partN：清掉再走单连接，避免两套残片混在一起
        cleanup_parts(dest)
        return download_resumable(url, dest, state)


def _ms_api(repo: str, path: str = "repo/files") -> dict:
    url = f"https://modelscope.cn/api/v1/models/{repo}/{path}" + ("?Recursive=true" if "files" in path else "")
    with _open(_request(url), 30) as resp:
        return json.loads(resp.read().decode("utf-8"))


#: 引擎包内与运行无关的上游杂项：不下发给用户（仓库里留着不影响）。
#: 保守原则——只排除确认无用的，宁可多带也别误伤。
_ENGINE_SKIP_EXACT = {
    "1791710537.680188.pth",      # 上游遗留孤儿权重，906MB，运行不加载
    "Colab-Inference.ipynb", "Colab-WebUI.ipynb",
    "webui.py", "api.py", "api_v2.py", "go-webui.bat", "go-webui.ps1",
    "install.ps1", "install.sh", "docker_build.sh", "docker-compose.yaml",
    "Dockerfile", ".dockerignore", ".pre-commit-config.yaml",
    "requirements.txt", "extra-req.txt", "weight.json",
}


def _engine_skip(rel: str) -> bool:
    parts = rel.split("/")
    if parts[0] in {".github", "Docker", "docs", "TEMP"}:
        return True
    name = parts[-1]
    if name.startswith("Colab-") or name.endswith(".ipynb"):
        return True
    return rel in _ENGINE_SKIP_EXACT or name in _ENGINE_SKIP_EXACT


def _install_engine(spec: dict, state: dict) -> None:
    """从 ModelScope 仓库拉引擎文件清单（Range 断点续传，逐文件落位）。"""
    assert _CFG is not None
    repo = _CFG.engine_repo
    if not repo:
        raise RuntimeError("未配置 engine_repo（xianghua.conf 或 XIANGHUA_ENGINE_REPO）")
    payload = _ms_api(repo)
    files = (payload.get("Data") or {}).get("Files") or []
    # 仓库根 = 引擎目录内容（modelscope upload 目录时按内容上传，无包裹层）；
    # 个别目录占位 blob 下载会 404，逐文件容错跳过，最终以下载清单为准。
    blobs = [f for f in files
             if f.get("Type") == "blob"
             and not _engine_skip(str(f.get("Path", "")).replace("\\", "/"))]
    if not blobs:
        raise RuntimeError(f"仓库 {repo} 未列出可下载文件（检查仓库名与可见性）")
    root = _CFG.data_home / "GPT-SoVITS"
    skipped = 0
    # 累计进度的真相只有这两个变量：单文件下载走 _ProgressView，绝不覆盖它们
    # （此前共用一个 state，每切一个文件行内体积就掉回 0，294 个文件退 294 次）。
    all_total = sum(int(x.get("Size") or 0) for x in blobs)
    downloaded = 0
    state["got"] = 0
    state["total"] = all_total
    for index, f in enumerate(blobs):
        rel = str(f.get("Path", "")).replace("\\", "/")
        size = int(f.get("Size") or 0)
        target = root / rel
        state["note"] = f"{rel}（{index + 1}/{len(blobs)}）"
        if not (target.is_file() and target.stat().st_size == size):
            target.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={urllib.request.quote(rel)}"
            # 单文件进度镜像进累计 got；total 恒为清单总大小（不让单文件覆盖）
            progress = _ProgressView(state, base=downloaded)
            last_exc: Exception | None = None
            for _attempt in range(3):  # 断点续传重试：.part 已有进度，Range 接着传
                try:
                    download_auto(url, target, progress)
                    last_exc = None
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:  # 目录占位 blob，跳过
                        skipped += 1
                        last_exc = None
                        break
                    last_exc = exc
                    time.sleep(3)
                except Exception as exc:  # noqa: BLE001 - 涓流卡死/断网，续传重试
                    last_exc = exc
                    time.sleep(3)
            if last_exc is not None:
                raise last_exc
        downloaded += size
        state["got"] = downloaded   # 只增不减：总进度按清单累计，不跟单文件进度走
        state["total"] = all_total
    if skipped:
        _log(f"引擎下载跳过 {skipped} 个占位 blob")
    # 全部文件落位后才写完成标记：engine_present() 只看它（外加旧安装的结构回落），
    # 这样「权重先到、其余在传」的半截状态不会被当成已就绪放行进入。
    if not write_engine_marker(root):
        _log("引擎文件已下完，但完成标记写入失败（下次启动会重新核对结构）")
    state["note"] = "引擎就绪"


def _install_item(key: str) -> None:
    spec = asset_rows()[key]
    state = _DL_STATE[key]
    assert _CFG is not None
    try:
        if spec["kind"] == "modelscope":
            _install_engine(spec, state)
        elif spec["kind"] == "zip":
            zip_path = _CFG.data_home / "downloads" / "ffmpeg.zip"
            zip_path.parent.mkdir(parents=True, exist_ok=True)
            last_error = None
            for url in spec["urls"]:
                try:
                    download_auto(url, zip_path, state)
                    last_error = None
                    break
                except Exception as exc:  # noqa: BLE001 - 换镜像续传
                    last_error = exc
                    state["note"] = f"镜像重试：{_friendly_error(exc)}"
            if last_error is not None:
                raise last_error
            _CFG.bin_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path) as zf:
                for member in zf.namelist():
                    name = Path(member).name
                    if name in spec["members"]:
                        (_CFG.bin_dir / name).write_bytes(zf.read(member))
            zip_path.unlink(missing_ok=True)
        else:
            dest_dir: Path = spec["dest_dir"]
            # 逐文件也用临时进度视图 + 独立累计：否则 whisper 的 model.bin（2.9GB）
            # 下完后，后面 4 个小文件会把 state 覆盖成"0%"，行内进度倒退。
            completed = 0
            state["got"] = 0
            state["total"] = 0
            for name in spec["files"]:
                target = dest_dir / name
                if not target.is_file():
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    state["note"] = name
                    last_error = None
                    progress = _ProgressView(state, base=completed, base_total=completed,
                                             mirror_total=True)
                    for base in (spec["base"], spec.get("mirror")):
                        if not base:
                            continue
                        try:
                            download_auto(f"{base}/{name}", target, progress)
                            last_error = None
                            break
                        except Exception as exc:  # noqa: BLE001
                            last_error = exc
                            state["note"] = f"{name} 镜像重试：{_friendly_error(exc)}"
                    if last_error is not None:
                        raise last_error
                # _safe 收的是「可调用对象」，传 target.stat().st_size 会把 int 当函数调用
                # （TypeError: 'int' object is not callable）——多文件资产（whisper/SenseVoice）
                # 下完第一个大文件后必炸，被 R4 空白机 e2e 抓到。
                completed += _safe(lambda: target.stat().st_size, 0)
                state["got"] = completed
                state["total"] = completed
        with _DL_LOCK:
            state["stage"] = "done"
            state["ok"] = True
    except Exception as exc:  # noqa: BLE001
        with _DL_LOCK:
            state["stage"] = "done"
            state["ok"] = False
            # 行内提示要能看懂：中文归因 + 原文尾部（此前是英文异常直出）
            state["error"] = _friendly_error(exc)


def dl_start(key: str) -> None:
    rows = asset_rows()
    if key not in rows:
        return
    with _DL_LOCK:
        state = _DL_STATE.get(key)
        # 运行中与「已成功」都幂等返回；失败（stage=done 且 ok=False）必须允许重跑
        # ——否则首启网络失败后，引导页那枚「下载」按钮是死点击（2026-11-30 审计）。
        # 重跑不丢进度：download_resumable 按 .part 已有字节续传。
        if state and (state["stage"] == "running" or (state["stage"] == "done" and state["ok"])):
            return
        _DL_STATE[key] = {"key": key, "label": rows[key]["label"],
                          "stage": "running", "ok": None, "got": 0, "total": 0,
                          "note": "", "error": ""}
    threading.Thread(target=_install_item, args=(key,), daemon=True).start()


def dl_status() -> list[dict]:
    assert _CFG is not None
    rows = []
    for key, spec in asset_rows().items():
        state = _DL_STATE.get(key)
        present = False
        if key == "ffmpeg":
            present = _safe(lambda: (_CFG.bin_dir / "ffmpeg.exe").is_file(), False)
        elif key == "engine":
            # 与 backend/engine/tts.py::_engine_files_ready 同源的完整性判据：
            # 只判 GPT_SoVITS 目录存在会被半截下载骗（目录在建文件之前就有）。
            present = engine_present(_CFG.data_home / "GPT-SoVITS")
        else:
            files = spec["files"]
            dest_dir: Path = spec["dest_dir"]
            # 已就绪判定与 backend 解析同构：接受平铺目录，也接受 snapshots/* 结构。
            # 任何一条路径检查抛 OSError（如 Win11 24H2 拒绝 junction 穿越的
            # WinError 448）都按"未就绪"处理——绝不能让体检崩掉。
            def _ok(candidate: Path) -> bool:
                return _safe(lambda: all((candidate / name).is_file() for name in files), False)
            if _ok(dest_dir):
                present = True
            else:
                snaps = dest_dir / "snapshots"
                present = _safe(
                    lambda: snaps.is_dir() and any(
                        child.is_dir() and _ok(child) for child in snaps.iterdir()
                    ), False)
        row = {
            "key": key, "label": spec["label"], "present": present,
            "stage": state["stage"] if state else "idle",
            "ok": state["ok"] if state else None,
            "got": state["got"] if state else 0,
            "total": state["total"] if state else 0,
            "note": state["note"] if state else "",
            "error": state["error"] if state else "",
        }
        rows.append(row)
    return rows


# 兼容旧名（launcher 历史调用点）
_download_resumable = download_resumable


