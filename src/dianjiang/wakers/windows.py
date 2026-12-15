"""Shared aliases and workspace matching for renamed desktop clients."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pywinauto.controls.uiawrapper import UIAWrapper

from ..agents import GROK
from ..models import WakeConfig


def alternatives(name: str) -> tuple[str, ...]:
    if name.casefold() in ("cursor", "grok build", "grok_build", GROK.casefold()):
        return ("Grok Build", "Cursor")
    return (name,)


def title_pattern(pattern: str) -> str:
    if len(alternatives(pattern)) == 2:
        return r"(?i).*(?:Grok Build|Cursor).*"
    return re.sub(r"(?i)Grok Build|Cursor", r"(?i:Grok Build|Cursor)", pattern)


def in_workspace(title: str, workspace: str) -> bool:
    return not workspace or bool(
        re.search(r"(?<![\w.-])" + re.escape(workspace) + r"(?![\w.-])", title, re.I)
    )


def matches(title: str, window: str, workspace: str = "") -> bool:
    return bool(
        window
        and any(n.casefold() in title.casefold() for n in alternatives(window))
        and in_workspace(title, workspace)
    )


def find_window(cfg: WakeConfig) -> UIAWrapper:
    from pywinauto import Desktop
    from pywinauto.application import process_module

    desktop = Desktop(backend="uia")
    try:
        pattern = re.compile(title_pattern(cfg.window))
    except re.error as exc:
        raise ValueError("窗口标题正则无效，请检查工位设置") from exc
    aliases = alternatives(cfg.window)
    processes = {p.casefold().removesuffix(".exe") for p in cfg.process_names}
    if not processes and len(aliases) > 1:
        processes = {n.casefold() for n in aliases}
    deadline = time.monotonic() + (8 if cfg.workspace_title else 0)
    while True:
        found = []
        visible = []
        for item in desktop.windows(visible_only=True, enabled_only=True):
            try:
                title = item.window_text()
                if not title:
                    continue
                path = Path(process_module(item.process_id()))
            except Exception:
                continue  # Window may have closed while enumerating.
            visible.append(f"{title[:70]} ({path.name})")
            if processes and path.stem.casefold() not in processes:
                continue
            if (
                path.name.casefold() == "chatgpt.exe"
                and "codex.exe" in processes
                and "openai.codex_" not in str(path).casefold()
            ):
                continue
            if not in_workspace(title, cfg.workspace_title):
                continue
            if not pattern.match(title) and len(aliases) == 1:
                continue
            found.append(item)
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise ValueError(
                "匹配到多个窗口，请在工位设置中缩小标题范围。"
                + "、".join(w.window_text()[:70] for w in found)
            )
        if time.monotonic() >= deadline:
            expected = ", ".join(aliases)
            if cfg.process_names:
                expected += " / " + ", ".join(cfg.process_names)
            if cfg.workspace_title:
                expected += " / " + cfg.workspace_title
            raise ValueError(
                f"未找到匹配 [{expected}] 的窗口。当前桌面可见窗口包括 "
                + ("、".join(visible[:20]) or "无可访问窗口，请检查桌面会话和权限")
            )
        time.sleep(0.25)


def foreground(window: UIAWrapper) -> None:
    import win32gui

    if win32gui.GetForegroundWindow() != window.handle:
        raise ValueError("目标 IDE 未能置前或已失去焦点，已停止输入。请检查权限并关闭遮挡弹窗")


def activate(window: UIAWrapper) -> None:
    import win32gui

    if win32gui.IsIconic(window.handle):
        window.restore()
    window.set_focus()
    if win32gui.GetForegroundWindow() != window.handle:
        try:
            win32gui.SetForegroundWindow(window.handle)
        except OSError:
            pass
    time.sleep(0.15)
    foreground(window)
