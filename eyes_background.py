"""后台观看调度：把“看视频”从主模型链路解耦。

主模型调用 ``bilibili_watch`` / ``bilibili_video`` 或用户发送 ``/看视频`` 时，
插件只登记任务并立即返回；真正的取流 / OCR / ASR / 子代理笔记在后台执行。
完成后通过 AstrBot 的 ``AgentWakeupEvent`` 唤醒同一会话的主模型，把观看结果
和触发时的聊天上下文一起回传，让主模型继续用自己的身份回复，而不是在工具
调用里阻塞等待。

设计要点：
- 并发上限 ``background_max_concurrency``（默认 2）；忙碌时可拒绝或排队；
- 后台任务不占用 AstrBot 本地工具 300s 超时，只保留较长的兜底超时；
- 心跳可选：只写日志，或按模板向会话发送“还在看”提示；
- 每一笔派发/排队/观看/结束都写进 ``eyes_tasks.TaskStore``，WebUI 任务页可查；
- 支持取消：模型调用 ``bilibili_cancel_watch`` 或用户发 ``/取消观看`` 时终止
  排队或正在观看的任务，取消记录同样留档；
- 唤醒失败/平台不可用时退回“直接发一条说明”，不会丢任务结果。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from astrbot.api import logger

try:  # AstrBot >= 4.29 的编程式唤醒 API
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
    from astrbot.core.platform.message_session import MessageSession
except Exception:  # pragma: no cover - 旧版 AstrBot 退回同步执行
    AgentWakeupEvent = None  # type: ignore[assignment]
    MessageSession = None  # type: ignore[assignment]

try:
    from astrbot.core.message.components import Plain
    from astrbot.core.message.message_event_result import MessageChain
except Exception:  # pragma: no cover
    Plain = None  # type: ignore[assignment]
    MessageChain = None  # type: ignore[assignment]

try:
    from . import eyes_tasks as et
except ImportError:  # pragma: no cover - 直接运行测试时
    import eyes_tasks as et  # type: ignore[no-redef]

LOG = "[B站之眼·后台]"
WAKEUP_EXTRA_KEY = "_astrbot_bilibili_eyes_wakeup"
# 唤醒是否真的走到主模型请求；由插件自己的 on_llm_request 打标。
WAKEUP_DELIVERED_EXTRA = "_astrbot_bilibili_eyes_wakeup_delivered"
# 去抖/合并类插件（attention_gate 的 send_gate 等）会把「看起来像群聊消息」的
# 唤醒并进别的请求再 stop_event，导致主模型根本不回。这个标记让它们当成内部请求。
DEBOUNCE_INTERNAL_EXTRA = "_send_gate_internal"
# 唤醒被 stop 后等多久改用「纯内部唤醒」重试一次。
WAKE_RETRY_SECONDS = 25


@dataclass
class WatchTask:
    task_id: str
    kind: str
    label: str
    event: Any
    umo: str
    session: Any
    platform_meta: Any
    context_text: str
    payload: dict = field(default_factory=dict)
    ignored: int = 0
    source: str = "tool"
    created: float = field(default_factory=time.time)
    status: str = "queued"  # queued / running / succeeded / failed / cancelled
    stage: str = "排队中"
    job: Any = None
    started: float = 0.0
    finished: float = 0.0
    error: str = ""
    cancelled: bool = False
    cancel_by: str = ""
    cancel_reason: str = ""
    runner: Callable[["WatchTask"], Awaitable[Any]] | None = None
    build_success: Callable[["WatchTask", Any, str], str] | None = None
    build_failure: Callable[["WatchTask", str], str] | None = None
    on_success: Callable[[Any, str], Any] | None = None

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "kind": self.kind,
            "label": self.label,
            "umo": self.umo,
            "status": self.status,
            "stage": self.stage,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "error": self.error,
        }


class BackgroundWatchManager:
    """有界并发 + 可选排队的后台观看任务管理器。"""

    def __init__(self, plugin: Any):
        self.plugin = plugin
        self._tasks: dict[str, WatchTask] = {}
        self._queue: asyncio.Queue[WatchTask | None] | None = None
        self._workers: list[asyncio.Task] = []
        self._running_jobs: dict[str, asyncio.Task] = {}
        self._running = 0
        self._closed = False
        self._store = None
        self._store_ready = False

    # -- 配置/能力 -----------------------------------------------------

    @staticmethod
    def available() -> bool:
        return AgentWakeupEvent is not None and MessageSession is not None

    def _opt(self, key: str, default: Any = None) -> Any:
        try:
            return self.plugin._opt(key, default)
        except Exception:
            return default

    def _int_opt(self, key: str, default: int = 0) -> int:
        try:
            return int(self._opt(key, default))
        except Exception:
            return default

    def _bool_opt(self, key: str) -> bool:
        try:
            return self.plugin._bool_opt(key)
        except Exception:
            return False

    def _str_opt(self, key: str, default: str = "") -> str:
        value = self._opt(key, default)
        return str(value if value is not None else default)

    def enabled(self) -> bool:
        if self._closed or not self.available():
            return False
        return self._bool_opt("background_enabled")

    @property
    def max_concurrency(self) -> int:
        return max(1, self._int_opt("background_max_concurrency", 2))

    def _busy_policy(self) -> str:
        value = self._str_opt("background_busy_policy", "queue").strip().lower()
        return value if value in ("queue", "reject") else "queue"

    # -- 任务记录 -----------------------------------------------------

    @property
    def store(self):
        """延迟创建任务记录；插件没提供数据目录时返回 None（测试环境）。"""

        if self._store_ready:
            return self._store
        self._store_ready = True
        ready = getattr(self.plugin, "_task_store", None)
        if ready is not None:
            self._store = ready
            return self._store
        try:
            directory = Path(self.plugin._data_dir()) / "tasks"
            self._store = et.TaskStore(directory)
        except Exception as exc:  # pragma: no cover - 测试/异常环境
            logger.info(f"{LOG} 任务记录不可用：{exc}")
            self._store = None
        return self._store

    def _record(
        self,
        task: WatchTask,
        status: str,
        *,
        stage: str = "",
        **fields: Any,
    ) -> None:
        store = self.store
        if store is None:
            return
        try:
            payload = {
                "kind": task.kind,
                "label": task.label,
                "bvid": str(task.payload.get("bvid") or ""),
                "avid": str(task.payload.get("avid") or ""),
                "page": int(task.payload.get("page") or 1),
                "title": str(task.payload.get("title") or ""),
                "up_name": str(task.payload.get("up_name") or ""),
                "umo": task.umo,
                "source": task.source,
                "mode": str(task.payload.get("mode") or ""),
                "ignored": int(task.ignored or 0),
            }
            payload.update(fields)
            store.create(
                task_id=task.task_id,
                status=status,
                stage=stage or et.STATUS_LABELS.get(status, status),
                chat_context=task.context_text,
                **payload,
            )
        except Exception:
            logger.warning(f"{LOG} 任务记录创建失败：task={task.task_id}")

    def _update_record(self, task: WatchTask, **fields: Any) -> None:
        store = self.store
        if store is None:
            return
        try:
            store.update(task.task_id, **fields)
        except Exception:
            logger.debug(f"{LOG} 任务记录更新失败：task={task.task_id}")

    def _finish_record(self, task: WatchTask, status: str, **fields: Any) -> None:
        store = self.store
        if store is None:
            return
        try:
            store.finish(task.task_id, status, **fields)
        except Exception:
            logger.warning(f"{LOG} 任务记录收尾失败：task={task.task_id}")

    # -- 查询 ---------------------------------------------------------

    def _active_tasks(self) -> list[WatchTask]:
        return [
            task
            for task in self._tasks.values()
            if task.status in ("queued", "running")
        ]

    def is_busy_for(self, umo: str) -> bool:
        return any(
            task.umo == umo and task.status in ("queued", "running")
            for task in self._tasks.values()
        )

    def current_job(self, umo: str) -> Any:
        """返回该会话最近一个后台任务的 Job（供帧/OCR 阶段更新使用）。"""

        latest = None
        for task in self._tasks.values():
            if task.umo != umo or task.status not in ("queued", "running"):
                continue
            if latest is None or task.created >= latest.created:
                latest = task
        return latest.job if latest is not None else None

    def snapshot(self) -> dict:
        tasks = sorted(
            self._tasks.values(), key=lambda item: item.created, reverse=True
        )
        store = self.store
        return {
            "running": self._running,
            "queued": sum(1 for item in tasks if item.status == "queued"),
            "max_concurrency": self.max_concurrency,
            "busy_policy": self._busy_policy(),
            "counts": store.counts() if store is not None else {},
            "tasks": [item.to_dict() for item in tasks[:20]],
        }

    def task_list(
        self,
        *,
        statuses: list[str] | None = None,
        limit: int = 100,
        offset: int = 0,
        query: str = "",
        umo: str = "",
    ) -> dict:
        store = self.store
        if store is None:
            return {"rows": [], "total": 0, "counts": {}}
        matched = store.list(
            statuses=statuses,
            limit=10000,
            offset=0,
            query=query,
            umo=umo,
        )
        offset = max(0, int(offset))
        limit = max(1, int(limit))
        rows = matched[offset : offset + limit]
        for row in rows:
            row["status_label"] = et.STATUS_LABELS.get(
                str(row.get("status") or ""), str(row.get("status") or "")
            )
            row["stage_label"] = et.STAGE_LABELS.get(
                str(row.get("stage") or ""), str(row.get("stage") or "")
            )
        return {"rows": rows, "total": len(matched), "counts": store.counts()}

    def task_detail(self, task_id: str) -> dict | None:
        store = self.store
        if store is None:
            return None
        record = store.public(task_id)
        if not record:
            return None
        record["status_label"] = et.STATUS_LABELS.get(
            str(record.get("status") or ""), str(record.get("status") or "")
        )
        record["stage_label"] = et.STAGE_LABELS.get(
            str(record.get("stage") or ""), str(record.get("stage") or "")
        )
        return record

    # -- 取消 ---------------------------------------------------------

    def cancel(
        self,
        *,
        task_id: str = "",
        umo: str = "",
        reason: str = "",
        by: str = "model",
    ) -> dict:
        """取消排队中/正在观看的任务。

        Returns:
            ``{"cancelled": n, "tasks": [...], "reason": "..."}``；找不到任务时
            ``cancelled=0`` 并给出 ``reason`` 说明（none/running_unknown）。
        """

        targets: list[WatchTask] = []
        if task_id:
            task = self._tasks.get(str(task_id).strip())
            if task is not None and task.status in ("queued", "running"):
                targets.append(task)
        else:
            for task in self._tasks.values():
                if task.status not in ("queued", "running"):
                    continue
                if umo and task.umo != umo:
                    continue
                targets.append(task)
        if not targets:
            return {
                "cancelled": 0,
                "tasks": [],
                "reason": "none",
                "message": "没有在排队或观看中的任务",
            }

        cancelled: list[dict] = []
        for task in targets:
            task.cancelled = True
            task.cancel_by = str(by or "model")
            task.cancel_reason = str(reason or "")
            if task.status == "running":
                running = self._running_jobs.get(task.task_id)
                if running is not None:
                    running.cancel()
                else:
                    task.status = "cancelled"
                    task.finished = time.time()
                    task.stage = "已取消"
            else:
                # 排队中：标记后 worker 取到会直接跳过。
                task.status = "cancelled"
                task.finished = time.time()
                task.stage = "已取消"
            store = self.store
            if store is not None:
                try:
                    store.mark_cancelled(
                        task.task_id, by=task.cancel_by, reason=task.cancel_reason
                    )
                except Exception:
                    logger.warning(f"{LOG} 取消记录写入失败：task={task.task_id}")
            cancelled.append(
                {
                    "task_id": task.task_id,
                    "label": task.label,
                    "kind": task.kind,
                    "status": task.status,
                    "was_running": bool(task.started),
                }
            )
            logger.info(
                f"{LOG} 取消任务 {task.task_id}：{task.label} "
                f"by={task.cancel_by} reason={task.cancel_reason or '-'}"
            )
        return {"cancelled": len(cancelled), "tasks": cancelled, "reason": "ok"}

    # -- 派发 ---------------------------------------------------------

    async def dispatch(
        self,
        event: Any,
        *,
        kind: str,
        label: str,
        context_text: str,
        payload: dict,
        runner: Callable[[WatchTask], Awaitable[Any]],
        build_success: Callable[[WatchTask, Any, str], str],
        build_failure: Callable[[WatchTask, str], str],
        on_success: Callable[[Any, str], Any] | None = None,
        ignored: int = 0,
        source: str = "tool",
    ) -> dict:
        """登记一个后台观看任务。

        Returns:
            ``{"ok": True, "status": "started"/"queued", "task_id": ...}`` 或
            ``{"ok": False, "reason": "unsupported"/"busy"/"queue_full"/"closed"}``。
        """

        if self._closed:
            return {"ok": False, "reason": "closed"}
        if not self.enabled():
            return {"ok": False, "reason": "unsupported"}
        try:
            session = MessageSession.from_str(str(event.unified_msg_origin))
            platform = self.plugin.context.get_platform_inst(session.platform_id)
            platform_meta = platform.meta() if platform is not None else None
        except Exception as exc:
            logger.warning(f"{LOG} 无法解析会话/平台，退回同步模式：{exc}")
            return {"ok": False, "reason": "unsupported"}
        if platform_meta is None:
            return {"ok": False, "reason": "unsupported"}

        # 同一会话重复派发同一个视频时直接复用现有任务，避免浪费并发额度。
        for existing in self._tasks.values():
            if (
                existing.umo == str(event.unified_msg_origin)
                and existing.kind == kind
                and existing.label == label
                and existing.status in ("queued", "running")
            ):
                store = self.store
                if store is not None:
                    record = store.get(existing.task_id)
                    if record is not None:
                        store.update(
                            existing.task_id,
                            duplicate_hits=int(record.get("duplicate_hits") or 0) + 1,
                        )
                return {
                    "ok": False,
                    "reason": "duplicate",
                    "task_id": existing.task_id,
                    "status": existing.status,
                }

        running = self._running
        queued = sum(
            1 for item in self._tasks.values() if item.status == "queued"
        )
        in_flight = running + queued
        policy = self._busy_policy()
        if policy == "reject" and in_flight >= self.max_concurrency:
            self._record_rejected(
                event, kind, label, payload, context_text, source, ignored,
                status="rejected", reason="busy",
            )
            return {
                "ok": False,
                "reason": "busy",
                "running": running,
                "queued": queued,
                "max_concurrency": self.max_concurrency,
            }
        queue_limit = max(0, self._int_opt("background_queue_limit", 8))
        if policy == "queue" and in_flight >= self.max_concurrency + queue_limit:
            self._record_rejected(
                event, kind, label, payload, context_text, source, ignored,
                status="rejected", reason="queue_full",
            )
            return {
                "ok": False,
                "reason": "queue_full",
                "running": running,
                "queued": queued,
                "queue_limit": queue_limit,
            }

        task = WatchTask(
            task_id=et.TaskStore.new_id(),
            kind=kind,
            label=label,
            event=event,
            umo=str(event.unified_msg_origin),
            session=session,
            platform_meta=platform_meta,
            context_text=context_text,
            payload=payload,
            ignored=ignored,
            source=source,
            status="queued",
            runner=runner,
            build_success=build_success,
            build_failure=build_failure,
            on_success=on_success,
        )
        task.job = self._new_job()
        self._prune_tasks()
        self._tasks[task.task_id] = task
        self._ensure_workers()
        assert self._queue is not None
        await self._queue.put(task)
        queue_position = max(1, in_flight - self.max_concurrency + 1)
        status = "started" if in_flight < self.max_concurrency else "queued"
        self._record(
            task,
            status,
            stage="排队中" if status == "queued" else "开始观看",
            queue_position=queue_position,
        )
        logger.info(
            f"{LOG} 派发 {task.kind} 任务 {task.task_id}：{task.label} "
            f"status={status} running={running} queued={queued} "
            f"max={self.max_concurrency}"
        )
        return {
            "ok": True,
            "task_id": task.task_id,
            "status": status,
            "position": queue_position,
            "running": running,
            "queued": queued,
        }

    def _record_rejected(
        self,
        event: Any,
        kind: str,
        label: str,
        payload: dict,
        context_text: str,
        source: str,
        ignored: int,
        *,
        status: str,
        reason: str,
    ) -> None:
        store = self.store
        if store is None:
            return
        try:
            store.create(
                task_id=et.TaskStore.new_id(),
                kind=kind,
                label=label,
                bvid=str(payload.get("bvid") or ""),
                page=int(payload.get("page") or 1),
                title=str(payload.get("title") or ""),
                umo=str(getattr(event, "unified_msg_origin", "") or ""),
                source=source,
                status=status,
                stage=et.STATUS_LABELS.get(status, status),
                reason=reason,
                ignored=int(ignored or 0),
                finished=time.time(),
                chat_context=str(context_text or ""),
            )
        except Exception:
            logger.warning(f"{LOG} 拒收记录写入失败：{label}")

    def _new_job(self) -> Any:
        factory = getattr(self.plugin, "_new_background_job", None)
        if callable(factory):
            try:
                return factory()
            except Exception:
                pass
        return None

    def _ensure_workers(self) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue()
        while len(self._workers) < self.max_concurrency:
            self._workers.append(
                asyncio.create_task(self._worker(), name="bili-eyes-watch-worker")
            )

    async def _worker(self) -> None:
        assert self._queue is not None
        while True:
            task = await self._queue.get()
            try:
                if task is None:
                    return
                if task.cancelled or task.status == "cancelled":
                    # 排队期间已被取消：不执行、不唤醒。
                    continue
                # 每个任务跑在自己的子任务里：取消任务只杀子任务，worker 还能接下一个。
                job_task = asyncio.create_task(self._execute(task))
                self._running_jobs[task.task_id] = job_task
                self._running += 1
                try:
                    await job_task
                except asyncio.CancelledError:
                    if job_task.cancelled():
                        continue
                    raise
                except Exception:
                    logger.exception(f"{LOG} 任务执行异常：{task.task_id}")
                finally:
                    self._running -= 1
                    self._running_jobs.pop(task.task_id, None)
            finally:
                self._queue.task_done()

    # -- 执行/唤醒 -----------------------------------------------------

    async def _execute(self, task: WatchTask) -> None:
        if self._closed:
            task.status = "cancelled"
            self._finish_record(task, "cancelled", reason="closed")
            return
        runner = task.runner
        if runner is None:
            task.status = "failed"
            task.error = "runner_missing"
            self._finish_record(task, "failed", error="runner_missing")
            return
        task.status = "running"
        task.started = time.time()
        task.stage = "开始观看"
        self._update_record(
            task, status="running", started=task.started, stage="开始观看"
        )
        heartbeat = asyncio.create_task(
            self._heartbeat(task), name=f"bili-eyes-heartbeat-{task.task_id}"
        )
        progress = asyncio.create_task(
            self._progress(task), name=f"bili-eyes-progress-{task.task_id}"
        )
        timeout = max(0, self._int_opt("background_timeout_seconds", 3600))
        try:
            if timeout > 0:
                material, digest = await asyncio.wait_for(runner(task), timeout)
            else:
                material, digest = await runner(task)
        except asyncio.TimeoutError:
            task.status = "failed"
            task.error = "timeout"
            await self._finish_failure(task, "timeout")
        except asyncio.CancelledError:
            task.status = "cancelled"
            task.finished = time.time()
            task.stage = "已取消"
            store = self.store
            if store is not None:
                try:
                    store.mark_cancelled(
                        task.task_id,
                        by=task.cancel_by or "model",
                        reason=task.cancel_reason,
                    )
                except Exception:
                    logger.debug(f"{LOG} 取消收尾写入失败：task={task.task_id}")
            logger.info(f"{LOG} 后台任务已取消 {task.task_id}：{task.label}")
            raise
        except Exception as exc:
            logger.exception(f"{LOG} 后台任务 {task.task_id} 异常")
            task.status = "failed"
            task.error = type(exc).__name__
            reason = getattr(exc, "reason", "") or "network"
            await self._finish_failure(task, str(reason))
        else:
            task.finished = time.time()
            if not digest:
                task.status = "failed"
                task.error = "subagent_failed"
                await self._finish_failure(task, "subagent_failed")
            else:
                task.status = "succeeded"
                task.stage = "已完成"
                if task.on_success is not None:
                    try:
                        result = task.on_success(material, digest)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception:
                        logger.exception(f"{LOG} 后台任务结果登记失败")
                prompt = (
                    task.build_success(task, material, digest)
                    if task.build_success
                    else str(digest)
                )
                self._sync_job_record(task)
                wake_ok = await self._wake(task, prompt, ok=True)
                self._finish_record(
                    task,
                    "succeeded",
                    wake_ok=wake_ok,
                    note_available=True,
                    transcript_available=True,
                    frames=self._frames_of(task),
                    stage="已完成",
                )
                logger.info(f"{LOG} 后台任务完成 {task.task_id}：{task.label}")
        finally:
            for listener in (heartbeat, progress):
                listener.cancel()
                try:
                    await listener
                except (asyncio.CancelledError, Exception):
                    pass
            task.finished = task.finished or time.time()

    @staticmethod
    def _frames_of(task: WatchTask) -> int:
        job = getattr(task, "job", None)
        try:
            frames = int(getattr(job, "frames", 0) or 0)
        except Exception:
            frames = 0
        if not frames:
            try:
                frames = int(task.payload.get("frames") or 0)
            except Exception:
                frames = 0
        return frames

    async def _finish_failure(self, task: WatchTask, reason: str) -> None:
        prompt = (
            task.build_failure(task, reason)
            if task.build_failure
            else f"观看任务失败：{reason}"
        )
        self._sync_job_record(task)
        wake_ok = await self._wake(task, prompt, ok=False)
        self._finish_record(
            task,
            "failed",
            error=str(task.error or reason),
            reason=str(reason),
            wake_ok=wake_ok,
            frames=self._frames_of(task),
            stage="观看失败",
        )
        logger.info(
            f"{LOG} 后台任务失败 {task.task_id}：{task.label} reason={reason}"
        )

    async def _progress(self, task: WatchTask) -> None:
        """把 Job.stage/标题同步进任务记录，WebUI 才能看到当前在做什么。"""

        last = ""
        last_title = ""
        while task.status == "running":
            await asyncio.sleep(2.0)
            if task.status != "running":
                return
            job = getattr(task, "job", None)
            title = str(getattr(job, "title", "") or "").strip()
            if title and title != last_title:
                last_title = title
                task.payload["title"] = title
                bvid = str(getattr(job, "bvid", "") or "").strip()
                if bvid:
                    task.payload["bvid"] = bvid
                self._update_record(task, title=title, bvid=bvid or task.payload.get("bvid") or "")
            stage = str(getattr(job, "stage", "") or "").strip()
            if not stage or stage == last:
                continue
            last = stage
            task.stage = stage
            self._update_record(task, stage=stage)

    def _sync_job_record(self, task: WatchTask) -> None:
        """结束前把标题/BV/UP/模式/截帧数补进记录，任务详情页才有可读信息。"""

        job = getattr(task, "job", None)
        if job is None:
            return
        title = str(getattr(job, "title", "") or "").strip()
        bvid = str(getattr(job, "bvid", "") or "").strip()
        up_name = str(getattr(job, "up_name", "") or "").strip()
        mode = str(getattr(job, "mode", "") or "").strip()
        try:
            frames = int(getattr(job, "frames", 0) or 0)
        except Exception:
            frames = 0
        if title:
            task.payload["title"] = title
        if bvid:
            task.payload["bvid"] = bvid
        fields: dict[str, Any] = {}
        if title or task.payload.get("title"):
            fields["title"] = title or str(task.payload.get("title") or "")
        if bvid or task.payload.get("bvid"):
            fields["bvid"] = bvid or str(task.payload.get("bvid") or "")
        if up_name:
            fields["up_name"] = up_name
        if mode:
            fields["mode"] = mode
        if frames:
            fields["frames"] = frames
        if fields:
            self._update_record(task, **fields)

    async def _heartbeat(self, task: WatchTask) -> None:
        interval = max(0, self._int_opt("background_heartbeat_seconds", 300))
        if interval <= 0:
            return
        notice = self._bool_opt("background_heartbeat_notice")
        template = self._str_opt(
            "background_notice_template", "还在看…已经看了 {elapsed}（{stage}）"
        )
        last = time.monotonic()
        while task.status == "running":
            await asyncio.sleep(min(30.0, max(5.0, interval)))
            if task.status != "running":
                return
            now = time.monotonic()
            if now - last < interval:
                continue
            last = now
            elapsed = _fmt_elapsed(now - (task.started or now))
            stage = str(task.stage or "处理中")
            logger.info(
                f"{LOG} 心跳 {task.task_id}：{task.label} "
                f"stage={stage} elapsed={elapsed}"
            )
            if not notice or MessageChain is None or Plain is None:
                continue
            text = (
                template.replace("{elapsed}", elapsed)
                .replace("{stage}", stage)
                .replace("{title}", str(task.payload.get("title") or task.label))
                .replace("{bv}", str(task.payload.get("bvid") or ""))
            )
            try:
                await self.plugin.context.send_message(
                    task.session, MessageChain([Plain(text)])
                )
            except Exception as exc:
                logger.warning(f"{LOG} 心跳提示发送失败：{exc}")

    async def _wake(self, task: WatchTask, prompt: str, *, ok: bool) -> bool:
        text = str(prompt or "").strip()
        if not text:
            return False
        source_event = task.event
        try:
            message_obj = getattr(source_event, "message_obj", None)
            # AgentWakeupEvent 会读 message_obj.self_id / sender；测试或残缺事件
            # 缺少这些字段时退化成不挂 source_event，避免整个唤醒失败。
            if (
                message_obj is None
                or getattr(message_obj, "sender", None) is None
                or not getattr(message_obj, "self_id", "")
            ):
                source_event = None
        except Exception:
            source_event = None
        try:
            event = AgentWakeupEvent(
                context=self.plugin.context,
                session=task.session,
                platform_meta=task.platform_meta,
                prompt=text,
                source="plugin",
                source_id="astrbot_plugin_bilibili_eyes",
                source_event=source_event,
            )
            event.set_extra(
                WAKEUP_EXTRA_KEY,
                {
                    "task_id": task.task_id,
                    "kind": task.kind,
                    "status": task.status,
                    "ok": bool(ok),
                },
            )
            # 别让去抖类插件把这次唤醒当成普通群消息合并掉。
            event.set_extra(DEBOUNCE_INTERNAL_EXTRA, True)
            await self.plugin.context.get_event_queue().put(event)
            logger.info(
                f"{LOG} 唤醒主模型：task={task.task_id} umo={task.umo} ok={ok}"
            )
            store = self.store
            if store is not None:
                try:
                    # 只代表「已入队」；主模型真正接手时 on_llm_request 会改写成
                    # 「主模型已接手」，任务页据此区分「没回」是拦了还是慢慢排队。
                    store.update(task.task_id, progress="等待主模型接手")
                except Exception:
                    pass
            self._watch_wake(task, event, text, ok)
            return True
        except Exception:
            logger.exception(f"{LOG} 唤醒主模型失败：task={task.task_id}")
        if MessageChain is None or Plain is None:
            return False
        fallback = (
            "视频看完了，但这次结果没能自动接回对话；可以再问我一次。"
            if ok
            else "这次视频没看成，稍后再试一次吧。"
        )
        try:
            await self.plugin.context.send_message(
                task.session, MessageChain([Plain(fallback)])
            )
        except Exception:
            logger.warning(f"{LOG} 兜底说明发送失败：task={task.task_id}")
        return False

    def _watch_wake(self, task: WatchTask, event: Any, prompt: str, ok: bool) -> None:
        """唤醒入队后盯一眼：被别的插件 stop 掉就换内部唤醒重试一次。"""

        try:
            asyncio.create_task(
                self._wake_watchdog(task, event, prompt, ok),
                name=f"bili-eyes-wake-watch-{task.task_id}",
            )
        except Exception:  # 没有事件循环（测试/同步环境）时直接跳过
            pass

    async def _wake_watchdog(
        self, task: WatchTask, event: Any, prompt: str, ok: bool
    ) -> None:
        delay = max(0, int(WAKE_RETRY_SECONDS))
        if delay:
            await asyncio.sleep(delay)
        if self._closed:
            return
        try:
            getter = getattr(event, "get_extra", None)
            if callable(getter) and getter(WAKEUP_DELIVERED_EXTRA):
                return
            is_stopped = getattr(event, "is_stopped", None)
            if not callable(is_stopped) or not is_stopped():
                # 没被 stop：要么已经进模型，要么还在队列里排队，别重试。
                return
            logger.warning(
                f"{LOG} 唤醒被其它插件拦截，改用内部唤醒重试：task={task.task_id}"
            )
            retry = AgentWakeupEvent(
                context=self.plugin.context,
                session=task.session,
                platform_meta=task.platform_meta,
                prompt=str(prompt),
                source="background_task",
                source_id=task.task_id,
                source_event=None,
            )
            retry.set_extra(
                WAKEUP_EXTRA_KEY,
                {
                    "task_id": task.task_id,
                    "kind": task.kind,
                    "status": task.status,
                    "ok": bool(ok),
                    "retry": True,
                },
            )
            retry.set_extra(DEBOUNCE_INTERNAL_EXTRA, True)
            await self.plugin.context.get_event_queue().put(retry)
            store = self.store
            if store is not None:
                try:
                    store.update(task.task_id, progress="唤醒被拦截，已用内部唤醒重试")
                except Exception:
                    pass
            logger.info(f"{LOG} 内部唤醒重试已入队：task={task.task_id}")
        except Exception:
            logger.exception(f"{LOG} 唤醒重试失败：task={task.task_id}")

    def _prune_tasks(self, keep: int = 60, max_age_seconds: int = 3600) -> None:
        now = time.time()
        for task_id, task in list(self._tasks.items()):
            if task.status in ("queued", "running"):
                continue
            if now - (task.finished or task.created) > max_age_seconds:
                self._tasks.pop(task_id, None)
        if len(self._tasks) > keep:
            finished = sorted(
                (item for item in self._tasks.values() if item.status
                 not in ("queued", "running")),
                key=lambda item: item.created,
            )
            for task in finished[: max(0, len(self._tasks) - keep)]:
                self._tasks.pop(task.task_id, None)

    # -- 关闭 ---------------------------------------------------------

    async def close(self) -> None:
        self._closed = True
        workers = list(self._workers)
        self._workers.clear()
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        # 插件重载时正在跑的任务按「中断」留档，而不是假装还在跑。
        store = self.store
        for task in list(self._tasks.values()):
            if task.status in ("queued", "running"):
                if store is not None:
                    try:
                        store.finish(
                            task.task_id,
                            "interrupted",
                            error="plugin_reload",
                            reason="plugin_reload",
                        )
                    except Exception:
                        pass
        self._tasks.clear()
        self._running_jobs.clear()


def _fmt_elapsed(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, sec = divmod(seconds, 60)
    return f"{minutes} 分 {sec} 秒"


__all__ = ["BackgroundWatchManager", "WatchTask", "WAKEUP_EXTRA_KEY"]
