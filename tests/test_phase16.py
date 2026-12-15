import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_setup import FakeCLI

from dianjiang.boards.feishu_bitable import FeishuBitable
from dianjiang.boards.lark_cli import LarkBoard
from dianjiang.boards.schema import CHINESE, LABELS, LEGACY, ORDER, field
from dianjiang.config import FeishuConfig, load_config
from dianjiang.hub.ide import IDEs, skill_text
from dianjiang.hub.projects import Scan, scan
from dianjiang.hub.web_api import create_app
from dianjiang.models import Task, TaskStatus
from dianjiang.workspace.git_worktree import git


def compact() -> FeishuConfig:
    return FeishuConfig(app_token="appX", table_id="tblX", field_mapping=CHINESE)


@pytest.mark.parametrize("status", list(TaskStatus))
async def test_chinese_values(status: TaskStatus) -> None:
    assert (
        list(CHINESE.values())
        == "任务标题 状态 所属项目 执行工具 验收人 需求与验收 执行汇报 审核意见 任务编号 工作流会话 独占桌面 前置依赖 工作分支 执行机器 重试次数".split()
    )
    assert list(LABELS.values()) == "待开始 待执行 执行中 待验收 已打回 已完成 已阻塞".split()
    cfg = compact()
    cli = FakeCLI()
    cli.fields = [field(cfg, k, cli=True) for k in ORDER]
    assert len({o["hue"] for o in cli.fields[1]["options"]}) == 7
    assert [field(cfg, k, cli=False)["type"] for k in ORDER] == [
        1,
        3,
        3,
        3,
        1,
        1,
        1,
        1,
        1,
        1,
        7,
        1,
        1,
        1,
        2,
    ]
    async with httpx.AsyncClient() as c:
        board = LarkBoard(cfg, c, cli)
        await board.require_columns()
        task = Task(
            task_id="a",
            project="网站",
            assignee="Cursor",
            title="首页",
            status=status,
            description="第一行\n第二行",
            acceptance_criteria="检查布局",
            session_key="home",
            session_mode="continue",
            target_node="pc",
            exclusive=True,
            retry_count=2,
            depends_on=["pre"],
        )
        data = board.encode(task.model_dump())["fields"]
        assert data["状态"] == LABELS[status] and data["工作流会话"] == "home" and len(data) == 15
        row = board.parse({"record_id": "recA", "fields": data})
        assert (
            row.status == status
            and row.description == task.description
            and row.acceptance_criteria == task.acceptance_criteria
        )
        assert (
            row.session_mode == "continue"
            and row.exclusive
            and row.retry_count == 2
            and row.depends_on == ["pre"]
        )
        assert row.target_node == "pc"
        data["工作流会话"] = "新建:home"
        row = board.parse({"record_id": "recA", "fields": data})
        assert row.session == "home" and row.session_mode == "new"
        data["工作流会话"] = ""
        row = board.parse({"record_id": "recA", "fields": data})
        assert row.session == "task-a" and row.session_mode == "new"


async def test_machine_and_old_board(task: Task) -> None:
    cli = FakeCLI()
    cfg = compact()
    cli.fields = [field(cfg, k, cli=True) for k in ORDER]
    async with httpx.AsyncClient() as c:
        board = LarkBoard(cfg, c, cli)
        value = await board.create(task)
        assert value.status == TaskStatus.READY
        claimed = await board.claim_task(value, "pc")
        assert claimed.claimed_node == "pc" and cli.row["执行机器"] == "pc"
        assert cli.row["状态"] == "执行中"
        cli.row["状态"] = "待执行"
        cli.row["执行机器"] = "other"
        with pytest.raises(ValueError, match="冲突"):
            await board.claim_task((await board.list_tasks())[0], "pc")
        cli.row["执行机器"] = ""
        cli.row.pop("任务编号")
        row = (await board.list_tasks())[0]
        assert row.task_id == "rec1"
        old = FeishuConfig(app_token="appX", table_id="tblX")
        cli.fields = [field(old, k, cli=True) for k in LEGACY]
        cli.fields[2]["options"] = [o for o in cli.fields[2]["options"] if o["name"] != "TODO"]
        cli.row = task.model_dump(mode="json")
        cli.row.pop("record_id")
        cli.row["depends_on"] = ""
        cli.row["session_mode"] = "new"
        cli.row["session_key"] = "legacy"
        legacy = LarkBoard(old, c, cli)
        assert (await legacy.list_tasks())[0].session == "legacy"
        assert not legacy.conflicts
        await legacy.complete_status()
        assert len(cli.fields[2]["options"]) == 7
        await legacy.complete_status()
        assert cli.actions.count("+field-update") == 1


