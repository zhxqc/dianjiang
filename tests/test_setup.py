import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from dianjiang.boards import lark_cli
from dianjiang.boards.feishu_bitable import FeishuBitable
from dianjiang.boards.lark_cli import SCOPES, LarkBoard, LarkCLI
from dianjiang.boards.schema import LEGACY, field
from dianjiang.config import FeishuConfig, load_config
from dianjiang.hub.ide import IDEs
from dianjiang.hub.web_api import create_app
from dianjiang.models import Task, TaskStatus


class FakeCLI(LarkCLI):
    def __init__(self) -> None:
        super().__init__("fake-cli")
        self.views: list[dict[str, Any]] = []
        self.visible: dict[str, list[str]] = {}
        self.actions: list[str] = []
        self.fields: list[dict[str, Any]] = []
        self.row: dict[str, Any] = {}
        self.conflict = False
        self.fail_on = ""

    async def inspect(self) -> dict[str, Any]:
        return {"verified": True, "missing": {op: [] for op in SCOPES}}

    async def run(self, *args: str, limit: float = 45) -> dict[str, Any]:
        assert args[0] == "base" and args[-4:] == ("--as", "user", "--format", "json")
        action = args[1]
        self.actions.append(action)

        def arg(k: str) -> str:
            return args[args.index(k) + 1]

        data: dict[str, Any] = {}
        if action == "+base-create":
            self.fields = json.loads(arg("--fields"))
            data = {
                "base": {"base_token": "appX", "url": "https://tenant.feishu.cn/base/appX"},
                "table": {"id": "tblX"},
            }
        elif action == "+url-resolve":
            data = {"base_token": "appX", "table_id": "tblX", "block_type": "table"}
        else:
            assert arg("--base-token") == "appX" and arg("--table-id") == "tblX"
            if action == "+view-list":
                data = {"views": self.views}
            elif action == "+view-create":
                self.views.append({**json.loads(arg("--json")), "id": f"vew{len(self.views)}"})
                data = {"views": self.views[-1:]}
            elif action == "+view-set-visible-fields":
                self.visible[arg("--view-id")] = json.loads(arg("--json"))["visible_fields"]
            elif action == "+field-update":
                assert "--yes" in args
                row = next(f for f in self.fields if f["name"] == arg("--field-id"))
                row.update(json.loads(arg("--json")))
            elif action == "+field-list":
                data = {"fields": self.fields, "total": len(self.fields)}
            elif action == "+field-create":
                column = json.loads(arg("--json"))
                if column["name"] == self.fail_on:
                    raise ValueError("模拟中断")
                self.fields.append(column)
            elif action == "+record-upsert":
                if self.row:
                    assert arg("--record-id") == "rec1"
                self.row.update(json.loads(arg("--json")))
                if self.conflict:
                    self.row["claimed_node"] = "away"
                data = {"record": {"record_id": "rec1"}}
            elif action in ("+record-list", "+record-get"):
                if action == "+record-get":
                    assert arg("--record-id") == "rec1"
                data = {
                    "fields": list(self.row),
                    "data": [list(self.row.values())] if self.row else [],
                    "record_id_list": ["rec1"] if self.row else [],
                }
            else:
                raise AssertionError(args)
        return {"ok": True, "identity": "user", "data": data}


async def test_cli_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    def mock(program: str, args: list[str], limit: float) -> str:
        if args == ["--version"]:
            return "lark-cli version 1.0.82"
        assert args == ["auth", "status", "--json", "--verify"]
        return json.dumps(
            {
                "identity": "user",
                "verified": True,
                "identities": {
                    "user": {
                        "available": True,
                        "status": "needs_refresh",
                        "scope": "base:field:read base:record:create base:record:update base:record:read",
                    }
                },
            }
        )

    monkeypatch.setattr(lark_cli, "invoke", mock)
    result = await LarkCLI("fake").inspect()
    assert result["verified"] and not result["missing"]["daily"]
    assert result["commands"]["repair"] == 'lark-cli auth login --scope "base:field:create"'
    assert "base:table:delete" not in result["commands"]["bind"]


