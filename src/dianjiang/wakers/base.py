import asyncio
import sys
from typing import Protocol

from ..models import WakeConfig


class IDEWaker(Protocol):
    async def wake(self, cfg: WakeConfig, mode: str, session: str) -> str: ...


desktop_lock = asyncio.Lock()
SIGNAL = "DJ_SYNC"


async def wake(cfg: WakeConfig, mode: str, session: str) -> str:
    if cfg.dry_run or cfg.kind == "dry_run":
        from . import dry_run

        return await dry_run.wake(cfg, mode, session)
    if not cfg.window.strip():
        raise ValueError("请指定唯一目标窗口")
    if cfg.kind == "cdp":
        from . import cdp_waker

        return await cdp_waker.wake(cfg, mode, session)
    if cfg.kind == "mac_applescript" and mode != "continue" and not cfg.new_keys.strip():
        raise ValueError("请指定新建对话快捷键")
    async with desktop_lock:
        if cfg.kind == "win_uia" and sys.platform == "win32":
            from . import win_uia_waker

            return await win_uia_waker.wake(cfg, mode, session)
        if cfg.kind == "mac_applescript" and sys.platform == "darwin":
            from . import mac_applescript_waker

            return await mac_applescript_waker.wake(cfg, mode, session)
        raise ValueError("当前系统不支持该唤醒方式")
