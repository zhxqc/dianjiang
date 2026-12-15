import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from dianjiang.models import WakeConfig
from dianjiang.wakers import cdp_waker, mac_applescript_waker, win_editor, win_uia_waker
from dianjiang.wakers.presets import preset


def editor(name: str = "和 Codex 一起工作", draft: str = "") -> Mock:
    result = Mock()
    result.element_info.element = SimpleNamespace(
        CurrentName=name,
        CurrentHelpText="",
        CurrentClassName="ProseMirror",
        CurrentAutomationId="",
        CurrentIsPassword=False,
    )
    result.is_visible.return_value = True
    result.is_enabled.return_value = True
    result.iface_value.CurrentIsReadOnly = False
    result.iface_value.CurrentValue = draft
    return result


def test_uia_uses_accessibility_name_not_draft_or_search() -> None:
    item = editor()
    assert win_editor.is_chat(item, "")
    item.window_text.assert_not_called()
    item.element_info.element.CurrentIsPassword = True
    assert not win_editor.is_chat(item, "Codex")
    for text in ["Search", "Editor", "terminal", "Monaco chat input", "", "搜索聊天输入框"]:
        assert not win_editor.is_chat(editor(text), "")
    assert win_editor.is_chat(editor("自定义对话区"), "自定义对话")


@pytest.mark.parametrize(
    "case", ["draft", "multiple", "stolen", "changed", "missing", "sent", "fill"]
)
def test_windows_stops_before_unintended_keys(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    box = editor(draft="private contents" if case == "draft" else "")
    window = Mock(handle=17)
    window.descendants.return_value = [box, editor()] if case == "multiple" else [box]
    cfg = preset("Codex", WakeConfig(auto_submit=case != "fill", signal="点将台同步", delay=0))
    autom = Mock()
    focused = [box.element_info.element]
    autom.GetFocusedElement.side_effect = lambda: focused[0]
    autom.CompareElements.side_effect = lambda a, b: a is b
    monkeypatch.setitem(
        sys.modules,
        "pywinauto.uia_defines",
        SimpleNamespace(IUIA=lambda: SimpleNamespace(iuia=autom)),
    )
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(GetForegroundWindow=lambda: 17))
    monkeypatch.setattr(win_uia_waker, "find_window", lambda _: window)
    monkeypatch.setattr(win_uia_waker, "activate", lambda _: None)
    monkeypatch.setattr(win_editor.time, "sleep", lambda _: None)
    monkeypatch.setattr(win_uia_waker, "paste_signal", lambda text, send: send("^v"))
    keys = []

    def send(value: str, pause: float) -> None:
        keys.append(value)
        if value == "^v":
            if case == "stolen":
                focused[0] = editor().element_info.element
            if case != "missing":
                box.iface_value.CurrentValue = cfg.signal + ("extra" if case == "changed" else "")

    monkeypatch.setitem(sys.modules, "pywinauto.keyboard", SimpleNamespace(send_keys=send))
    if case in ("sent", "fill"):
        assert win_uia_waker.send(cfg, "continue") == "continue"
        assert keys == (["^v", "{ENTER}"] if case == "sent" else ["^v"])
    else:
        with pytest.raises(ValueError) as error:
            win_uia_waker.send(cfg, "continue")
        assert "private contents" not in str(error.value)
        assert keys == ([] if case in ("draft", "multiple") else ["^v"])


@pytest.mark.parametrize("case", ["draft", "stolen", "sent", "fill"])
async def test_cdp_checks_draft_and_refuses_enter_after_focus_loss(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    calls = []
    ws = AsyncMock()
    ws.__aenter__.return_value = ws

    async def receive() -> str:
        msg = json.loads(ws.send.await_args.args[0])
        calls.append(msg["method"])
        value = True
        if msg["method"] == "Runtime.evaluate":
            expression = msg["params"]["expression"]
            assert expression.startswith(cdp_waker.CONTROL)
            args = json.loads(expression[len(cdp_waker.CONTROL) + 1 : -1])
            assert args[1] in ("focus", "verify")
            value = not ((case == "stolen" and args[1] == "verify") or case == "draft")
            assert args[3] == ("DJ_SYNC" if args[1] == "verify" else "")
        return json.dumps({"id": msg["id"], "result": {"result": {"value": value}}})

    ws.recv.side_effect = receive
    monkeypatch.setitem(
        sys.modules, "websockets.asyncio.client", SimpleNamespace(connect=lambda _: ws)
    )
    monkeypatch.setattr(cdp_waker, "target", AsyncMock(return_value="ws://localhost:9222"))
    cfg = preset("Codex", WakeConfig(auto_submit=case != "fill", delay=0))
    if case in ("draft", "stolen"):
        with pytest.raises(ValueError, match="草稿|未回车"):
            await cdp_waker.wake(cfg, "continue", "")
    else:
        assert await cdp_waker.wake(cfg, "continue", "") == "continue"
    assert calls.count("Input.insertText") == int(case != "draft")
    assert calls.count("Input.dispatchKeyEvent") == (2 if case == "sent" else 0)


async def test_mac_script_keeps_arguments_out_of_code_and_reports_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = WakeConfig(window="Cursor", signal='中文"暗号', focus_keys="^i", input_label="特定标签")
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr="private"))
    monkeypatch.setattr(mac_applescript_waker.subprocess, "run", run)
    with pytest.raises(ValueError, match="聊天框") as error:
        await mac_applescript_waker.wake(cfg, "new", "")
    args = run.call_args.args[0]
    code = run.call_args.kwargs["input"]
    assert args[4:6] == ["n", "i"] and args[-1] == "特定标签"
    assert cfg.signal not in code and cfg.signal in args and "private" not in str(error.value)
    assert (
        code.index("Draft present")
        < code.index("keystroke cue")
        < code.index("Cue mismatch")
        < code.index("key code 36")
    )
