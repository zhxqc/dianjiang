import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import httpx
import pytest
from conftest import Stub

from dianjiang.config import Config, load_config
from dianjiang.hub import web_api
from dianjiang.hub.ide import IDEs
from dianjiang.hub.service import Hub
from dianjiang.models import Task, TaskStatus, WakeConfig, WorktreeInfo
from dianjiang.wakers import cdp_waker
from dianjiang.wakers import win_uia_waker as uia
from dianjiang.wakers.presets import preset


def test_project_accordion(cfg: Config, tmp_path: Path, task: Task) -> None:
    cfg.projects["docs"] = cfg.projects["web"].model_copy(update={"path": tmp_path / "docs"})
    hub = Hub(cfg, Stub(), tmp_path)
    rows = [
        WorktreeInfo(project=n, path=tmp_path / str(i), branch="dev", dirty=False)
        for i, n in enumerate(["web", "docs", "docs"])
    ]
    groups = web_api.tree_groups(hub, rows)
    assert [g["expanded"] for g in groups] == [True, False]
    assert groups[1]["count"] == 2 and groups[1]["path"] == str(tmp_path / "docs")
    rows[-1].dirty = True
    groups = web_api.tree_groups(hub, rows)
    assert [g["expanded"] for g in groups] == [False, True] and groups[1]["dirty"] == 1
    hub.tasks[task.task_id] = task.model_copy(update={"status": TaskStatus.IN_PROGRESS})
    assert all(g["expanded"] for g in web_api.tree_groups(hub, rows))
    rows[-1].dirty = False
    hub.tasks[task.task_id] = task.model_copy(
        update={"status": TaskStatus.IN_REVIEW, "project": "docs"}
    )
    assert [g["active"] for g in web_api.tree_groups(hub, rows)] == [False, True]


def test_original_backup_and_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ide = IDEs(8765, tmp_path)
    key = "Codex-0"
    config = tmp_path / ".codex/config.toml"
    skill = ide.skill_path(key)
    skill.parent.mkdir(parents=True)
    skill.write_bytes(b"original")
    config.write_bytes(b"# original")

    def install() -> dict:
        return ide.install({key: ide.preview(key)["revision"]})

    first = install()
    assert not first["unchanged"]
    backups = list(tmp_path.rglob("*.bak"))
    assert len(backups) == 2
    prior = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in [*backups, skill, config]}
    with monkeypatch.context() as scoped:
        scoped.setattr("dianjiang.hub.ide.atomic_write", Mock(side_effect=AssertionError))
        scoped.setattr("dianjiang.hub.ide.backup_file", Mock(side_effect=AssertionError))
        repeat = install()
        assert repeat["unchanged"] == ["Codex"] and not repeat["changes"]
    assert all((p.read_bytes(), p.stat().st_mtime_ns) == v for p, v in prior.items())
    skill.write_bytes(b"edited after first install")
    updated = install()
    assert len(updated["changes"]) == 1
    assert set(tmp_path.rglob("*.bak")) == set(backups)
    assert all((p.read_bytes(), p.stat().st_mtime_ns) == prior[p] for p in backups)
    ide.rollback(updated["changes"])
    assert skill.read_bytes() == b"edited after first install"


def visible(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop = Mock()
    window = Mock()
    window.window_text.return_value = "示例项目 - 编辑器"
    desktop.windows.return_value = [window]
    monkeypatch.setitem(
        sys.modules, "pywinauto", SimpleNamespace(Desktop=Mock(return_value=desktop))
    )
    monkeypatch.setitem(
        sys.modules,
        "pywinauto.application",
        SimpleNamespace(process_module=lambda pid: "Example.exe"),
    )


async def test_wake_mode_and_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "node.yaml"
    path.write_text(
        "node_id: here\nagents:\n  Cursor:\n    wake: {kind: dry_run}\n    daily_quota: 9  # keep\n  Codex: {}\n",
        encoding="utf8",
    )
    app = web_api.create_app(path, board=Stub(), ides=IDEs(8765, tmp_path / "home"))
    visible(monkeypatch)
    url = "/api/agents/Cursor"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as c,
    ):
        dry = (await c.post(url + "/test", json={})).json()
        assert dry["result"] == "dry_run" and "仅记日志" in dry["message"]
        assert (await c.post(url + "/wake", json={"kind": "win_uia"})).is_success
        saved = load_config(path)
        profile = saved.agents["Cursor"]
        assert not profile.wake.dry_run and profile.wake.process_names == [
            "Cursor.exe",
            "Grok Build.exe",
        ]
        assert saved.agents["Codex"].wake.dry_run and profile.daily_quota == 9
        assert "# keep" in path.read_text(encoding="utf8")

        async def miss(cfg: WakeConfig, mode: str, session: str) -> str:
            uia.find_window(cfg)
            raise AssertionError

        monkeypatch.setattr(web_api, "wake", miss)
        result = await c.post(url + "/test", json={})
        assert result.status_code == 400
        assert all(
            t in result.json()["detail"]
            for t in ["示例项目", "Example.exe", "Grok Build", "Cursor"]
        )
        submissions = []

        async def fake(cfg: WakeConfig, mode: str, session: str) -> str:
            assert mode == "continue"
            submissions.append(cfg.auto_submit)
            return mode

        monkeypatch.setattr(web_api, "wake", fake)
        assert "未回车" in (await c.post(url + "/test", json={})).json()["message"]
        assert (await c.post(url + "/test", json={"auto_submit": True})).is_success
        assert submissions == [False, True] and app.state.hub.cfg.agents["Cursor"].wake.auto_submit
        assert (
            await c.post(url + "/wake", json={"kind": "cdp", "port": 9425, "auto_submit": False})
        ).is_success
        assert (await c.post(url + "/wake", json={"kind": "dry_run"})).is_success
        w = load_config(path).agents["Cursor"].wake
        assert w.dry_run and not w.auto_submit and w.port == 9425


