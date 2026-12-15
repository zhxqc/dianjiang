import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from conftest import Stub
from test_setup import FakeCLI

from dianjiang.agents import DSH, GROK
from dianjiang.boards.lark_cli import LarkBoard
from dianjiang.boards.schema import CHINESE
from dianjiang.config import Config, FeishuConfig, load_config
from dianjiang.hub import service, web_api
from dianjiang.hub.cordis import plan_patch
from dianjiang.hub.ide import IDEs, skill_text
from dianjiang.hub.service import Hub
from dianjiang.models import AgentProfile, Task, WakeConfig
from dianjiang.wakers import cdp_waker, mac_applescript_waker, win_uia_waker
from dianjiang.wakers.windows import matches, title_pattern
from dianjiang.workspace.launcher import command


@pytest.mark.parametrize("profile", ["profiles/desktop/", ""])
def test_dsh_install(tmp_path: Path, profile: str) -> None:
    path = tmp_path / ".dsh" / profile / "cordis.patch.yml"
    path.parent.mkdir(parents=True)
    original = b"\xef\xbb\xbf# existing\r\n- insert:\r\n    - id: other\r\n      config: {x: !!js 'foo'}\r\n"
    path.write_bytes(original)
    ide = IDEs(8765, tmp_path)
    entry = next(e for e in ide.scan() if e["recommended"])
    assert entry["display"] == DSH and entry["path"] == str(path)
    batch = ide.install({entry["id"]: entry["revision"]})
    assert path.read_bytes().startswith(original)
    assert Path(str(path) + ".bak").read_bytes() == original
    assert ide.preview(entry["id"])["connected"]
    assert "transport: streamable-http" in path.read_text(encoding="utf8")
    skills = [tmp_path / root / "skills/dianjiang/SKILL.md" for root in (".dsh", ".agents")]
    assert all(p.read_text(encoding="utf8") == skill_text() for p in skills)
    assert not ide.install({entry["id"]: ide.preview(entry["id"])["revision"]})["changes"]
    ide.rollback(batch["changes"])
    assert path.read_bytes() == original and not any(p.exists() for p in skills)


def test_cordis_reject_conflicts() -> None:
    url = "http://127.0.0.1:8765/mcp"
    text, _, _ = plan_patch("[] # test", url)
    assert plan_patch(text, url)[2] and text.endswith("# test")
    for invalid in ("- insert: [", "{}", text + "\n---\n[]", text.replace("8765", "1234")):
        with pytest.raises(ValueError):
            plan_patch(invalid, url)


@pytest.mark.parametrize(("client", "dot"), [("Cursor", ".cursor"), ("Grok Build", ".grok")])
def test_detect_renamed(tmp_path: Path, client: str, dot: str) -> None:
    program = tmp_path / "AppData/Local/Programs" / client / (client + ".exe")
    program.parent.mkdir(parents=True)
    program.touch()
    path = tmp_path / dot / "mcp.json"
    path.parent.mkdir()
    path.write_text('{"keep": true}', encoding="utf8")
    ide = IDEs(8765, tmp_path)
    row = next(e for e in ide.scan() if e["recommended"])
    assert (row["display"], row["program"], row["path"]) == (GROK, str(program), str(path))
    installed = ide.install({row["id"]: row["revision"]})
    assert all(
        (tmp_path / root / "skills/dianjiang/SKILL.md").is_file() for root in (".cursor", ".grok")
    )
    ide.rollback(installed["changes"])
    assert path.read_bytes() == b'{"keep": true}'


