"""广普训练后端（WebUI「训练」页专用）。

把 GPT-SoVITS 训练链路（切片 / Whisper 识别 / 人工校对 / 特征提取 / s1+s2 训练）
封装为：
  - 命令构建函数（cmd_*）
  - 后台任务执行器（start_job / stop_job / job_info / tail_log）
  - 训练状态持久化（<仓库>/.guangpu_webui/train_state.json，不入库）
  - 训练产物扫描（find_models）与补丁检查/应用（patch_status / apply_patch）

约定与 docs/TRAINING_GUIDE.md 一致：
  root = GPT-SoVITS 根目录（$env:GPT_SOVITS_ROOT）
  录音 -> <root>/custom_data/raw/，切片 -> <root>/custom_data/sliced/，
  识别 -> <root>/custom_data/asr/，特征 -> <root>/custom_data/dataset/，
  产物 -> <root>/GPT_weights_v2Pro/ 与 <root>/SoVITS_weights_v2Pro/。

从 ``tools/train.py`` 原样迁入（本轮重构）；旧模块名保留为 re-export 垫片。
"""

import ast
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from functools import partial
from pathlib import Path

from backend.infra import jsonstore
from backend.infra.atomic import atomic_write_json
from backend.infra.gpu import GPU_ARBITER
from backend.infra.logging import get_logger
from backend.infra.paths import (
    CONFIG_DIR,  # noqa: F401 - re-exported for the ``tools/train.py`` compatibility shim
    TRAIN_CHECKPOINT_FILE,
    TRAIN_LOGS_DIR,
    TRAIN_RUNS_DIR,
    TRAIN_STATE_FILE,
)
from backend.services import memory_governor

logger = get_logger("xianghua.training")

# 程序根（scripts/patches 等随包代码在这里）；数据根（.guangpu_webui 等）走
# backend.infra.paths 的 XIANGHUA_HOME 常量，不再本地重复推导（A1）。
REPO_ROOT = Path(__file__).resolve().parents[2]

# 步骤状态
ST_PENDING = "pending"     # 待办
ST_RUNNING = "running"     # 进行中
ST_DONE = "done"           # 完成
ST_FAIL = "fail"           # 失败（详见日志）
ST_CANCELLED = "cancelled"  # 用户主动取消（不是故障，不显示"训练失败"）

#: ``train_state.json`` 的每次读-改-写都在这把锁里完成。训练日志每解析出一行进度
#: 就更新一次状态，而训练页同时在轮询它：没有锁时后写者会覆盖先写者（丢整个任务
#: 记录），读到"先截断后写"的中间态还会被当成默认值写回去（训练全部归零）。
_STATE_LOCK = threading.RLock()
#: Same story for ``train_checkpoints.json``.
_CHECKPOINT_LOCK = threading.RLock()

STEPS = ["slice", "asr", "correct", "feat", "train"]
STEP_TITLES = {
    "slice": "录音切片",
    "asr": "Whisper 识别",
    "correct": "人工校对",
    "feat": "特征提取",
    "train": "模型训练",
}