async def test_cdp_connection_message(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(client: httpx.AsyncClient, url: str) -> None:
        raise httpx.ConnectError("unavailable")

    monkeypatch.setattr(httpx.AsyncClient, "get", fail)
    with pytest.raises(ValueError, match="CDP 端口 9222 未开启"):
        await cdp_waker.target(WakeConfig(window="IDE"))


def test_clipboard_and_ime(monkeypatch: pytest.MonkeyPatch) -> None:
    state = ["原有内容"]
    clipboard = SimpleNamespace(
        OpenClipboard=Mock(),
        CloseClipboard=Mock(),
        GetClipboardSequenceNumber=lambda: len(state),
        EnumClipboardFormats=lambda fmt: 0 if fmt else 13,
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", clipboard)
    monkeypatch.setitem(
        sys.modules, "pyperclip", SimpleNamespace(copy=state.append, paste=lambda: state[-1])
    )
    keys = Mock()
    uia.paste_signal("点将台同步", keys)
    assert state == ["原有内容", "点将台同步", "原有内容"]
    keys.assert_called_once_with("^v")
    with pytest.raises(RuntimeError):
        uia.paste_signal("暗号", Mock(side_effect=RuntimeError))
    assert state[-1] == "原有内容"
    uia.paste_signal("暗号", lambda _: state.append("用户新复制"))
    assert state[-1] == "用户新复制"
    clipboard.EnumClipboardFormats = lambda fmt: 0 if fmt else 2
    uia.paste_signal("中文", keys)
    assert state[-1] == "用户新复制" and keys.call_args == call("中文")


def test_restore_focus_and_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    win = Mock(handle=12)
    gui = SimpleNamespace(GetForegroundWindow=lambda: 12, IsIconic=lambda handle: True)
    monkeypatch.setitem(sys.modules, "win32gui", gui)
    keys = Mock()
    monkeypatch.setitem(sys.modules, "pywinauto.keyboard", SimpleNamespace(send_keys=keys))
    monkeypatch.setattr(uia, "find_window", lambda cfg: win)
    monkeypatch.setattr(uia, "focus_editor", Mock())
    monkeypatch.setattr(uia, "paste_signal", lambda text, send: send("^v"))
    w = WakeConfig(
        window="IDE", focus_keys="^i", new_chat_shortcut="^n", delay=0, auto_submit=False
    )
    uia.send(w, "continue")
    assert win.method_calls == [call.restore(), call.set_focus()]
    assert [c.args[0] for c in keys.call_args_list] == ["^i", "^v"]
    keys.reset_mock()
    w.auto_submit = True
    uia.send(w, "new")
    assert [c.args[0] for c in keys.call_args_list] == ["^n", "^i", "^v", "{ENTER}"]
    assert "ChatGPT.exe" in preset("Codex", WakeConfig()).process_names


def test_desktop_presets() -> None:
    ag = preset("Antigravity", WakeConfig())
    grok = preset("grok_build", WakeConfig())
    assert (ag.focus_keys, ag.new_chat_shortcut) == ("^l", "^n")
    assert (grok.focus_keys, grok.new_chat_shortcut) == ("^i", "^+l")
    custom = preset("Cursor", WakeConfig(new_keys="^k", focus_keys="^m", port=9488))
    assert (custom.new_chat_shortcut, custom.focus_keys, custom.port) == ("^k", "^m", 9488)
