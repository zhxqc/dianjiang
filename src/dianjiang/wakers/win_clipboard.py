"""Keep non-text clipboard formats untouched. Never restore over a new user copy."""

import time
from collections.abc import Callable


def paste_signal(text: str, keys: Callable[[str], None]) -> None:
    import pyperclip
    import win32clipboard as cb

    cb.OpenClipboard()
    try:
        formats = set()
        fmt = cb.EnumClipboardFormats(0)
        while fmt:
            formats.add(fmt)
            fmt = cb.EnumClipboardFormats(fmt)
        sequence = cb.GetClipboardSequenceNumber()
    finally:
        cb.CloseClipboard()
    if formats - {1, 7, 13, 16}:
        # Rich text, files and images must never be replaced by plain text.
        keys(
            "".join(
                "{" + c + "}" if c in "^%+~(){}" else "{SPACE}" if c == " " else c for c in text
            )
        )
        return
    prior = pyperclip.paste() if formats else ""
    if cb.GetClipboardSequenceNumber() != sequence:
        raise ValueError("剪贴板正在变化，未输入，请重新测试")
    pyperclip.copy(text)
    written = cb.GetClipboardSequenceNumber()
    try:
        if pyperclip.paste() != text:
            raise ValueError("剪贴板写入未确认，已停止粘贴")
        keys("^v")
        time.sleep(0.25)
    finally:
        if cb.GetClipboardSequenceNumber() == written and pyperclip.paste() == text:
            if formats:
                pyperclip.copy(prior)
            else:
                cb.OpenClipboard()
                try:
                    if cb.GetClipboardSequenceNumber() == written:
                        cb.EmptyClipboard()
                finally:
                    cb.CloseClipboard()
