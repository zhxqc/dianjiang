import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Stub

from dianjiang.config import Config
from dianjiang.hub.web_api import create_app
from dianjiang.models import Task

URL = "http://127.0.0.1:8765"


async def rpc(c: httpx.AsyncClient, method: str, **params: object) -> dict[str, Any]:
    r = await c.post(
        "/mcp",
        headers={"Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


async def test_first_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("APP_ID", "APP_SECRET", "BITABLE_APP_TOKEN", "BITABLE_TABLE_ID"):
        monkeypatch.delenv("FEISHU_" + key, raising=False)
    p = tmp_path / "dianjiang.yaml"
    app = create_app(p)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL) as c,
    ):
        assert p.exists() and "点将台" in (await c.get("/")).text
        for asset in ("app.js", "style.css"):
            assert (await c.get("/static/" + asset)).status_code == 200
        status = (await c.get("/api/status")).json()
        assert not status["running"] and not status["connected"]
        assert (
            await c.get("/api/config", headers={"Origin": "https://example.com"})
        ).status_code == 403
        assert (await c.post("/api/sync", json={})).status_code == 400
        assert (await c.post("/api/scheduler", json={"enabled": True})).status_code == 400
        assert (await c.put("/api/config", json={"yaml_text": "bad"})).status_code == 400
        assert (await c.get("/api/config")).json()["yaml_text"] == p.read_text(encoding="utf-8")
        assert (await c.put("/api/config", json={"yaml_text": "node_id: local"})).status_code == 200
        assert (await c.get("/api/status")).json()["node_id"] == "local"
        assert not all(i["ok"] for i in (await c.post("/api/doctor", json={})).json())
        assert (
            await rpc(
                c,
                "initialize",
                protocolVersion="2025-06-18",
                capabilities={},
                clientInfo={"name": "test", "version": "1"},
            )
        )["serverInfo"]["name"] == "dianjiang"
        tools = (await rpc(c, "tools/list"))["tools"]
        assert {t["name"] for t in tools} == {
            "get_roster",
            "register_task",
            "list_tasks",
            "claim_task",
            "submit_result",
            "review_task",
        }
        r = await rpc(c, "tools/call", name="get_roster", arguments={})
        assert r["structuredContent"]["node_id"] == "local"
    assert not any(t.get_name() == "orchestrator" for t in asyncio.all_tasks())


async def test_routes_and_mcp_roundtrip(tmp_path: Path, cfg: Config, task: Task) -> None:
    p = tmp_path / "local.yaml"
    p.write_text(cfg.model_dump_json(), encoding="utf-8")
    app = create_app(p, board=Stub(task))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL) as c,
    ):

        async def call(name: str, **args: object) -> dict[str, Any]:
            result = await rpc(c, "tools/call", name=name, arguments=args)
            assert not result["isError"], result
            return result["structuredContent"]

        assert (await c.post("/api/sync", json={})).json() == {"count": 1}
        for enabled in (True, False):
            assert (await c.post("/api/scheduler", json={"enabled": enabled})).json()[
                "running"
            ] == enabled
        assert (await c.post("/api/agents/alpha/dry-run", json={"enabled": True})).json()["dry_run"]
        assert (await c.post("/api/agents/alpha/test", json={})).json()["result"] == "dry_run"
        assert len((await c.get("/api/tasks")).json()) == 1
        assert all(i["ok"] for i in (await c.post("/api/doctor", json={})).json())
        await call("claim_task", task_id="001", agent="alpha")
        assert len((await c.get("/api/worktrees")).json()["items"]) == 2
        await call("submit_result", task_id="001", agent="alpha", result_summary="ok")
        assert (await c.post("/api/review", json={"task_id": "001", "approved": True})).json()[
            "status"
        ] == "DONE"
        assert (
            await c.post("/api/worktrees/cleanup", json={"project": "web", "session_key": "s1"})
        ).json()["cleaned"]
        await call(
            "register_task",
            task_id="ai",
            title="验收",
            description="use data",
            assignee="gamma",
            reviewer="alpha",
            project="web",
        )
        assert len((await call("list_tasks"))["tasks"]) == 2
        await call("claim_task", task_id="ai", agent="gamma")
        await call("submit_result", task_id="ai", agent="gamma", result_summary="ok")
        await call("claim_task", task_id="ai", agent="alpha")
        assert (
            await call("review_task", task_id="ai", agent="alpha", approved=True, feedback="ok")
        )["status"] == "DONE"
