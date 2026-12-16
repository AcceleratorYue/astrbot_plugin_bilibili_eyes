"""AstrBot 4.30.4+ 官方插件间服务兼容层（旧宿主与离线单测环境自动降级）。"""

from __future__ import annotations

import logging
from typing import Any, Callable, Sequence

logger = logging.getLogger("astrbot")

try:  # AstrBot >= 4.30.4
    from astrbot.api.star import (
        ServiceRequirement,
        ServiceUnavailableError,
        requires_services,
        service_contract,
    )

    HAS_PLUGIN_SERVICE = True
except Exception:  # pragma: no cover - AstrBot < 4.30.4 或桩测试环境
    HAS_PLUGIN_SERVICE = False

    class ServiceUnavailableError(RuntimeError):  # type: ignore[no-redef]
        """插件服务不可用时抛出。"""

    class ServiceRequirement:  # type: ignore[no-redef]
        def __init__(self, field: str, plugin_id: str, service_id: str) -> None:
            self.field = field
            self.plugin_id = plugin_id
            self.service_id = service_id

    def service_contract(_service_id: str) -> Callable[[type], type]:  # type: ignore[no-redef]
        return lambda cls: cls

    def requires_services(  # type: ignore[no-redef]
        _requirements: Sequence[ServiceRequirement],
    ) -> Callable[[type], type]:
        return lambda cls: cls


def provide_services(context: Any, *registrations: tuple[type, Any]) -> bool:
    """在 initialize() 内发布插件服务；旧宿主或无 _lifecycle 时静默跳过。"""
    if not HAS_PLUGIN_SERVICE or context is None:
        return False
    registry = getattr(context, "service", None)
    if registry is None or not callable(getattr(registry, "provide", None)):
        return False
    try:
        registry.provide(*registrations)
        return True
    except RuntimeError as exc:
        # 单元测试直接 await plugin.initialize() 未走 StarManager._lifecycle 时容错跳过
        logger.debug("跳过插件服务注册（非生命周期上下文）: %s", exc)
        return False
    except Exception as exc:
        logger.warning("注册插件服务失败: %s", exc)
        return False


def attach_component(context: Any, component: Any) -> bool:
    """在 initialize() 内挂载带 @requires_services 的协作组件。"""
    if not HAS_PLUGIN_SERVICE or context is None or component is None:
        return False
    registry = getattr(context, "service", None)
    if registry is None or not callable(getattr(registry, "attach", None)):
        return False
    try:
        registry.attach(component)
        return True
    except RuntimeError as exc:
        logger.debug("跳过服务组件挂载（非生命周期上下文）: %s", exc)
        return False
    except Exception as exc:
        logger.warning("挂载服务组件失败: %s", exc)
        return False


def probe_service(context: Any, plugin_id: str, service_id: str) -> bool:
    """零等待探测远端插件服务当前是否可用。"""
    if not HAS_PLUGIN_SERVICE or context is None:
        return False
    registry = getattr(context, "service", None)
    probe = getattr(registry, "probe", None)
    if not callable(probe):
        return False
    try:
        return bool(probe(plugin_id, service_id))
    except Exception:
        return False


async def require_service(
    context: Any,
    plugin_id: str,
    service_id: str,
    *,
    timeout: float = 0.0,
) -> Any | None:
    """按需获取插件服务句柄；不可用或旧宿主返回 None。"""
    if not HAS_PLUGIN_SERVICE or context is None:
        return None
    registry = getattr(context, "service", None)
    req = getattr(registry, "require", None)
    if not callable(req):
        return None
    try:
        return await req(plugin_id, service_id, timeout=timeout)
    except Exception:
        return None