def test_scan_depth_exclusions(repo: Path, tmp_path: Path) -> None:
    (repo / "next.config.ts").touch()
    inner = tmp_path / "group" / "other"
    inner.parent.mkdir()
    git(tmp_path, "clone", str(repo), str(inner))
    for name in ["fork-repo", ".venv", "node_modules", ".git-cache"]:
        (tmp_path / name / ".git").mkdir(parents=True)
    first = scan(Scan(root=str(tmp_path), depth=1))
    assert len(first["projects"]) == 1 and first["projects"][0]["web"]
    second = scan(Scan(root=str(tmp_path), depth=2))
    assert len(second["projects"]) == 2
    assert all(r["last_commit"] and r["branch"] == "main" for r in second["projects"])
    with pytest.raises(ValueError):
        Scan(root=str(tmp_path), depth=4)


def setup_files(home: Path) -> IDEs:
    ide = IDEs(8765, home)
    for key in ("Codex-0", "Cursor-0", "Antigravity-0"):
        path = Path(ide.preview(key)["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# original\r\n" if path.suffix == ".toml" else b'{"keep":true}')
    old = ide.skill_path("Cursor-0")
    old.parent.mkdir(parents=True)
    old.write_bytes(b"original skill\r\n")
    return ide


def test_batch_rollback_and_selection(tmp_path: Path) -> None:
    ide = setup_files(tmp_path)
    alt = tmp_path / ".gemini/antigravity-ide/mcp_config.json"
    alt.parent.mkdir()
    alt.write_text("{}", encoding="utf-8")
    rows = ide.scan()
    picks = {r["id"]: r["revision"] for r in rows if r["recommended"]}
    assert len(picks) == 3
    batch = ide.install(picks)
    assert len(batch["changes"]) == 7
    assert all(
        ide.preview(k)["connected"]
        and ide.skill_path(k).read_text(encoding="utf-8") == skill_text()
        for k in picks
    )
    assert all(Path(r["backup"]).exists() for r in batch["changes"] if r["before"])
    assert not ide.install({k: ide.preview(k)["revision"] for k in picks})["changes"]
    file = ide.skill_path("Codex-0")
    prior = file.read_bytes()
    file.write_bytes(b"user edits")
    with pytest.raises(ValueError, match="变化"):
        ide.rollback(batch["changes"])
    assert ide.preview("Cursor-0")["connected"]
    file.write_bytes(prior)
    ide.rollback(batch["changes"])
    assert not file.exists() and ide.skill_path("Cursor-0").read_bytes() == b"original skill\r\n"
    assert (tmp_path / ".codex/config.toml").read_bytes() == b"# original\r\n"
    assert not any(ide.preview(k)["connected"] for k in picks)


def test_batch_reverts_partial_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dianjiang.hub import ide as module

    ide = setup_files(tmp_path)
    write = module.atomic_write

    def fail(p: Path, s: str) -> None:
        if p == ide.skill_path("Cursor-0"):
            raise OSError("模拟写入失败")
        write(p, s)

    monkeypatch.setattr(module, "atomic_write", fail)
    with pytest.raises(OSError):
        ide.install({k: ide.preview(k)["revision"] for k in ["Codex-0", "Cursor-0"]})
    assert not ide.preview("Codex-0")["connected"]
    assert not ide.skill_path("Codex-0").exists()
    assert (tmp_path / ".cursor/mcp.json").read_bytes() == b'{"keep":true}'


async def test_two_steps_sync_rollback(tmp_path: Path, repo: Path) -> None:
    path = tmp_path / "node.yaml"
    cli = FakeCLI()
    ide = setup_files(tmp_path / "home")
    app = create_app(path, cli=cli, ides=ide)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as c,
    ):
        assert (await c.post("/api/setup/board", json={"action": "create"})).json()[
            "verified"
        ] == 15
        choices = {
            r["id"]: r["revision"]
            for r in (await c.get("/api/setup")).json()["ides"]
            if r["recommended"]
        }
        result = await c.post("/api/setup/install", json={"selections": choices})
        assert not result.json()["warning"] and len(result.json()["names"]) == 3
        payload = {"projects": [{"path": str(repo)}]}
        col = next(f for f in cli.fields if f["name"] == "所属项目")
        col["options"] = [{"name": "old", "hue": "Gray"}]
        assert (await c.post("/api/setup/import", json=payload)).json()["added"] == 1
        assert (await c.post("/api/setup/import", json=payload)).json()["added"] == 0
        assert [o["name"] for o in col["options"]] == ["old", "本地-项目"]
        assert col["options"][0]["hue"] == "Gray"
        assert cli.actions.count("+field-update") == 2
        assert (await c.get("/api/status")).json()["initialized"]
        assert (await c.post("/api/setup/rollback", json={})).json()["restored"] == 7
        assert not (await c.get("/api/status")).json()["initialized"]
        assert not load_config(path).agents and len(load_config(path).projects) == 1