@pytest.mark.parametrize(("name", "other"), [("Cursor", "Grok Build"), ("Grok Build", "Cursor")])
async def test_wakers(monkeypatch: pytest.MonkeyPatch, name: str, other: str) -> None:
    cfg = WakeConfig(window=name, workspace_title="s1", delay=0)
    assert matches("s1 - " + other, name, "s1")
    assert not matches("s10 - " + other, name, "s1")
    assert re.match(title_pattern(".*" + name + ".*"), "s1 - " + other)
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(mac_applescript_waker.subprocess, "run", run)
    await mac_applescript_waker.wake(cfg, "new", "")
    assert set(run.call_args.args[0][2:4]) == {"Cursor", "Grok Build"}
    window = Mock()
    window.window_text.return_value = "s1 - " + other
    desktop = Mock()
    desktop.windows.return_value = [window]
    monkeypatch.setitem(
        sys.modules, "pywinauto", SimpleNamespace(Desktop=Mock(return_value=desktop))
    )
    monkeypatch.setitem(
        sys.modules,
        "pywinauto.application",
        SimpleNamespace(process_module=lambda pid: other + ".exe"),
    )
    assert win_uia_waker.find_window(cfg) is window
    url = "ws://localhost:9222/devtools/page/1"

    async def get(client: httpx.AsyncClient, addr: str) -> httpx.Response:
        return httpx.Response(
            200,
            request=httpx.Request("GET", addr),
            json=[
                {"type": "page", "title": "s1 - " + other, "webSocketDebuggerUrl": url},
                {"type": "page", "title": "s10 - " + name},
            ],
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    assert await cdp_waker.target(cfg) == url


@pytest.mark.parametrize("key", ["cursor", "Cursor", "grok_build"])
async def test_alias_board(key: str, task: Task) -> None:
    cfg = Config(node_id="test", agents={key: AgentProfile()})
    assert all(cfg.agent_key(v) == key for v in (GROK, "cursor", "grok_build"))
    async with httpx.AsyncClient() as client:
        board = LarkBoard(
            FeishuConfig(app_token="appX", table_id="tblX", field_mapping=CHINESE),
            client,
            FakeCLI(),
        )
        board.agent_names = (key,)
        board.columns = {k: 1 for k in CHINESE}
        fields = board.encode(task.model_dump() | {"assignee": key})["fields"]
        assert fields["执行工具"] == GROK
        for value in ("cursor", "Cursor", "grok_build", GROK):
            fields["执行工具"] = value
            assert board.parse({"record_id": "recA", "fields": fields}).assignee == key


async def test_open_before_wake(
    tmp_path: Path, cfg: Config, task: Task, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = str(tmp_path / "Cursor.exe")
    profile = AgentProfile(
        launch_command=program, wake=WakeConfig(kind="win_uia", window="Cursor", delay=0)
    )
    cfg.agents = {"cursor": profile}
    hub = Hub(cfg, Stub(task), tmp_path / "state", IDEs(8765, tmp_path))
    task = hub.routed(task.model_copy(update={"assignee": "grok_build"}))
    folder = hub.trees.location(task.project, task.session)
    actions = []

    def launch(app: str, path: Path) -> None:
        assert path == folder and path.is_dir()
        actions.append(app)

    async def wake(w: WakeConfig, mode: str, session: str) -> str:
        actions.append(w.workspace_title)
        return "new"

    monkeypatch.setattr(service, "launch", launch)
    await hub.dispatch(task)
    assert not actions and not folder.exists()
    assert any(str(folder) in item.why for item in hub.logs)
    monkeypatch.setattr(service, "wake", wake)
    profile.wake.dry_run = False
    await hub.dispatch(task)
    assert actions == [program, "s1"]
    profile.open_worktree_on_wake = False
    await hub.dispatch(task)
    assert actions == [program, "s1", ""]


def test_native_arguments(tmp_path: Path) -> None:
    folder = tmp_path / "工作 树"
    exe = tmp_path / "codex.exe"
    exe.touch()
    assert command(str(exe), folder, "win32") == [str(exe), "app", str(folder)]
    assert command("", folder, "win32") == ["explorer.exe", str(folder)]
    app = tmp_path / "Grok Build.app"
    app.mkdir()
    assert command(str(app), folder, "darwin") == ["/usr/bin/open", "-a", str(app), str(folder)]
    assert command("", folder, "darwin") == ["/usr/bin/open", str(folder)]


async def test_local_actions(tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "node.yaml"
    cli = FakeCLI()
    ide = IDEs(8765, tmp_path / "home")
    exe = ide.home / "AppData/Local/Programs/Cursor/Cursor.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    cordis = ide.home / ".dsh/cordis.patch.yml"
    cordis.parent.mkdir()
    cordis.write_bytes(b"[]")
    app = web_api.create_app(path, cli=cli, ides=ide)
    launch = Mock()
    monkeypatch.setattr(web_api, "launch", launch)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as c,
    ):
        assert (await c.post("/api/setup/board", json={"action": "create"})).is_success
        picks = {r["id"]: r["revision"] for r in ide.scan() if r["recommended"]}
        result = await c.post("/api/setup/install", json={"selections": picks})
        assert set(result.json()["names"]) == {"deepseek_harness", "grok_build"}
        options = next(f for f in cli.fields if f["name"] == "执行工具")["options"]
        assert {o["name"] for o in options} == {DSH, GROK}
        assert (
            await c.post("/api/setup/import", json={"projects": [{"path": str(repo)}]})
        ).is_success
        data = (await c.get("/api/worktrees")).json()
        assert data["ides"] == [{"id": "grok_build", "display": GROK}]
        request = {k: data["items"][0][k] for k in ("project", "path")}
        for extra in ({"path": str(tmp_path)}, {"ide": "not-an-ide"}, {"project": "absent"}):
            assert (await c.post("/api/worktrees/open", json=request | extra)).status_code == 400
        launch.assert_not_called()
        for extra, program in [({"ide": "cursor"}, str(exe)), ({}, "")]:
            assert (await c.post("/api/worktrees/open", json=request | extra)).is_success
            launch.assert_called_with(program, repo)
        before = load_config(path)
        actions = list(cli.actions)
        assert (await c.post("/api/setup/reset", json={"confirmed": False})).status_code == 400
        assert load_config(path) == before
        assert (await c.post("/api/setup/reset", json={"confirmed": True})).json() == {
            "bound": False
        }
        after = load_config(path)
        assert not after.feishu.ready and not after.feishu.board_url
        assert (after.projects, after.agents) == (before.projects, before.agents)
        assert not (await c.get("/api/status")).json()["initialized"]
        assert app.state.hub.local["rollback"] and cli.actions == actions


async def test_legacy_select_sync_preserves_text() -> None:
    cli = FakeCLI()
    cli.fields = [
        {"name": "project", "type": "text"},
        {
            "name": "assignee",
            "type": "select",
            "multiple": False,
            "options": [{"name": "cursor", "hue": "Gray"}],
        },
    ]
    async with httpx.AsyncClient() as client:
        board = LarkBoard(FeishuConfig(app_token="appX", table_id="tblX"), client, cli)
        board.choices = {"project": ["demo"], "assignee": [GROK, DSH]}
        await board.sync_choices()
        await board.sync_choices()
        assert not board.conflicts
        assert cli.actions.count("+field-update") == 1
        assert cli.fields[0] == {"name": "project", "type": "text"}
        assert [o["name"] for o in cli.fields[1]["options"]] == ["cursor", GROK, DSH]
        assert board.encode({"assignee": "cursor"})["fields"]["assignee"] == GROK