def test_cli_error_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    def failed(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert not kwargs.get("shell") and kwargs["encoding"] == "utf-8"
        return subprocess.CompletedProcess(
            args,
            1,
            "",
            json.dumps(
                {
                    "ok": False,
                    "error": {"message": "private", "missing_scopes": ["base:record:read"]},
                }
            ),
        )

    monkeypatch.setattr(subprocess, "run", failed)
    with pytest.raises(ValueError, match="base:record:read") as exc:
        lark_cli.invoke("fake", ["base", "+record-list"])
    assert "private" not in str(exc.value)


async def test_cli_create_claim_and_conflict(task: Task) -> None:
    cli = FakeCLI()
    cfg = FeishuConfig(app_token="appX", table_id="tblX")
    cli.fields = [field(cfg, k, cli=True) for k in LEGACY]
    async with httpx.AsyncClient() as client:
        b = LarkBoard(cfg, client, cli)
        t = await b.create(task)
        assert t.record_id == "rec1" and (await b.list_tasks()) == [t]
        result = await b.claim_task(t, "here")
        assert result.claimed_node == "here" and result.status == TaskStatus.IN_PROGRESS
        await b.update(result, status=TaskStatus.READY, claimed_node="")
        cli.conflict = True
        with pytest.raises(ValueError, match="冲突"):
            await b.claim_task(t, "here")


async def test_wizard_e2e(tmp_path: Path, repo: Path) -> None:
    cli = FakeCLI()
    path = tmp_path / "node.yaml"
    path.write_text(
        'node_id: test\n# 不能覆盖注释\nfeishu:\n  app_secret: "${SECRET_TEST}"\n', encoding="utf-8"
    )
    ides = IDEs(9901, tmp_path / "home")
    app = create_app(path, port=9901, cli=cli, ides=ides)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:9901"
        ) as c,
    ):
        assert not (await c.get("/api/setup")).json()["bound"]
        result = await c.post("/api/setup/board", json={"action": "create"})
        assert result.json()["verified"] == 15
        assert len(cli.fields) == 15 and cli.fields[0]["name"] == "任务标题"
        names = {f["name"]: f for f in cli.fields}
        assert names["状态"]["default_value"] == ["待开始"] and len(names["状态"]["options"]) == 7
        assert names["独占桌面"]["type"] == "checkbox" and names["重试次数"]["type"] == "number"
        assert (
            load_config(path).feishu.board_url
            == "https://tenant.feishu.cn/base/appX?table=tblX&view=vew0"
        )
        assert [v["name"] for v in cli.views] == ["日常任务（精简）", "全部字段（运维）"]
        assert cli.visible == {"vew0": list(names)[:8], "vew1": list(names)}
        assert (await c.post("/api/setup/board", json={"action": "create"})).status_code == 400
        assert cli.actions.count("+base-create") == 1
        project = (await c.post("/api/setup/project", json={"path": str(repo)})).json()["name"]
        assert names["所属项目"]["options"] == [{"name": project}]
        preview = (await c.get("/api/setup/ides/Cursor-0/preview")).json()
        apply = await c.post(
            "/api/setup/ides/Cursor-0/apply", json={"revision": preview["revision"]}
        )
        assert apply.json()["connected"] and not apply.json()["backup"]
        before = list(cli.actions)
        trial = await c.post("/api/setup/try", json={"project": project, "ide": "Cursor-0"})
        report = trial.json()
        assert report["ok"] and len(report["steps"]) == 5, report
        assert cli.actions[len(before) :] == ["+field-list", "+record-list"]
        assert (await c.get("/api/status")).json()["initialized"]
        assert not app.state.hub.usage()
        content = path.read_text(encoding="utf-8")
        assert "# 不能覆盖注释" in content and "${SECRET_TEST}" in content
        assert all(
            report["id"] in event.why for event in app.state.hub.logs if event.action == "trial"
        )
        second = await c.post("/api/setup/try", json={"project": "absent", "ide": "Cursor-0"})
        assert not second.json()["ok"] and second.json()["id"] != report["id"]


async def test_bind_resume_and_idempotence(tmp_path: Path) -> None:
    cli = FakeCLI()
    path = tmp_path / "config.yaml"
    path.write_text("node_id: local", encoding="utf-8")
    app = create_app(path, cli=cli, ides=IDEs(8765, tmp_path))
    cli.fields = [{"name": "title", "type": "text"}, {"name": "myColumn", "type": "text"}]
    cli.fail_on = "assignee"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as c,
    ):
        r = await c.post(
            "/api/setup/board",
            json={"action": "bind", "url": "https://x.feishu.cn/base/appX?table=tblX"},
        )
        assert r.status_code == 400 and load_config(path).feishu.table_id == "tblX"
        cli.fail_on = ""
        assert (await c.post("/api/setup/board", json={"action": "repair"})).status_code == 200
        assert len({f["name"] for f in cli.fields}) == len(cli.fields) == 19
        assert (await c.post("/api/setup/board", json={"action": "repair"})).json()["added"] == []
        cli.fields[0]["type"] = "formula"
        assert (await c.post("/api/setup/board", json={"action": "repair"})).status_code == 400
        cli.fields[0]["type"] = "text"
        next(f for f in cli.fields if f["name"] == "status")["options"] = []
        conflict = await c.post("/api/setup/board", json={"action": "repair"})
        assert conflict.status_code == 400 and "缺少状态选项" in conflict.json()["detail"]
        assert "+field-update" not in cli.actions