async def test_http_views() -> None:
    steps = []
    views: list[dict[str, Any]] = []

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "demo"})
        if req.method == "POST":
            views.append({**json.loads(req.content), "id": "vew" + str(len(views))})
        if req.method == "PUT":
            steps.append(json.loads(req.content)["visible_fields"])
        return httpx.Response(200, json={"code": 0, "data": {"views": views}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as c:
        cfg = compact()
        cfg.app_id = cfg.app_secret = "demo"
        board = FeishuBitable(cfg, c)
        board.entries = [
            {"field_name": n, "field_id": str(i)} for i, n in enumerate(CHINESE.values())
        ]
        assert await board.focus_views() == "vew0"
        assert await board.focus_views() == "vew0"
        assert len(views) == 2 and list(map(len, steps)) == [8, 15, 8, 15]


async def test_repair_views_after_interruption(tmp_path: Path) -> None:
    class RetryCLI(FakeCLI):
        fail = True

        async def run(self, *args: str, limit: float = 45) -> dict[str, Any]:
            if self.fail and args[1] == "+view-set-visible-fields":
                raise ValueError("模拟缺少视图写入权限")
            return await super().run(*args, limit=limit)

    cli = RetryCLI()
    path = tmp_path / "node.yaml"
    app = create_app(path, cli=cli, ides=IDEs(8765, tmp_path / "home"))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as c,
    ):
        r = (await c.post("/api/setup/board", json={"action": "create"})).json()
        assert r["verified"] == 15 and "视图" in r["warnings"][0]
        assert load_config(path).feishu.ready
        cli.fail = False
        r = (await c.post("/api/setup/board", json={"action": "repair"})).json()
        assert not r["warnings"] and len(cli.views) == 2
        assert cli.actions.count("+base-create") == 1 and len(cli.visible["vew0"]) == 8


async def test_replace_existing_table_and_keep_mapping(tmp_path: Path) -> None:
    cli = FakeCLI()
    path = tmp_path / "test.yaml"
    path.write_text(
        "node_id: test\nfeishu: {mode: lark_cli, app_token: old, table_id: tblOld}",
        encoding="utf-8",
    )
    app = create_app(path, cli=cli, ides=IDEs(8765, tmp_path / "home"))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as c,
    ):
        assert (await c.post("/api/setup/board", json={"action": "create"})).status_code == 400
        r = await c.post("/api/setup/board", json={"action": "create", "replace": True})
        assert r.status_code == 200, r.text
        assert r.json()["verified"] == 15
        assert load_config(path).feishu.field_mapping == CHINESE
        assert load_config(path).feishu.table_id == "tblX"
        assert not any("delete" in a for a in cli.actions)
