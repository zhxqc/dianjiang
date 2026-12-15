"""Positive chat identification, draft protection and focus continuity for UIA."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pywinauto.controls.uiawrapper import UIAWrapper

from .windows import foreground

CHAT = re.compile(
    r"和 Codex 一起工作|work with codex|ask anything|ask codex|发送消息|输入消息|聊天输入|"
    r"chat input|message (?:deepseek|codex|agent)|ask (?:agent|cursor|grok)|"
    r"chat[-_ ]?(?:input|composer)|(?:agent|chat)[-_ ]?prompt",
    re.I,
)
EXCLUDE = re.compile(r"monaco|code editor|search|查找|搜索|terminal|终端|password|密码", re.I)


def is_chat(editor: UIAWrapper, label: str) -> bool:
    elem = editor.element_info.element
    if elem.CurrentIsPassword or not editor.is_visible() or not editor.is_enabled():
        return False
    name = " ".join(
        (elem.CurrentName or "", elem.CurrentHelpText or "", elem.CurrentAutomationId or "")
    )
    if EXCLUDE.search(name + " " + (elem.CurrentClassName or "")):
        return False
    return label.casefold() in name.casefold() if label else bool(CHAT.search(name))


def content(editor: UIAWrapper) -> str:
    try:
        if editor.iface_value.CurrentIsReadOnly:
            raise ValueError("聊天输入框只读，已停止输入")
        text = editor.iface_value.CurrentValue
    except ValueError:
        raise
    except Exception:
        try:
            text = editor.iface_text.DocumentRange.GetText(128)
        except Exception as exc:
            raise ValueError("无法确认聊天框草稿，已停止输入") from exc
    if not isinstance(text, str):
        raise ValueError("无法确认聊天框内容，已停止输入")
    return text.rstrip("\r\n")


@dataclass
class ChatEditor:
    window: UIAWrapper
    editor: UIAWrapper
    label: str

    def verify(self, cue: str = "") -> None:
        from pywinauto.uia_defines import IUIA

        foreground(self.window)
        automation = IUIA().iuia
        current = automation.GetFocusedElement()
        if (
            not current
            or not automation.CompareElements(self.editor.element_info.element, current)
            or not is_chat(self.editor, self.label)
        ):
            raise ValueError("聊天框焦点已变化，已停止输入")
        if content(self.editor) != cue:
            if cue:
                raise ValueError("未确认输入框内只有完整暗号，未回车，请手动检查")
            raise ValueError("聊天输入框已有草稿，未覆盖，请先保存或清空")


def focus_editor(window: UIAWrapper, label: str = "") -> ChatEditor:
    chats = [e for e in window.descendants(control_type="Edit") if is_chat(e, label.strip())]
    if len(chats) != 1:
        raise ValueError(
            f"已置前，匹配到 {len(chats)} 个聊天框。请打开聊天面板或在工位设置中指定聊天框名称"
        )
    guard = ChatEditor(window, chats[0], label.strip())
    foreground(window)
    guard.editor.set_focus()
    time.sleep(0.1)
    guard.verify()
    return guard
