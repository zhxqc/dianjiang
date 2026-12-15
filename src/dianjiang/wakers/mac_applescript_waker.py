import asyncio
import subprocess

from ..models import WakeConfig
from .windows import alternatives

SCRIPT = """
on run argv
    set {firstName, secondName, newKey, focusKey, pauseTime, cue, folderName, submitFlag, chatLabel} to argv
    tell application "System Events"
        repeat 32 times
            set clients to (application processes whose name is firstName or name is secondName)
            if (count of clients) is not 0 or folderName is "" then exit repeat
            delay 0.25
        end repeat
        if (count of clients) is not 1 then error "Ambiguous IDE"
        set client to item 1 of clients
        set appName to name of client
        set frontmost of client to true
        delay (pauseTime as real)
        if folderName is not "" then
            repeat 32 times
                if exists front window of client then
                    if my workspaceMatches(name of front window of client, folderName) then exit repeat
                end if
                delay 0.25
            end repeat
            if not my workspaceMatches(name of front window of client, folderName) then error "Workspace mismatch"
        end if
        if (name of first application process whose frontmost is true) is not appName then error "Window mismatch"
        if newKey is not "" then
            keystroke newKey using {MODIFIERS}
            delay (pauseTime as real)
        end if
        if focusKey is not "" then
            keystroke focusKey using {MODIFIERS}
            delay (pauseTime as real)
        end if
        if (name of first application process whose frontmost is true) is not appName then error "Window mismatch"
        if folderName is not "" then
            if not my workspaceMatches(name of front window of client, folderName) then error "Workspace mismatch"
        end if
        set editorRef to value of attribute "AXFocusedUIElement" of client
        if (role of editorRef) is not in {"AXTextArea", "AXTextField"} then error "Unknown editor"
        if (subrole of editorRef) is "AXSecureTextField" then error "Unknown editor"
        set hintText to ""
        repeat with hintKey in {"AXTitle", "AXDescription", "AXPlaceholderValue", "AXIdentifier"}
            try
                set hintText to hintText & " " & (value of attribute (contents of hintKey) of editorRef as text)
            end try
        end repeat
        set chatHints to {"chat", "composer", "message", "ask anything", "聊天", "消息", "和 Codex 一起工作"}
        if chatLabel is not "" then set chatHints to {chatLabel}
        set recognized to false
        repeat with hint in chatHints
            if hintText contains (contents of hint) then set recognized to true
        end repeat
        if not recognized or hintText contains "search" or hintText contains "搜索" then error "Unknown editor"
        if (value of editorRef) is not "" then error "Draft present"
        keystroke cue
        delay 0.2
        if frontmost of client is false then error "Window mismatch"
        if (value of attribute "AXFocusedUIElement" of client) is not editorRef then error "Focus changed"
        if (value of editorRef) is not cue then error "Cue mismatch"
        if submitFlag is "yes" then key code 36
    end tell
end run

on workspaceMatches(windowName, folderName)
    return (" " & windowName & " ") contains (" " & folderName & " ")
end workspaceMatches
"""


async def wake(cfg: WakeConfig, mode: str, session: str) -> str:
    names = alternatives(cfg.window)
    mods = ", ".join(f"{key} down" for key in cfg.mac_modifiers)
    key = "" if mode == "continue" else cfg.new_keys.removeprefix("^")
    focus = cfg.focus_keys.removeprefix("^")
    if len(key) > 1 or len(focus) > 1:
        raise ValueError("macOS 快捷键请使用单个字符，修饰键用 mac_modifiers 配置")
    result = await asyncio.to_thread(
        subprocess.run,
        [
            "osascript",
            "-",
            names[0],
            names[-1],
            key,
            focus,
            str(cfg.delay),
            cfg.signal,
            cfg.workspace_title,
            "yes" if cfg.auto_submit else "no",
            cfg.input_label.strip(),
        ],
        input=SCRIPT.replace("MODIFIERS", mods),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    if result.returncode:
        raise ValueError("macOS 未确认唯一的空白聊天框或完整暗号，请检查辅助功能权限、草稿与焦点")
    return "continue" if mode == "continue" else "new"
