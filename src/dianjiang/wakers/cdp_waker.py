import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..models import WakeConfig
from .presets import DEFAULT_INPUT
from .windows import matches

CONTROL = Path(__file__).with_name("cdp_control.js").read_text(encoding="utf-8").strip()


async def target(cfg: WakeConfig) -> str:
    async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
        deadline = asyncio.get_running_loop().time() + (8 if cfg.workspace_title else 0)
        while True:
            try:
                response = await client.get(f"http://127.0.0.1:{cfg.port}/json/list")
                response.raise_for_status()
                pages = [
                    p
                    for p in response.json()
                    if p["type"] == "page"
                    and matches(p["title"], cfg.cdp_window or cfg.window, cfg.workspace_title)
                ]
            except (httpx.ConnectError, httpx.TimeoutException):
                if not cfg.workspace_title:
                    raise ValueError(
                        f"CDP 端口 {cfg.port} 未开启或无响应，请完全退出 IDE 后按启动说明重新打开"
                    ) from None
                pages = []
            except (ValueError, TypeError, KeyError, httpx.HTTPStatusError):
                raise ValueError(
                    f"端口 {cfg.port} 未返回有效的 CDP 页面列表，请核对启动参数"
                ) from None
            if pages or asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(0.25)
    if len(pages) != 1:
        raise ValueError(
            f"CDP 端口 {cfg.port} 找到 {len(pages)} 个匹配窗口，请核对页面标题「{cfg.cdp_window or cfg.window}」并保留一个目标窗口"
        )
    url = pages[0]["webSocketDebuggerUrl"]
    parts = urlsplit(url)
    if (
        parts.scheme != "ws"
        or parts.hostname not in ("127.0.0.1", "localhost")
        or parts.port != cfg.port
    ):
        raise ValueError("CDP 仅允许本机 IDE 地址")
    return url


async def wake(cfg: WakeConfig, mode: str, session: str) -> str:
    try:
        from websockets.asyncio.client import connect
    except ImportError as exc:
        raise ValueError("请安装 cdp 可选依赖") from exc
    url = await target(cfg)
    async with asyncio.timeout(20), connect(url) as ws:
        seq = 0

        async def call(method: str, **params: object) -> dict[str, Any]:
            nonlocal seq
            seq += 1
            await ws.send(json.dumps({"id": seq, "method": method, "params": params}))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") == seq:
                    if "error" in msg or "exceptionDetails" in msg["result"]:
                        raise ValueError("CDP 操作失败，请检查选择器")
                    return msg["result"]

        async def select(selector: str, action: str, label: str = "") -> bool:
            if not selector:
                return False
            # JSON literals only. Task text never becomes executable JavaScript.
            args = json.dumps(
                [
                    selector,
                    action,
                    label,
                    cfg.signal if action == "verify" else "",
                    cfg.input_label.strip(),
                    selector == DEFAULT_INPUT,
                ]
            )
            expression = f"{CONTROL}({args})"
            result = await call("Runtime.evaluate", expression=expression, returnByValue=True)
            return result["result"].get("value") is True

        if mode == "restore":
            mode = "restored" if await select(cfg.session_selector, "click", session) else "new"
        if mode == "new" and not await select(cfg.new_selector, "click"):
            raise ValueError("找不到唯一的新建会话按钮")
        await asyncio.sleep(cfg.delay)
        if not await select(cfg.input_selector, "focus"):
            raise ValueError("找不到唯一且空白的聊天框，请先保存草稿或核对输入框选择器")
        await call("Input.insertText", text=cfg.signal)
        if not await select(cfg.input_selector, "verify"):
            raise ValueError("焦点已变化或暗号内容未确认，未回车，请检查聊天框")
        if not cfg.auto_submit:
            return mode
        for event in ("keyDown", "keyUp"):
            await call(
                "Input.dispatchKeyEvent",
                type=event,
                key="Enter",
                code="Enter",
                windowsVirtualKeyCode=13,
            )
        return mode
