import asyncio
import time

from ..models import WakeConfig
from .win_clipboard import paste_signal
from .win_editor import focus_editor
from .windows import activate, find_window, foreground


def send(cfg: WakeConfig, mode: str) -> str:
    from pywinauto.keyboard import send_keys

    window = find_window(cfg)
    activate(window)

    def keys(value: str) -> None:
        foreground(window)
        send_keys(value, pause=0.03)

    if mode != "continue":
        new = cfg.new_keys if cfg.new_chat_shortcut is None else cfg.new_chat_shortcut
        if new:
            keys(new)
        else:
            buttons = [
                b
                for b in window.descendants(control_type="Button")
                if b.is_visible()
                and b.window_text().lower()
                in {"new chat", "new conversation", "新聊天", "新对话", "新建会话", "新建对话"}
            ]
            if len(buttons) != 1:
                raise ValueError("未找到唯一的新建会话按钮，请设置新建快捷键")
            foreground(window)
            buttons[0].invoke()
        time.sleep(cfg.delay)
    if cfg.focus_keys:
        keys(cfg.focus_keys)
        time.sleep(cfg.delay)
    editor = focus_editor(window, cfg.input_label)

    def paste(value: str) -> None:
        editor.verify()
        keys(value)

    paste_signal(cfg.signal, paste)
    editor.verify(cfg.signal)
    if cfg.auto_submit:
        keys("{ENTER}")
    return "continue" if mode == "continue" else "new"


def run_on_desktop(cfg: WakeConfig, mode: str) -> str:
    try:
        import pyperclip
        import pythoncom
    except ImportError as exc:
        raise ValueError(
            "Windows 唤醒需要 pywinauto 和 pyperclip，请安装项目的 windows 依赖"
        ) from exc
    pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
    try:
        return send(cfg, mode)
    except ValueError:
        raise
    except ImportError as exc:
        raise ValueError("请安装 pywinauto 及项目的 windows 依赖") from exc
    except pyperclip.PyperclipException as exc:
        raise ValueError("剪贴板暂时被占用，请稍后重试") from exc
    except Exception as exc:
        raise ValueError(
            f"Windows 无法操作 IDE（{type(exc).__name__}），请检查桌面会话和两个程序的权限是否一致"
        ) from exc
    finally:
        pythoncom.CoUninitialize()


async def wake(cfg: WakeConfig, mode: str, session: str) -> str:
    return await asyncio.to_thread(run_on_desktop, cfg, mode)
