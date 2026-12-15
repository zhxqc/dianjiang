"""Local window defaults. User-supplied shortcuts always win."""

from typing import Literal

from ..agents import identity, label
from ..models import Model, Port, WakeConfig


class ModeChange(Model):
    kind: Literal["dry_run", "win_uia", "cdp", "mac_applescript"]
    port: Port | None = None
    focus_keys: str | None = None
    new_chat_shortcut: str | None = None
    auto_submit: bool | None = None
    window: str | None = None
    cdp_window: str | None = None
    input_selector: str | None = None
    input_label: str | None = None
    new_selector: str | None = None


class WakeTest(Model):
    auto_submit: bool = False


DEFAULT_INPUT = '[contenteditable="true"], textarea'


# Title, matching executable names, focus shortcut, new chat, dedicated CDP port.
DEFAULTS = {
    "antigravity": (".+", ["Antigravity.exe"], "^l", "^n", 9222),
    "codex": ("(?i).*(Codex|ChatGPT).*", ["Codex.exe", "ChatGPT.exe"], "", "^n", 9223),
    "grok_build": ("Grok Build", ["Cursor.exe", "Grok Build.exe"], "^i", "^+l", 9224),
    "deepseek_harness": (
        "(?i).*DeepSeek Harness.*",
        ["DeepSeek Harness.exe", "dsh.exe"],
        "",
        "",
        9225,
    ),
}


def preset(name: str, original: WakeConfig) -> WakeConfig:
    key = identity(name).casefold()
    title, processes, focus, new, port = DEFAULTS.get(key, (name, [], "", "^n", 9222))
    values = dict(
        window=title,
        process_names=processes,
        focus_keys=focus,
        new_chat_shortcut=new,
        port=port,
        input_selector=DEFAULT_INPUT,
        new_selector='button[aria-label="New Chat"], button[aria-label="新聊天"]',
        cdp_window={"codex": "ChatGPT", "grok_build": "Grok Build"}.get(key, label(name)),
    )
    user = original.model_dump(exclude_unset=True)
    if original.kind == "cdp" and user.get("window") and not user.get("cdp_window"):
        values["cdp_window"] = user.pop("window")
    if "new_keys" in user and user.get("new_chat_shortcut") is None:
        user["new_chat_shortcut"] = user["new_keys"]
    values.update(user)
    return WakeConfig.model_validate(values)
