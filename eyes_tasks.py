"""后台观看任务的持久化记录。

`eyes_background.BackgroundWatchManager` 只持有运行期的协程对象；这里负责把
“派发 → 排队 → 观看 → 完成/失败/取消/拒收”的每一笔都落到磁盘，供 WebUI 任务页
查看，也用于插件重载后把上一次没跑完的任务标记为「已中断」。

设计要点：
- 单文件 JSON（records 上限 ``max_records``），写盘失败不影响主流程；
- 任务 id 短、可读；同一会话重复派发只在原记录上累加 ``duplicate_hits``；
- 载入时把 ``queued`` / ``running`` 的旧记录改成 ``interrupted``（重载即中断）；
- 只保存结果摘要与聊天上下文片段，不保存笔记正文与凭据。
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from astrbot.api import logger

LOG = "[B站之眼·任务]"

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled", "rejected", "duplicate", "interrupted")

STATUS_LABELS = {
    "queued": "排队中",
    "running": "正在观看",
    "succeeded": "已完成",
    "failed": "观看失败",
    "cancelled": "已取消",
    "rejected": "已拒收",
    "duplicate": "重复派发",
    "interrupted": "已中断",
}

STAGE_LABELS = {
    "排队中": "排队中",
    "开始观看": "开始观看",
    "读取视频信息": "读取视频信息",
    "命中缓存": "命中缓存",
    "识别内嵌字幕": "识别内嵌字幕",
    "整理内容": "整理内容",
    "音频转录": "音频转录",
    "内嵌字幕 OCR": "内嵌字幕 OCR",
    "取播放器信息": "取播放器信息",
    "取评论": "取评论",
    "统计弹幕": "统计弹幕",
    "增强取帧": "增强取帧",
    "极致取帧": "极致取帧",
    "截帧": "截帧",
}

# 可以展示给前端的字段白名单，避免把 event / 内部对象带出去。
_PUBLIC_FIELDS = (
    "task_id",
    "kind",
    "label",
    "bvid",
    "avid",
    "page",
    "title",
    "up_name",
    "umo",
    "source",
    "status",
    "stage",
    "mode",
    "created",
    "started",
    "finished",
    "duration",
    "queue_position",
    "error",
    "reason",
    "wake_ok",
    "note_available",
    "transcript_available",
    "frames",
    "ignored",
    "context_chars",
    "duplicate_hits",
    "cancel_by",
    "cancel_reason",
    "cancelled_at",
    "progress",
)

# 聊天上下文只留摘要，前端按需截断展示。
_CONTEXT_PREVIEW_CHARS = 600


class TaskStore:
    """后台观看任务的落盘记录（线程内单事件循环使用）。"""

    def __init__(
        self,
        directory: Path,
        *,
        max_records: int = 300,
        keep_days: int = 14,
    ):
        self.directory = Path(directory)
        self.path = self.directory / "watch_tasks.json"
        self.max_records = max(20, int(max_records))
        self.keep_seconds = max(1, int(keep_days)) * 86400
        self._records: dict[str, dict] = {}
        self._order: list[str] = []
        self._contexts: dict[str, str] = {}
        self.directory.mkdir(parents=True, exist_ok=True)
        self.load()

    # -- 读写 ---------------------------------------------------------

    def load(self) -> None:
        self._records = {}
        self._order = []
        if not self.path.is_file():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(f"{LOG} 读取任务记录失败：{exc}")
            return
        records = payload.get("records") if isinstance(payload, dict) else None
        if not isinstance(records, list):
            return
        for item in records:
            if not isinstance(item, dict):
                continue
            task_id = str(item.get("task_id") or "").strip()
            if not task_id:
                continue
            record = {key: item.get(key) for key in _PUBLIC_FIELDS if key in item}
            record["task_id"] = task_id
            if record.get("status") in ACTIVE_STATUSES:
                # 上次运行没有收尾：进程已经重启，任务不可能还在跑。
                record["status"] = "interrupted"
                record["error"] = record.get("error") or "plugin_restart"
                record["finished"] = record.get("finished") or time.time()
                record["stage"] = "已中断"
            self._records[task_id] = record
            self._order.append(task_id)

    def _flush(self) -> None:
        payload = {
            "version": 1,
            "updated": time.time(),
            "records": [self._records[task_id] for task_id in self._order if task_id in self._records],
        }
        tmp = self.path.with_suffix(".json.tmp")
        try:
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except Exception as exc:
            logger.warning(f"{LOG} 写入任务记录失败：{exc}")

    # -- 增删改查 -----------------------------------------------------

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:10]

    def create(self, **fields: Any) -> dict:
        task_id = str(fields.get("task_id") or self.new_id())
        record: dict[str, Any] = {
            "task_id": task_id,
            "kind": str(fields.get("kind") or "video"),
            "label": str(fields.get("label") or ""),
            "bvid": str(fields.get("bvid") or ""),
            "avid": str(fields.get("avid") or ""),
            "page": int(fields.get("page") or 1),
            "title": str(fields.get("title") or ""),
            "up_name": str(fields.get("up_name") or ""),
            "umo": str(fields.get("umo") or ""),
            "source": str(fields.get("source") or "tool"),
            "status": str(fields.get("status") or "queued"),
            "stage": str(fields.get("stage") or STATUS_LABELS.get(str(fields.get("status") or "queued"), "排队中")),
            "mode": str(fields.get("mode") or ""),
            "created": float(fields.get("created") or time.time()),
            "started": float(fields.get("started") or 0.0),
            "finished": float(fields.get("finished") or 0.0),
            "duration": float(fields.get("duration") or 0.0),
            "queue_position": int(fields.get("queue_position") or 0),
            "error": str(fields.get("error") or ""),
            "reason": str(fields.get("reason") or ""),
            "wake_ok": bool(fields.get("wake_ok")),
            "note_available": bool(fields.get("note_available")),
            "transcript_available": bool(fields.get("transcript_available")),
            "frames": int(fields.get("frames") or 0),
            "ignored": int(fields.get("ignored") or 0),
            "context_chars": 0,
            "duplicate_hits": int(fields.get("duplicate_hits") or 0),
            "cancel_by": "",
            "cancel_reason": "",
            "cancelled_at": 0.0,
            "progress": str(fields.get("progress") or ""),
        }
        self._records[task_id] = record
        self._order.append(task_id)
        self._store_context(task_id, str(fields.get("chat_context") or ""))
        self.prune()
        self._flush()
        return dict(record)

    def _store_context(self, task_id: str, context: str) -> None:
        """聊天上下文单独存放（体积大，不进主记录）。"""

        text = str(context or "").strip()
        if text:
            self._contexts[task_id] = text[:_CONTEXT_PREVIEW_CHARS]
            record = self._records.get(task_id)
            if isinstance(record, dict):
                record["context_chars"] = len(text)
        else:
            self._contexts.pop(task_id, None)

    def context(self, task_id: str) -> str:
        return str(getattr(self, "_contexts", {}).get(task_id) or "")

    def update(self, task_id: str, flush: bool = True, **fields: Any) -> dict | None:
        record = self._records.get(task_id)
        if record is None:
            return None
        for key, value in fields.items():
            if key == "chat_context":
                self._store_context(task_id, str(value or ""))
                continue
            if key in _PUBLIC_FIELDS or key in ("status", "stage"):
                record[key] = value
        if record.get("started") and record.get("finished"):
            record["duration"] = max(
                0.0, float(record["finished"]) - float(record["started"])
            )
        if flush:
            self._flush()
        return dict(record)

    def finish(
        self,
        task_id: str,
        status: str,
        *,
        error: str = "",
        reason: str = "",
        wake_ok: bool = False,
        note_available: bool = False,
        transcript_available: bool = False,
        frames: int = 0,
        stage: str = "",
    ) -> dict | None:
        now = time.time()
        record = self.update(
            task_id,
            status=status,
            stage=stage or STATUS_LABELS.get(status, status),
            finished=now,
            error=error,
            reason=reason,
            wake_ok=wake_ok,
            note_available=note_available,
            transcript_available=transcript_available,
            frames=frames,
        )
        if record is not None and not record.get("started"):
            # 排队中被取消/拒收：没有 started，用 created 估算等待时长。
            record["duration"] = max(0.0, now - float(record.get("created") or now))
            self._flush()
        return record

    def mark_cancelled(
        self, task_id: str, *, by: str = "model", reason: str = ""
    ) -> dict | None:
        now = time.time()
        record = self.update(
            task_id,
            status="cancelled",
            stage="已取消",
            finished=now,
            cancel_by=str(by or "model"),
            cancel_reason=str(reason or ""),
            cancelled_at=now,
        )
        return record

    def get(self, task_id: str) -> dict | None:
        record = self._records.get(str(task_id or "").strip())
        return dict(record) if record else None

    def find_active(self, umo: str = "", kind: str = "", label: str = "") -> list[dict]:
        rows = []
        for task_id in self._order:
            record = self._records.get(task_id)
            if not record or record.get("status") not in ACTIVE_STATUSES:
                continue
            if umo and record.get("umo") != umo:
                continue
            if kind and record.get("kind") != kind:
                continue
            if label and record.get("label") != label:
                continue
            rows.append(dict(record))
        return rows

    def list(
        self,
        *,
        statuses: Iterable[str] | None = None,
        limit: int = 100,
        offset: int = 0,
        query: str = "",
        umo: str = "",
        include_active_first: bool = True,
    ) -> list[dict]:
        wanted = {str(item) for item in statuses} if statuses else set()
        needle = str(query or "").strip().lower()
        rows: list[dict] = []
        for task_id in self._order:
            record = self._records.get(task_id)
            if not record:
                continue
            if wanted and record.get("status") not in wanted:
                continue
            if umo and record.get("umo") != umo:
                continue
            if needle:
                haystack = " ".join(
                    str(record.get(key) or "")
                    for key in ("title", "label", "bvid", "umo", "task_id", "up_name")
                ).lower()
                if needle not in haystack:
                    continue
            rows.append(dict(record))
        rows.sort(key=lambda item: float(item.get("created") or 0), reverse=True)
        if include_active_first:
            active = [item for item in rows if item.get("status") in ACTIVE_STATUSES]
            done = [item for item in rows if item.get("status") not in ACTIVE_STATUSES]
            rows = active + done
        return rows[offset : offset + max(1, int(limit))]

    def counts(self) -> dict:
        counts = {status: 0 for status in STATUS_LABELS}
        for record in self._records.values():
            status = str(record.get("status") or "")
            if status in counts:
                counts[status] += 1
            else:
                counts[status] = counts.get(status, 0) + 1
        counts["total"] = len(self._records)
        return counts

    def public(self, task_id: str) -> dict | None:
        record = self.get(task_id)
        if record is None:
            return None
        record["chat_context"] = self.context(task_id)
        return record

    # -- 维护 ---------------------------------------------------------

    def prune(self, now: float | None = None) -> int:
        now = float(now or time.time())
        removed = 0
        keep: list[str] = []
        for task_id in self._order:
            record = self._records.get(task_id)
            if record is None:
                continue
            if record.get("status") in ACTIVE_STATUSES:
                keep.append(task_id)
                continue
            stamp = float(record.get("finished") or record.get("created") or 0)
            if stamp and now - stamp > self.keep_seconds:
                self._records.pop(task_id, None)
                getattr(self, "_contexts", {}).pop(task_id, None)
                removed += 1
                continue
            keep.append(task_id)
        self._order = keep
        overflow = len(self._order) - self.max_records
        if overflow > 0:
            for task_id in list(self._order):
                if overflow <= 0:
                    break
                record = self._records.get(task_id)
                if record is None:
                    self._order.remove(task_id)
                    continue
                if record.get("status") in ACTIVE_STATUSES:
                    continue
                self._records.pop(task_id, None)
                getattr(self, "_contexts", {}).pop(task_id, None)
                self._order.remove(task_id)
                overflow -= 1
                removed += 1
        return removed

    def clear(self, statuses: Iterable[str] | None = None) -> int:
        wanted = {str(item) for item in statuses} if statuses else set(TERMINAL_STATUSES)
        removed = 0
        keep: list[str] = []
        for task_id in self._order:
            record = self._records.get(task_id)
            if record is None:
                continue
            if record.get("status") in ACTIVE_STATUSES:
                keep.append(task_id)
                continue
            if wanted and record.get("status") not in wanted:
                keep.append(task_id)
                continue
            self._records.pop(task_id, None)
            getattr(self, "_contexts", {}).pop(task_id, None)
            removed += 1
        self._order = keep
        if removed:
            self._flush()
        return removed


__all__ = [
    "ACTIVE_STATUSES",
    "STAGE_LABELS",
    "STATUS_LABELS",
    "TERMINAL_STATUSES",
    "TaskStore",
]
