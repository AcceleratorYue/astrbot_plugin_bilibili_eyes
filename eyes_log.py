"""可选日志兼容层。

在 AstrBot 宿主内优先复用 ``astrbot.api.logger``；在离线脚本、独立 CLI、
MCP Server 或其他宿主（如 DSH 工具进程）中自动回退到标准库 ``logging``。
"""

from __future__ import annotations

import logging

try:
    from astrbot.api import logger as logger  # type: ignore[assignment]
except Exception:  # pragma: no cover - 非 AstrBot 宿主回退
    logger = logging.getLogger("bilibili_eyes")  # type: ignore[assignment]
