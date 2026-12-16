"""B站之眼官方插件间服务协议（AstrBot 4.30.4+）。"""

from __future__ import annotations

from typing import Any, Protocol

try:
    from .service_compat import service_contract
except ImportError:  # pragma: no cover
    from service_compat import service_contract  # type: ignore[no-redef]


@service_contract("bilibili-video")
class BilibiliVideoService(Protocol):
    """供 B站之手等下游插件读取当前会话最近一次观影结果。"""

    async def get_last_video(self, umo: str) -> dict[str, Any] | None:
        """只读返回最近一次视频信息（超过有效窗口或非视频返回 None）。"""
        ...

    async def has_recent_video(self, umo: str) -> bool:
        """判断当前会话是否有仍处于有效窗口内的观看记录。"""
        ...
