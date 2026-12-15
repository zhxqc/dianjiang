import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import Stub
from test_web_and_mcp import rpc

from dianjiang.config import Config
from dianjiang.hub.ide import IDEs
from dianjiang.hub.web_api import create_app
from dianjiang.models import Task


async def test_config_endpoint_requires_loopback_and_same_origin(tmp_path: Path) -> None:
    app = create_app(tmp_path / "node.yaml", board=Stub(), ides=IDEs(8765, tmp_path))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
    ) as client:
        for headers in (
            {"origin": "null"},
            {"host": "127.0.0.1.example.invalid"},
            {"host": "untrusted@localhost"},
            {"origin": "http://127.0.0.1:9876"},
            {"sec-fetch-site": "cross-site"},
            [("origin", "http://127.0.0.1:8765"), ("origin", "http://untrusted.invalid")],
        ):
            response = await client.get("/api/config", headers=headers)
            assert response.status_code == 403 and "yaml_text" not in response.text
        ok = await client.get("/api/status", headers={"origin": "http://127.0.0.1:8765"})
        assert ok.is_success
        assert ok.headers["cache-control"] == "no-store"
        assert ok.headers["referrer-policy"] == "no-referrer"
        assert ok.headers["x-content-type-options"] == "nosniff"
        assert (await client.post("/api/sync", content=b"{}")).status_code == 415
        failed = await client.put(
            "/api/config", json={"yaml_text": {"app_secret": "private_content"}}
        )
        assert failed.status_code == 422 and "private_content" not in failed.text

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("192.0.2.2", 8766)),
        base_url="http://localhost",
    ) as nonlocal_client:
        assert (await nonlocal_client.get("/api/config")).status_code == 403


async def test_pause_api_returns_before_slow_board_and_fences_inflight_effects(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "node.yaml"
    path.write_text(cfg.model_dump_json(), encoding="utf8")
    board = Stub(task)
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow() -> list[Task]:
        entered.set()
        await release.wait()
        return [task]

    monkeypatch.setattr(board, "list_tasks", slow)
    app = create_app(path, board=board, ides=IDEs(8765, tmp_path))
    wake = AsyncMock()
    monkeypatch.setattr(app.state.hub, "dispatch", wake)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client,
    ):
        await client.post("/api/scheduler", json={"enabled": True})
        await asyncio.wait_for(entered.wait(), timeout=3)
        try:
            result = await asyncio.wait_for(
                client.post("/api/scheduler", json={"enabled": False}), timeout=2
            )
            assert result.json() == {"running": False}
        finally:
            release.set()
        async with asyncio.timeout(3):
            async with app.state.hub.lock:
                pass
        wake.assert_not_awaited()


async def test_unsynced_cleanup_never_uses_stale_local_task_list(
    tmp_path: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "node.yaml"
    path.write_text(cfg.model_dump_json(), encoding="utf8")
    app = create_app(path, ides=IDEs(8765, tmp_path))
    cleanup = AsyncMock()
    monkeypatch.setattr(app.state.hub, "cleanup", cleanup)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        r = await client.post(
            "/api/worktrees/cleanup", json={"project": "web", "session_key": "s1"}
        )
        assert r.status_code == 400
        cleanup.assert_not_awaited()


async def test_transport_failures_never_expose_credentials_in_tools_warnings_or_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "node.yaml"
    cfg = Config(node_id="here")
    cfg.feishu.app_token = "fake-sensitive-base"
    cfg.feishu.table_id = "tblX"
    path.write_text(cfg.model_dump_json(), encoding="utf8")
    app = create_app(path, ides=IDEs(8765, tmp_path))
    hub = app.state.hub
    for name in ("sync_choices", "list_tasks"):
        monkeypatch.setattr(
            hub.board, name, AsyncMock(side_effect=httpx.ConnectError("fake-sensitive-base"))
        )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as client,
    ):
        result = await rpc(client, "tools/call", name="list_tasks", arguments={})
        assert result["isError"] and "fake-sensitive-base" not in str(result)
        r = await client.post("/api/setup/options", json={})
        assert r.json()["warning"] and "fake-sensitive-base" not in r.text
        assert "fake-sensitive-base" not in str(hub.logs)


async def test_doctor_never_reactivates_stale_data(tmp_path: Path, task: Task) -> None:
    board = Stub(task)
    app = create_app(tmp_path / "node.yaml", board=board, ides=IDEs(8765, tmp_path))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        assert (await client.post("/api/sync", json={})).is_success
        board.rows.clear()
        app.state.hub.connected = False
        assert (await client.post("/api/doctor", json={})).is_success
        snapshot = (await client.get("/api/tasks?explain=true")).json()
        assert not snapshot["tasks"] or snapshot["decisions"]["001"]["code"] == "offline"