async def test_http_create_and_repair() -> None:
    cfg = FeishuConfig(
        mode="app_credentials", app_id="id", app_secret="secret", fields={"project": "项目"}
    )
    columns = []

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "token"})
        assert req.headers["Authorization"] == "Bearer token"
        data = {}
        if path.endswith("/apps"):
            data = {"app": {"app_token": "appX", "url": "https://x.feishu.cn/base/appX"}}
        elif path.endswith("/tables"):
            columns.extend(json.loads(req.content)["table"]["fields"])
            data = {"table_id": "tblX"}
        elif req.method == "POST":
            columns.append(json.loads(req.content))
        else:
            data = {"items": columns}
        return httpx.Response(200, json={"code": 0, "data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        token, tid, _ = await FeishuBitable(cfg, c).create_board()
        assert (token, tid) == ("appX", "tblX")
        assert (
            len(columns) == 18 and {f["field_name"]: f["type"] for f in columns}["exclusive"] == 7
        )
        cfg.app_token, cfg.table_id = token, tid
        columns.remove(next(x for x in columns if x["field_name"] == "项目"))
        board = FeishuBitable(cfg, c)
        assert await board.repair() == ["项目"]
        assert await board.repair() == []


@pytest.mark.parametrize("identity", ["bot", "none"])
async def test_login_needs_user_and_scoped_command(
    identity: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def simulate(program: str, args: list[str], limit: float) -> str:
        if args == ["--version"]:
            return "lark-cli version 1.0.82"
        if args[1] == "status":
            return json.dumps(
                {
                    "identity": identity,
                    "verified": True,
                    "identities": {"user": {"scope": list(SCOPES["create"])}},
                }
            )
        assert args == ["auth", "login", "--scope", " ".join(SCOPES["bind"]), "--no-wait", "--json"]
        return json.dumps(
            {"device_code": "private", "verification_url": "https://accounts.feishu.cn/authorize"}
        )

    monkeypatch.setattr(lark_cli, "invoke", simulate)
    cli = LarkCLI("fake")
    info = await cli.inspect()
    assert not info["verified"] and info["missing"]["bind"] == list(SCOPES["bind"])
    assert "base:table:delete" not in info["commands"]["bind"]
    assert await cli.begin_login("bind") == "https://accounts.feishu.cn/authorize"
    assert "private" not in str(await cli.inspect())


async def test_app_binding_reloads_env_and_preserves_placeholders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in [
        "FEISHU_APP_ID",
        "FEISHU_APP_SECRET",
        "FEISHU_BITABLE_TABLE_ID",
        "FEISHU_BITABLE_APP_TOKEN",
    ]:
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "dianjiang.yaml"
    app = create_app(path, cli=FakeCLI(), ides=IDEs(8765, tmp_path / "home"))
    cfg = load_config(path)
    assert cfg.feishu.mode == "lark_cli" and not cfg.projects and not cfg.agents
    columns = [field(cfg.feishu, k, cli=False) for k in LEGACY if k != "retry_count"]

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("internal"):
            assert json.loads(req.content) == {"app_id": "app-id", "app_secret": "private-test"}
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "demo"})
        assert req.url.path.endswith("/apps/appX/tables/tblX/fields")
        if req.method == "POST":
            columns.append(json.loads(req.content))
        return httpx.Response(200, json={"code": 0, "data": {"items": columns}})

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as board_http,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as c,
    ):
        app.state.setup.client = board_http
        assert not (await c.get("/api/setup")).json()["credentials"]
        (tmp_path / ".env").write_text(
            "FEISHU_APP_ID=app-id\nFEISHU_APP_SECRET=private-test", encoding="utf-8"
        )
        assert (await c.get("/api/setup")).json()["credentials"]
        payload = {
            "action": "bind",
            "mode": "app_credentials",
            "url": "https://tenant.feishu.cn/base/appX?table=tblX",
        }
        result = await c.post("/api/setup/board", json=payload)
        assert result.json()["added"] == ["retry_count"]
        assert len(columns) == 18 and columns[-1]["type"] == 2
        saved = load_config(path)
        assert saved.feishu.mode == "app_credentials" and saved.feishu.ready
        raw = path.read_text(encoding="utf-8")
        assert "private-test" not in raw and "${FEISHU_APP_SECRET}" in raw
        assert (await c.post("/api/setup/board", json=payload)).json()["added"] == []


def test_legacy_credentials(tmp_path: Path) -> None:
    p = tmp_path / "config.yaml"
    p.write_text(
        "node_id: old\nfeishu: {app_id: a, app_secret: b, app_token: c, table_id: tblX}",
        encoding="utf-8",
    )
    cfg = load_config(p)
    assert cfg.feishu.mode == "app_credentials" and cfg.feishu.ready