_JOBS = {}          # job_id -> {"proc": Popen|None, "thread": Thread, "log": Path, "step": str, "title": str}
_JOBS_LOCK = threading.Lock()
_LAST_JOB_ID = {"id": None}   # 最近启动的 job，供页面轮询显示日志

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ================= 状态持久化 =================
def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def append_metrics(job_id: str, payload: dict) -> None:
    """把训练过程指标追加成 JSONL，供 UI 做 loss/lr 时间序列。"""
    if not job_id or not isinstance(payload, dict):
        return
    try:
        out_dir = TRAIN_RUNS_DIR / job_id
        out_dir.mkdir(parents=True, exist_ok=True)
        with (out_dir / "metrics.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass


def list_metrics(job_id: str) -> list[dict]:
    """读取一次训练的所有 metrics 行；文件不存在或损坏时返回空列表。"""
    path = TRAIN_RUNS_DIR / job_id / "metrics.jsonl"
    if not path.is_file():
        return []
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    except (OSError, ValueError):
        return []
    return rows


def save_checkpoint_entries(job_id: str, entry: dict) -> None:
    """保存一个 checkpoint 元数据记录；旧文件保留，UI 排序按写入顺序。

    与 ``train_state.json`` 同规则：整文件读-改-写在锁内完成、原子落盘。文件损坏时
    保留原文件并放弃这次追加，绝不用一条新记录覆盖掉历史（旧实现直接
    ``write_text`` 一个从空 dict 重建的 payload，损坏一次就全丢）。
    """
    if not job_id or not isinstance(entry, dict):
        return
    with _CHECKPOINT_LOCK:
        rows: list[dict] = []
        if TRAIN_CHECKPOINT_FILE.is_file():
            try:
                data = json.loads(TRAIN_CHECKPOINT_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.error("训练 checkpoint 记录不可解析，已放弃写入以保留原文件：%s", exc)
                return
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                rows = [row for row in data["entries"] if isinstance(row, dict)]
        rows.append({"job_id": job_id, **entry})
        try:
            atomic_write_json(TRAIN_CHECKPOINT_FILE, {"entries": rows})
        except OSError as exc:  # pragma: no cover - disk failure is not fatal
            logger.error("训练 checkpoint 记录写入失败：%s", exc)


def list_checkpoint_entries() -> list[dict]:
    """按写入顺序列出训练 checkpoint 记录。"""
    try:
        data = json.loads(TRAIN_CHECKPOINT_FILE.read_text(encoding="utf-8"))
        rows = data.get("entries", [])
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _new_job_id(step):
    return f"{step}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"


def default_state():
    return {
        "exp": "myvoice",
        "s1_epochs": 15,
        "s2_epochs": 12,
        "steps": {
            s: {
                "status": ST_PENDING,
                "title": STEP_TITLES[s],
                "log": "",
                "started": "",
                "ended": "",
                "rc": None,
                "progress": default_progress(),
            }
            for s in STEPS
        },
    }


def default_progress(stage="", epochs=0, gpu=""):
    """返回可持久化的训练进度结构，字段保持稳定以兼容旧状态文件。"""
    return {
        "stage": stage,
        "epochs": int(epochs or 0),
        "epoch": 0,
        "batch": 0,
        "batches": 0,
        "batch_percent": 0.0,
        "stage_percent": 0.0,
        "overall_percent": 0.0,
        "global_percent": 0.0,
        "global_step": None,
        "loss_d": None,
        "loss_g": None,
        "learning_rate": None,
        "gpu": gpu,
    }


def _progress_percent(stage, epoch, batch_percent, epochs):
    epochs = max(int(epochs or 0), 1)
    epoch = max(int(epoch or 1), 1)
    stage_percent = min(100.0, max(0.0, ((epoch - 1) + float(batch_percent or 0) / 100.0) / epochs * 100.0))
    if stage == "s2":
        overall_percent = 50.0 + stage_percent / 2.0
    elif stage == "s1":
        overall_percent = stage_percent / 2.0
    else:
        overall_percent = 0.0
    return round(stage_percent, 2), round(overall_percent, 2)


def parse_training_progress(text, stage="", epochs=0, initial=None):
    """解析 GPT-SoVITS s1 Lightning / s2 日志，返回最后一个进度事件。

    s1 常见输出为 ``Epoch 2: 45%|...| 90/200``；s2 输出为
    ``Train Epoch: 4 [3%]``，下一行通常包含 loss、global step 和学习率。
    """
    progress = default_progress(stage=stage, epochs=epochs)
    if isinstance(initial, dict):
        previous_stage = initial.get("stage")
        progress.update(initial)
        progress["stage"] = stage
        progress["epochs"] = int(epochs or progress.get("epochs") or 0)
        if previous_stage != stage:
            for key in ("epoch", "batch", "batches", "batch_percent", "stage_percent", "global_step", "loss_d", "loss_g", "learning_rate"):
                progress[key] = default_progress().get(key)
            if stage == "s2":
                progress["overall_percent"] = 50.0
                progress["global_percent"] = 50.0
    for raw in re.split(r"[\r\n]+", text or ""):
        line = raw.strip()
        if not line:
            continue

        s1_match = re.search(
            r"Epoch\s+(\d+)\s*:.*?(\d{1,3})%\|.*?(\d+)\s*/\s*(\d+)",
            line,
            re.IGNORECASE,
        )
        if s1_match and stage == "s1":
            epoch = int(s1_match.group(1)) + 1
            batch_percent = float(s1_match.group(2))
            batch = int(s1_match.group(3))
            batches = int(s1_match.group(4))
            stage_percent, overall_percent = _progress_percent(stage, epoch, batch_percent, epochs)
            progress.update(
                epoch=epoch,
                batch=batch,
                batches=batches,
                batch_percent=batch_percent,
                stage_percent=stage_percent,
                overall_percent=overall_percent,
                global_percent=overall_percent,
            )
            continue

        s2_match = re.search(r"Train\s+Epoch:\s*(\d+)\s*\[\s*(\d+(?:\.\d+)?)%\s*\]", line, re.IGNORECASE)
        if s2_match and stage == "s2":
            epoch = int(s2_match.group(1))
            batch_percent = float(s2_match.group(2))
            stage_percent, overall_percent = _progress_percent(stage, epoch, batch_percent, epochs)
            progress.update(
                epoch=epoch,
                batch_percent=batch_percent,
                stage_percent=stage_percent,
                overall_percent=overall_percent,
                global_percent=overall_percent,
            )
            continue

        completed_match = re.search(r"====>\s*Epoch:\s*(\d+)", line, re.IGNORECASE)
        if completed_match and stage == "s2":
            epoch = int(completed_match.group(1))
            stage_percent, overall_percent = _progress_percent(stage, epoch, 100.0, epochs)
            progress.update(
                epoch=epoch,
                batch_percent=100.0,
                stage_percent=stage_percent,
                overall_percent=overall_percent,
                global_percent=overall_percent,
            )
            continue

        values_match = re.search(r"(\[[^\r\n]*\])\s*$", line)
        if values_match:
            try:
                values = ast.literal_eval(values_match.group(1))
            except (SyntaxError, ValueError):
                values = None
            if isinstance(values, list) and len(values) >= 2 and all(isinstance(v, (int, float)) for v in values):
                progress["loss_d"] = float(values[0])
                progress["loss_g"] = float(values[1])
                if len(values) >= 3 and isinstance(values[-2], (int, float)):
                    progress["global_step"] = int(values[-2])
                if len(values) >= 4 and isinstance(values[-1], (int, float)):
                    progress["learning_rate"] = float(values[-1])

        gpu_match = re.search(r'''(?:gpu_numbers|CUDA_VISIBLE_DEVICES)["'=: ]+([0-9, -]+)''', line, re.IGNORECASE)
        if gpu_match:
            progress["gpu"] = gpu_match.group(1).strip()

    return progress


def _state_store() -> jsonstore.JsonStore:
    """Store bound to the *current* ``TRAIN_STATE_FILE`` (built per call on purpose).

    Tests and the environment repoint the path constant at runtime, and
    ``JsonStore``'s lock registry is keyed by path, so a fresh instance still shares
    the lock with every other writer. ``expose_version=False`` keeps the legacy
    on-disk shape (no ``schema_version`` key), so nothing downstream changes.
    """
    return jsonstore.JsonStore(TRAIN_STATE_FILE, default=default_state, expose_version=False)


def _read_state_strict() -> dict:
    """Current payload; raises ``StoreCorruptError`` when the file exists but is unreadable."""
    payload = _state_store().read()
    return payload if isinstance(payload, dict) else default_state()


def _normalize_state(data: dict) -> dict:
    """Overlay a stored payload onto :func:`default_state` (fills every missing step)."""
    st = default_state()
    st.update({k: v for k, v in data.items() if k in st})
    for s in STEPS:
        base = default_state()["steps"][s]
        current = st["steps"].get(s)
        if not isinstance(current, dict):
            current = {}
        merged = dict(base)
        merged.update(current)
        progress = dict(base["progress"])
        if isinstance(current.get("progress"), dict):
            progress.update(current["progress"])
        merged["progress"] = progress
        st["steps"][s] = merged
    return st


def load_state():
    """Read-only view of the training state (always returns a complete payload).

    A corrupt file is *preserved* by the store and reported, never silently
    rewritten from defaults — the writers below refuse to touch it (see
    :func:`_mutate_state`).
    """
    try:
        return _normalize_state(_read_state_strict())
    except jsonstore.StoreCorruptError as exc:
        logger.error("训练状态文件不可解析，本次按默认值显示（原文件已备份保留）：%s", exc)
        return default_state()


def _write_state_locked(state: dict) -> None:
    """Persist ``state`` atomically; caller must hold ``_STATE_LOCK``."""
    try:
        _state_store().write(state)
    except OSError as exc:  # pragma: no cover - disk failure is not fatal
        logger.error("训练状态写入失败：%s", exc)


def save_state(state):
    """Persist a full state payload atomically (readers never see a torn file)."""
    with _STATE_LOCK:
        _write_state_locked(state)


def _mutate_state(mutator):
    """Locked read-modify-write of ``train_state.json``.

    ``mutator`` receives the current (complete) payload and returns the new one, or
    ``None`` for "nothing to change". A file that cannot be parsed is **never**
    replaced by a default payload built from a partial read — that is how a
    transient read failure used to wipe every step back to "待办".
    """
    with _STATE_LOCK:
        try:
            current = _normalize_state(_read_state_strict())
        except jsonstore.StoreCorruptError as exc:
            logger.error("训练状态文件不可解析，已拒绝写入以保留原文件：%s", exc)
            return None
        updated = mutator(current)
        if updated is None:
            return current
        _write_state_locked(updated)
        return updated


def _update_step(step, **fields):
    """Locked read-modify-write of one step's fields."""
    def _apply(state: dict) -> dict:
        state["steps"].setdefault(step, _step_template(step)).update(fields)
        return state

    updated = _mutate_state(_apply)
    return _normalize_state(updated) if updated is not None else load_state()


def _step_template(step: str) -> dict:
    """Default record for one step; tolerates non-training steps such as ``deps``."""
    template = default_state()["steps"].get(step)
    if template is not None:
        return template
    return {
        "status": ST_PENDING,
        "title": step,
        "log": "",
        "started": "",
        "ended": "",
        "rc": None,
        "progress": default_progress(),
    }


def recover_interrupted_steps() -> int:
    """Mark steps that claim to be running while nobody owns them as failed.

    Called once from the app lifespan. Without it, a ``train_state.json`` written by
    a backend that was closed (or killed) mid-training keeps the training page in
    「训练进行中」 forever: the only button is 停止训练, which can never succeed
    because ``running_jobs()`` is empty, and 「开始训练」 stays hidden. Returns the
    number of steps recovered.
    """
    active = {
        str(entry.get("step") or "")
        for entry in (running_jobs() or [])
        if isinstance(entry, dict)
    }
    recovered = 0

    def _apply(state: dict) -> dict | None:
        nonlocal recovered
        for step in STEPS:
            entry = state["steps"].get(step)
            if not isinstance(entry, dict):
                continue
            if str(entry.get("status") or "").strip().lower() != ST_RUNNING:
                continue
            if step in active:
                continue
            entry["status"] = ST_FAIL
            entry["note"] = "服务重启，任务中断。"
            entry["ended"] = _now()
            recovered += 1
        return state if recovered else None

    _mutate_state(_apply)
    if recovered:
        logger.warning("启动恢复：%s 个训练步骤标记为中断失败。", recovered)
    return recovered


def step_status(step):
    """返回某个步骤的当前状态 dict（未知步骤返回 pending 空状态，不抛错）。"""
    st = load_state()["steps"].get(step)
    if st is None:
        return {"status": ST_PENDING, "title": step, "log": "", "started": "", "ended": "", "rc": None}
    return st


def mark_step(step, status, note=""):
    """手动标记某步骤状态（用于无后台任务的步骤，如「人工校对」完成）。"""
    _update_step(step, status=status, note=note, ended=_now())


# ================= 后台任务执行器 =================
def _stage_for_command(cmd):
    command = " ".join(str(part) for part in cmd)
    if "s1_train.py" in command:
        return "s1"
    if "s2_train.py" in command:
        return "s2"
    if "build_train_configs.py" in command:
        return "prepare"
    return ""


def _stage_epochs(stage, progress_meta):
    if stage == "s1":
        return int((progress_meta or {}).get("s1_epochs") or 0)
    if stage == "s2":
        return int((progress_meta or {}).get("s2_epochs") or 0)
    return 0


def _record_progress(step, stage, text, progress_meta):
    if step != "train" or not stage:
        return
    state = load_state()
    current = state["steps"].get(step, {}).get("progress") or default_progress()
    epochs = _stage_epochs(stage, progress_meta)
    parsed = parse_training_progress(text, stage=stage, epochs=epochs, initial=current)
    if progress_meta and progress_meta.get("gpu"):
        parsed["gpu"] = progress_meta["gpu"]
    if parsed != current or current.get("stage") != stage:
        _update_step(step, progress=parsed, current_stage=stage)

        # 每次状态切换到新阶段时记录一次 checkpoint 辅助信息，供后续续训/审计。
        if current.get("stage") != stage and stage:
            save_checkpoint_entries(last_job_id(), parsed)
        append_metrics(last_job_id(), parsed)


def _raise_progress_floor(step: str, percent: float) -> None:
    """Give a step a visible bar from "how many sub-commands already finished".

    ``slice``/``asr``/``feat`` emit no parseable per-batch progress (their four
    prepare scripts are opaque), so the task centre used to show 进行中 0% for
    minutes on end. The command index is the honest signal; only ever raise the
    value so a richer source (the train step's log parser) is never overridden
    downwards.
    """
    target = round(max(0.0, min(100.0, float(percent))), 2)

    def _apply(state: dict) -> dict | None:
        entry = state["steps"].setdefault(step, _step_template(step))
        progress = entry.get("progress")
        if not isinstance(progress, dict):
            progress = default_progress()
        try:
            current = float(progress.get("overall_percent") or 0.0)
        except (TypeError, ValueError):
            current = 0.0
        if current >= target:
            return None
        entry["progress"] = {**progress, "overall_percent": target, "global_percent": target}
        return state

    _mutate_state(_apply)


def _job_cancel_event(job_id: str):
    """The cancel event of a live job, or ``None`` when the job is unknown/finished."""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    return job.get("cancel") if job else None


def start_job(step, title, cmds, pre=None, progress_meta=None):
    """启动一个后台训练任务。

    cmds: 依次执行的命令列表，每项为 (cmd_list, cwd, env|None)；
          env 为 None 时继承当前环境。任一步失败即中止，状态置 fail。
    pre:  可选零参 callable，在线程开始、写日志前调用（如建目录）。
    返回 job_id；日志写入 <CONFIG_DIR>/train_logs/<job_id>.log。
    """
    job_id = _new_job_id(step)
    log = TRAIN_LOGS_DIR / f"{job_id}.log"
    cancel = threading.Event()
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "proc": None, "thread": None, "log": log, "step": step, "title": title, "cancel": cancel,
        }
        _LAST_JOB_ID["id"] = job_id

    _update_step(
        step,
        status=ST_RUNNING,
        title=title,
        log=str(log),
        started=_now(),
        ended="",
        rc=None,
        progress=default_progress(gpu=(progress_meta or {}).get("gpu", "")),
    )

    def _run():
        rc = 0
        status = ST_FAIL
        try:
            # 训练及其前置步骤（Whisper 识别、特征提取）都可能占用 GPU，且一跑
            # 就是几十分钟到数小时。整个 _run 持有租约、无超时排队：任务本身会
            # 上报进度，不能因为前面有长任务就把它判失败。训练子进程仍在本进程
            # 之外，租约只负责协调同进程内的 WebUI 任务。
            with GPU_ARBITER.lease("training", job_id=job_id, label=title, timeout=None):
                if cancel.is_set():
                    # 等租约期间被取消：拿到卡后不要做任何事，直接收尾写 cancelled。
                    status = ST_CANCELLED
                    return
                # 内存治理②：训练要独占内存/显存，推理常驻（引擎+读回+转写）在
                # 训练会话开始时卸载、结束后重新预热。治理失败不阻断训练。
                try:
                    memory_governor.prepare_for_training()
                except Exception as gov_exc:
                    logging.getLogger(__name__).warning("训练前内存卸载失败：%s", gov_exc)
                TRAIN_LOGS_DIR.mkdir(parents=True, exist_ok=True)
                with open(log, "wb") as f:
                    if pre is not None:
                        try:
                            pre()
                        except Exception as exc:
                            f.write(f"[准备失败] {exc}\n".encode("utf-8", "replace"))
                            rc = 1
                    total_commands = max(1, len(cmds))
                    if rc == 0 and not cancel.is_set():
                        for index, (cmd, cwd, env) in enumerate(cmds):
                            if cancel.is_set():
                                # 两条命令之间的间隙也能取消：绝不启动下一条。
                                break
                            if step != "train":
                                # 前置步骤没有逐批进度源，用"已完成几条命令"做台阶。
                                _raise_progress_floor(step, 100.0 * index / total_commands)
                            stage = _stage_for_command(cmd)
                            if stage:
                                epochs = _stage_epochs(stage, progress_meta)
                                _update_step(
                                    step,
                                    current_stage=stage,
                                    progress=parse_training_progress(
                                        "", stage=stage, epochs=epochs,
                                        initial=load_state()["steps"].get(step, {}).get("progress"),
                                    ),
                                )
                            f.write(("\n$ " + " ".join(cmd) + f"  (cwd={cwd})\n").encode("utf-8", "replace"))
                            f.flush()
                            try:
                                proc = subprocess.Popen(
                                    cmd,
                                    cwd=cwd,
                                    env=env,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT,
                                    creationflags=_CREATE_NO_WINDOW,
                                )
                            except Exception as exc:
                                f.write(f"[启动失败] {exc}\n".encode("utf-8", "replace"))
                                rc = 1
                                break
                            with _JOBS_LOCK:
                                _JOBS[job_id]["proc"] = proc
                            # 实时转发子进程输出，并消费 \r 进度行（Lightning tqdm 常用 \r 刷新）。
                            try:
                                pending = b""
                                while True:
                                    reader = getattr(proc.stdout, "read1", proc.stdout.read)
                                    chunk = reader(4096)
                                    if not chunk:
                                        break
                                    f.write(chunk)
                                    f.flush()
                                    sys.stdout.buffer.write("  [训练] ".encode() + chunk)
                                    sys.stdout.buffer.flush()
                                    pending += chunk
                                    parts = re.split(br"[\r\n]", pending)
                                    pending = parts.pop()
                                    for raw_line in parts:
                                        _record_progress(step, stage, raw_line.decode("utf-8", "replace"), progress_meta)
                                if pending:
                                    _record_progress(step, stage, pending.decode("utf-8", "replace"), progress_meta)
                            except Exception:
                                pass
                            rc = proc.wait()
                            if cancel.is_set():
                                break
                            if rc != 0:
                                f.write(f"\n[退出码 {rc}]\n".encode("utf-8", "replace"))
                                break
                            if step != "train":
                                _raise_progress_floor(step, 100.0 * (index + 1) / total_commands)
            status = ST_CANCELLED if cancel.is_set() else (ST_DONE if rc == 0 else ST_FAIL)
        finally:
            with _JOBS_LOCK:
                if _JOBS.get(job_id):
                    _JOBS[job_id]["proc"] = None
            # 收尾时再判一次取消：等租约/命令间隙/异常退出都可能让用户在此之前
            # 点了停止，那种情况不是"训练失败"。
            final_status = ST_CANCELLED if cancel.is_set() else status
            fields = {"status": final_status, "rc": rc, "ended": _now()}
            if final_status == ST_CANCELLED:
                # 用户主动停止：不是故障，别让训练页显示"训练失败"。
                fields["note"] = "用户已取消。"
            elif rc == 0 and step == "train":
                progress = load_state()["steps"].get(step, {}).get("progress") or default_progress()
                progress.update(overall_percent=100.0, global_percent=100.0, stage_percent=100.0)
                fields["progress"] = progress
            _update_step(step, **fields)
            # 内存治理②：训练会话结束（done/failed/cancelled 均走此路径）→ 重新预热引擎。
            try:
                memory_governor.restore_after_training()
            except Exception as gov_exc:
                logging.getLogger(__name__).warning("训练后内存恢复失败：%s", gov_exc)

    t = threading.Thread(target=_run, daemon=True, name=f"train-{job_id}")
    with _JOBS_LOCK:
        _JOBS[job_id]["thread"] = t
    t.start()
    return job_id


def stop_job(job_id):
    """请求终止一个正在运行的任务。

    取消语义覆盖整个生命周期：已经起子进程就 ``terminate()``；还在等 GPU 租约、
    或者正处在两条命令之间时没有活进程，此时**置位取消事件并把状态立刻记为
    cancelled**——线程在拿到卡 / 下一轮循环看到事件后不会再启动任何命令。
    旧实现只看子进程，这几种情况下返回 False，界面提示"没有可停止的任务"，而训练
    在显卡空出来后照样开始。返回 True 表示"已受理取消"。
    """
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return False
        thread = job.get("thread")
        proc = job.get("proc")
        cancel = job.get("cancel")
        step = job.get("step")
        if thread is not None and not thread.is_alive():
            # 线程已结束（任务跑完了）：不是可取消对象。
            return False
    if cancel is not None:
        cancel.set()
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
        return True
    # 没有活子进程：等租约/命令间隙。立刻体现在状态上，界面不再"进行中"。
    if isinstance(step, str) and step in STEPS:
        _update_step(step, status=ST_CANCELLED, note="用户已取消。", ended=_now())
    return True


def running_jobs():
    """返回正在运行的任务列表：[{job_id, step, title, log}...]"""
    out = []
    with _JOBS_LOCK:
        for job_id, job in _JOBS.items():
            proc = job.get("proc")
            if proc is not None and proc.poll() is None:
                out.append({"job_id": job_id, "step": job["step"], "title": job["title"], "log": str(job["log"])})
    return out


def scan_exp_checkpoints(root: str, exp: str) -> list[dict]:
    """扫描当前实验在权重目录里的训练产物（s1 ckpt + s2 pth）。

    历史上检查点记录（train_checkpoints.json）依赖阶段切换写入，多数训练根本
    不会产生条目，UI 一直显示 0。真实产物就在 GPT_weights_v2Pro /
    SoVITS_weights_v2Pro 下按实验名命名，直接按文件系统为准。
    """
    rows: list[dict] = []
    base = Path(root)
    if not exp or not base.is_dir():
        return rows
    specs = [
        (base / "GPT_weights_v2Pro", f"{exp}-e*.ckpt", "s1"),
        (base / "SoVITS_weights_v2Pro", f"{exp}_e*_s*.pth", "s2"),
    ]
    for directory, pattern, kind in specs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob(pattern), key=lambda item: item.stat().st_mtime):
            try:
                stat = path.stat()
                rows.append({
                    "job_id": "disk",
                    "name": path.name,
                    "kind": kind,
                    "size_bytes": stat.st_size,
                    "saved_at": datetime.fromtimestamp(stat.st_mtime).strftime("%m-%d %H:%M"),
                    "path": str(path),
                })
            except OSError:
                continue
    return rows


def last_job_id():
    """最近一次训练任务 id：优先内存记录；重启后按 train_runs 目录回溯。

    ``_LAST_JOB_ID`` 是进程内变量，后端一重启就丢——而前端靠它拉取 loss 曲线
    与检查点（/api/training/metrics?job_id=…）。训练任务的 run 目录名就是
    job id（``TRAIN_RUNS_DIR/<job_id>/metrics.jsonl``），按修改时间取最新即可
    跨重启找回，曲线不再消失。
    """
    if _LAST_JOB_ID.get("id"):
        return _LAST_JOB_ID["id"]
    try:
        candidates = [
            entry
            for entry in TRAIN_RUNS_DIR.iterdir()
            if entry.is_dir() and entry.name.startswith("train_")
        ]
    except OSError:
        return ""
    if not candidates:
        return ""
    return max(candidates, key=lambda entry: entry.stat().st_mtime).name


def job_log_path(job_id):
    """返回某个 job 的日志文件路径（找不到返回空串）。"""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        return str(job["log"]) if job else ""


def start_deps_job(pkgs):
    """安装训练依赖（独立于训练步骤状态机，日志写入 train_logs/deps_*.log）。

    返回 job_id；完成后日志以「[退出码 N]」结尾，页面可据此判断成败。
    """
    job_id = _new_job_id("deps")
    log = TRAIN_LOGS_DIR / f"{job_id}.log"
    with _JOBS_LOCK:
        _JOBS[job_id] = {"proc": None, "thread": None, "log": log, "step": "deps", "title": "安装训练依赖"}
        _LAST_JOB_ID["id"] = job_id

    def _run():
        try:
            TRAIN_LOGS_DIR.mkdir(parents=True, exist_ok=True)
            with open(log, "wb") as f:
                f.write((f"$ {sys.executable} -m pip install {' '.join(pkgs)}\n").encode("utf-8", "replace"))
                f.flush()
                try:
                    proc = subprocess.Popen(
                        [sys.executable, "-m", "pip", "install", *pkgs],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                except Exception as exc:
                    f.write(f"[启动失败] {exc}\n".encode("utf-8", "replace"))
                    return
                with _JOBS_LOCK:
                    _JOBS[job_id]["proc"] = proc
                # 实时转发 pip 输出：同时写入日志文件（页面日志区）与 WebUI 启动终端
                try:
                    while True:
                        line = proc.stdout.readline()
                        if not line:
                            break
                        f.write(line)
                        f.flush()
                        sys.stdout.buffer.write("  [依赖] ".encode() + line)
                        sys.stdout.buffer.flush()
                except Exception:
                    pass
                rc = proc.wait()
                f.write(f"\n[退出码 {rc}]\n".encode("utf-8", "replace"))
        finally:
            with _JOBS_LOCK:
                if _JOBS.get(job_id):
                    _JOBS[job_id]["proc"] = None

    t = threading.Thread(target=_run, daemon=True, name=f"deps-{job_id}")
    with _JOBS_LOCK:
        _JOBS[job_id]["thread"] = t
    t.start()
    return job_id


def tail_log(log_path, n=80):
    """读取日志尾部 n 行（含正在写入时的部分行）。失败返回空串。"""
    try:
        p = Path(log_path)
        size = p.stat().st_size
        if size == 0:
            return ""
        # 只读末尾 128KB，避免每次轮询把整个日志读进内存（训练日志可能很大）
        with p.open("rb") as f:
            f.seek(max(0, size - 131072))
            data = f.read()
        lines = data.decode("utf-8", "replace").splitlines()
        return "\n".join(lines[-n:])
    except OSError:
        return ""


# ================= 命令构建 =================
def cmd_slice(root, sil=-35, min_len=4000, min_gap=300, keep_sil=500, peak=0.9, mix=0.25):
    """① 长录音 -> 一句一句的切片（在 GPT-SoVITS 目录运行 tools/slice_audio.py）。"""
    return [
        (
            [
                sys.executable, "-s", "tools/slice_audio.py",
                "custom_data/raw", "custom_data/sliced",
                str(sil), str(min_len), str(min_gap), "10",
                str(keep_sil), str(peak), str(mix), "0", "1",
            ],
            root,
            None,
        )
    ]


def cmd_asr(root, model="large-v3", language="zh"):
    """② 切片 -> Whisper 识别标注（在仓库根目录运行 scripts/run_whisper.py）。

    本地已有 faster-whisper 权重时传 ``--model-dir``：faster-whisper 按名字加载会去
    HuggingFace 下载，而本项目的运行环境访问不到那里，整条链路第一步就会断。
    """
    sliced = Path(root) / "custom_data" / "sliced"
    asr = Path(root) / "custom_data" / "asr"
    command = [
        sys.executable, str(REPO_ROOT / "scripts" / "run_whisper.py"),
        "--input", str(sliced),
        "--output", str(asr),
        "--model", model,
        "--language", language,
    ]
    try:
        # 延迟导入：``run_whisper`` 顶层会 import faster_whisper，
        # 而构建命令列表的路径不该为了一次查找付出这个代价。
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        from run_whisper import resolve_local_model

        local = resolve_local_model(model)
    except Exception:
        local = None
    if local is not None:
        command += ["--model-dir", str(local)]
    return [(command, str(REPO_ROOT), None)]


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for child processes that import the vendored GPT-SoVITS tree.

    ``tools/my_utils.py`` imports Gradio at module scope, and every preparation and
    training script reaches it, so a plain subprocess dies with
    ``ModuleNotFoundError: No module named 'gradio'``. The stub is injected through a
    generated ``sitecustomize`` on ``PYTHONPATH`` - the same mechanism
    ``scripts/run_dataset_prep.py`` uses - so the vendored files stay untouched and
    the API path behaves exactly like the CLI.
    """
    from scripts.run_dataset_prep import ensure_shim_boot

    boot = ensure_shim_boot()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT), str(boot), env.get("PYTHONPATH", "")]
    ).strip(os.pathsep)
    if extra:
        env.update(extra)
    return env


def clean_stale_prepare_artifacts(root: str) -> None:
    """清空上一轮特征提取的派生产物（opt_dir = custom_data/dataset）。

    GPT-SoVITS 的 prepare 脚本按「产物已存在就整步跳过」工作
    （``1-get-text.py`` 只看 ``2-name2text-<part>.txt`` 是否存在）。换数据集重建
    特征时，旧数据集的 name2text / name2semantic / 特征目录残留会让新素材被
    整步跳过，text/semantic 与当前切片错配，训练直接在旧数据上跑。
    特征提取本来就幂等且便宜（~50 秒量级），先清空保证四步全部重算。
    """
    dataset = Path(root) / "custom_data" / "dataset"
    if not dataset.is_dir():
        return
    for pattern in ("2-name2text*.txt", "6-name2semantic*.tsv"):
        for path in dataset.glob(pattern):
            path.unlink(missing_ok=True)
    for sub in ("3-bert", "4-cnhubert", "5-wav32k", "7-sv_cn"):
        target = dataset / sub
        if not target.is_dir():
            continue
        for child in target.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    # 训练中间产物同样按「产物已存在就跳过」逻辑残留：logs_s1/ckpt 里堆着所有
    # 旧实验的检查点（曾让新实验自动继承旧进度并触发 torch2.6 崩溃）、
    # logs_s2 里堆着 G/D 权重对。最终产物已复制到权重目录，这里整目录清空。
    for sub in ("logs_s1_v2Pro", "logs_s2_v2Pro"):
        target = dataset / sub
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)


def cmd_feat(root, exp, corrected_rel="custom_data/asr/sliced_corrected.list"):
    """④ 特征提取：依次跑 1-get-text / 2-get-hubert / 2-get-sv / 3-get-semantic。

    环境变量按 docs/TRAINING_GUIDE.md 第 4 步的推荐值构造（相对路径，cwd=root）。
    """
    base = {
        "inp_text": corrected_rel,
        "inp_wav_dir": "custom_data/sliced",
        "exp_name": exp,
        "i_part": "0",
        "all_parts": "1",
        "opt_dir": "custom_data/dataset",
        "bert_pretrained_dir": "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large",
        "version": "v2Pro",
    }
    prepare_dir = "GPT_SoVITS/prepare_datasets"

    def env(**extra):
        return _child_env({**base, **extra})

    def step(script, extra=None):
        # The script name belongs to the path: ``python -s <dir>/ x.py`` executes the
        # directory and dies with "can't find '__main__' module". Same shape as
        # ``scripts/run_dataset_prep.py``, the CLI that already worked.
        return ([sys.executable, "-s", f"{prepare_dir}/{script}"], root, env(**(extra or {})))

    return [
        step("1-get-text.py"),
        step("2-get-hubert-wav32k.py", {"cnhubert_base_dir": "GPT_SoVITS/pretrained_models/chinese-hubert-base"}),
        step("2-get-sv.py", {"sv_path": "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt"}),
        step(
            "3-get-semantic.py",
            {
                "pretrained_s2G": "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2Pro.pth",
                "s2config_path": "GPT_SoVITS/configs/s2v2Pro.json",
            },
        ),
    ]


def cmd_build_configs(root, exp, s1_epochs=15, s2_epochs=12):
    """⑤a 生成 s1/s2 训练配置（在仓库根目录运行 scripts/build_train_configs.py）。"""
    dataset = str(Path(root) / "custom_data" / "dataset")
    return [
        (
            [
                sys.executable, str(REPO_ROOT / "scripts" / "build_train_configs.py"),
                "--root", str(root),
                "--dataset", dataset,
                "--exp", exp,
                "--s1-epochs", str(s1_epochs),
                "--s2-epochs", str(s2_epochs),
                "--version", "v2Pro",
            ],
            str(REPO_ROOT),
            None,
        )
    ]


def _ensure_s2_logs(root):
    """s2 训练前必须存在 logs_s2_v2Pro 目录（脚本不会自动创建）。"""
    (Path(root) / "custom_data" / "dataset" / "logs_s2_v2Pro").mkdir(parents=True, exist_ok=True)


def cmd_train(root, exp, s1_epochs=15, s2_epochs=12):
    """⑤b 训练：生成配置 -> 建 s2 日志目录 -> s1 -> s2（一个任务串行完成）。

    返回的 ``pre`` 必须是零参可调用对象：``start_job`` 在线程里直接 ``pre()``，
    以前这里返回 ``_ensure_s2_logs`` 本体（需要 ``root``），任务一开始就
    ``[准备失败] missing 1 required positional argument: 'root'``。
    """
    cmds = cmd_build_configs(root, exp, s1_epochs, s2_epochs)
    cmds += [
        ([sys.executable, "-s", "GPT_SoVITS/s1_train.py", "--config_file", "TEMP/tmp_s1.yaml"], root, _child_env()),
        ([sys.executable, "-s", "GPT_SoVITS/s2_train.py", "--config", "TEMP/tmp_s2.json"], root, _child_env()),
    ]
    return cmds, partial(_ensure_s2_logs, root)


# ================= 训练产物扫描 =================
def find_models(root):
    """扫描训练产物，返回最新 {gpt, sovits} 模型绝对路径（找不到为空串）。"""
    def latest(d, exts):
        try:
            cands = [f for f in Path(d).iterdir() if f.suffix in exts]
        except OSError:
            return ""
        if not cands:
            return ""
        return str(max(cands, key=lambda f: f.stat().st_mtime))

    root = Path(root)
    return {
        "gpt": latest(root / "GPT_weights_v2Pro", {".ckpt"}),
        "sovits": latest(root / "SoVITS_weights_v2Pro", {".pth"}),
    }


# ================= 标注文件读写（校对用） =================
def read_list(path, sliced_dir=None):
    """读取 .list 标注文件 -> [{"path": ..., "text": ...}]。

    ``sliced_dir`` 打开路径修复：标注文件里存的是**绝对路径**，所以项目一旦被复制到
    另一台机器（本项目当前就是这样，列表里还写着 `D:\\AIVoice\\...`），
    这些路径在本机全都不存在。下游 `1-get-text.py` 会把第一列直接当路径用，
    于是特征提取必然失败，而页面上只表现为「听不到纠错试听」。

    给了 ``sliced_dir`` 就按**文件名**在切片目录里重新定位，并在行上标明
    ``path_repaired``，让上层能告诉用户发生了什么——修好路径是好事，
    但悄悄改掉用户数据里的路径不是。
    """
    rows = []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        parts = ln.split("|")
        row = {"path": parts[0], "text": "|".join(parts[3:]) if len(parts) > 3 else ""}
        if sliced_dir is not None:
            original = Path(str(row["path"]))
            if not original.is_file():
                candidate = Path(sliced_dir) / original.name
                if candidate.is_file():
                    row["original_path"] = row["path"]
                    row["path"] = str(candidate)
                    row["path_repaired"] = True
        rows.append(row)
    return rows


def write_corrected(path, rows):
    """把校对后的 rows 写回 .list（保留 |sliced|ZH| 段）。

    文本里的竖线会被替换成全角 ``｜``：``1-get-text.py`` 用的是
    ``wav_name, spk_name, language, text = line.split("|")``，多一个竖线就会
    抛 ``ValueError`` 让整个特征提取失败。替换比让下游崩掉更可取，
    而且被替换的条数会返回给调用方。
    """
    lines = []
    sanitized = 0
    for row in rows:
        if not row.get("path"):
            continue
        text = str(row.get("text") or "")
        if "|" in text:
            sanitized += 1
            text = text.replace("|", "｜")
        lines.append(f"{row['path']}|sliced|ZH|{text}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"lines": len(lines), "sanitized": sanitized}


# ================= 补丁检查 / 应用 =================
def patch_status(root):
    """广普发音补丁是否已应用到 GPT-SoVITS（chinese.py / chinese2.py 含 GP_PINYIN）。"""
    try:
        for name in ("chinese.py", "chinese2.py"):
            p = Path(root) / "GPT_SoVITS" / "text" / name
            if not p.exists() or "GP_PINYIN" not in p.read_text(encoding="utf-8", errors="ignore"):
                return False
        return True
    except OSError:
        return False


def apply_patch(root):
    """应用 patches/pinyin.patch 到 GPT-SoVITS 根目录。返回 (ok, message)。"""
    patch = REPO_ROOT / "patches" / "pinyin.patch"
    if not patch.exists():
        return False, f"补丁文件不存在：{patch}"
    if patch_status(root):
        return True, "补丁已应用，无需重复操作。"
    try:
        r = subprocess.run(["git", "apply", str(patch)], cwd=root, capture_output=True, text=True, errors="replace")
    except Exception as exc:
        return False, f"执行 git apply 失败：{exc}"
    if r.returncode == 0:
        return True, "补丁应用成功。"
    msg = (r.stderr or r.stdout or "").strip().splitlines()
    return False, "补丁应用失败：" + (msg[-1] if msg else str(r.returncode))


# ================= 依赖检查（训练页专用） =================
def missing_deps():
    """返回当前环境缺失的训练依赖列表（faster_whisper / yaml）。"""
    import importlib.util

    return [m for m in ("faster_whisper", "yaml") if importlib.util.find_spec(m) is None]


def train_env_rows(cfg):
    """训练页环境检查行：[{name, status(ok|bad|warn), detail, fix}...]"""

    rows = []

    def add(name, status, detail, fix=""):
        rows.append({"name": name, "status": status, "detail": detail, "fix": fix})

    root = cfg.get("gpt_sovits_root", "")
    root_ok = os.path.isdir(root) and os.path.isdir(os.path.join(root, "GPT_SoVITS"))
    add("GPT-SoVITS 根目录", "ok" if root_ok else "bad", root or "未配置",
        "在「设置」页配置 GPT_SOVITS_ROOT" if not root_ok else "")

    if root_ok:
        patched = patch_status(root)
        add("广普发音补丁", "ok" if patched else "bad",
            "已应用" if patched else "未应用（训练前必须打）", "点击下方「一键打补丁」")

    cuda = False
    try:
        import torch
        cuda = torch.cuda.is_available()
        add("CUDA 可用", "ok" if cuda else "bad", "可用" if cuda else "不可用（训练必须 CUDA）",
            "按 GPT-SoVITS 环境说明安装 CUDA 版 torch" if not cuda else "")
    except Exception as exc:
        add("PyTorch", "bad", str(exc), "pip install torch==2.6.0+cu126")

    missing = missing_deps()
    add("训练依赖 faster-whisper / yaml", "ok" if not missing else "bad",
        "已安装" if not missing else "缺少：" + ", ".join(missing),
        "点「一键安装训练依赖」，或 pip install faster-whisper pyyaml" if missing else "")

    data = Path(root) / "custom_data"
    sliced = len(list((data / "sliced").glob("*.wav"))) if (data / "sliced").is_dir() else 0
    add("切片数据", "ok" if sliced else "warn", f"{sliced} 段", "先完成第 1 步切片" if not sliced else "")
    return rows


def train_env_html(cfg):
    rows = train_env_rows(cfg)
    dots = "".join(
        '<div class="gp-train-env-row" style="display:flex;justify-content:space-between;align-items:center;gap:12px;padding:9px 0;'
        f'border-bottom:1px solid var(--gp-border);"><span style="color:var(--gp-ink);font-size:13.5px;">{r["name"]}</span>'
        f'<span style="color:var(--gp-{r["status"]});font-size:12.5px;">'
        f'<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--gp-{r["status"]});margin-right:6px;"></span>'
        f'{r["detail"]}</span></div>'
        for r in rows
    )
    fixes = [r["fix"] for r in rows if r["fix"] and r["status"] != "ok"]
    if fixes:
        code = "".join(f'<div style="padding:3px 0;">{f}</div>' for f in fixes)
        fix_html = ('<div class="gp-train-env-fix" style="background:var(--gp-soft);border:1px solid var(--gp-border);border-radius:10px;'
                    f'padding:12px 14px;margin-top:14px;font-family:var(--gp-mono);font-size:12px;color:var(--gp-grn);">{code}</div>')
    else:
        fix_html = '<div class="gp-train-env-fix" style="color:var(--gp-ok);margin-top:14px;font-size:13px;">✓ 环境就绪，可以开始训练。</div>'
    return '<div class="gp-train-env-check">' + dots + fix_html + '</div>'


