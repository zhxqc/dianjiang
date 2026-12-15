from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import Stub

from dianjiang.config import Config
from dianjiang.hub.ide import IDEs
from dianjiang.hub.lease import writer_lease
from dianjiang.hub.web_api import create_app
from dianjiang.models import Task
from dianjiang.models import TaskStatus as S


def test_single_writer_and_recovery(tmp_path: Path) -> None:
    with writer_lease(tmp_path):
        with pytest.raises(RuntimeError, match="占用"):
            with writer_lease(tmp_path):
                pytest.fail("duplicate writer")
        with writer_lease(tmp_path / "other"):
            pass
    with writer_lease(tmp_path):
        pass


@pytest.mark.parametrize("key", ["Codex-0", "Cursor-0", "deepseek_harness-1"])
def test_changed_skill_aborts_entire_batch_before_mcp_write(tmp_path: Path, key: str) -> None:
    ides = IDEs(8765, tmp_path)
    selected = {k: ides.preview(k)["revision"] for k in ("Antigravity-0", key)}
    skill = ides.skill_paths(key)[-1]
    skill.parent.mkdir(parents=True)
    skill.write_bytes(b"user edits after scan")
    with pytest.raises(ValueError, match="变化"):
        ides.install(selected)
    assert skill.read_bytes() == b"user edits after scan"
    assert not any(Path(ides.preview(k)["path"]).exists() for k in selected)
    assert not list(tmp_path.rglob("*.bak"))


async def test_advanced_config_rejects_stale_editor_without_remote_side_effects(
    tmp_path: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "node.yaml"
    path.write_text(cfg.model_dump_json(), encoding="utf8")
    app = create_app(path, board=Stub(), ides=IDEs(8765, tmp_path))
    sync = AsyncMock(return_value="")
    monkeypatch.setattr(app.state.setup, "sync_options", sync)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as c:
        data = (await c.get("/api/config")).json()
        first = await c.put("/api/config", json={**data, "yaml_text": "node_id: first"})
        assert first.is_success and first.json()["revision"] != data["revision"]
        stale = await c.put("/api/config", json={**data, "yaml_text": "node_id: stale"})
        assert stale.status_code == 400 and "变化" in stale.json()["detail"]
        assert path.read_text(encoding="utf8") == "node_id: first"
        assert (await c.get("/api/status")).json()["node_id"] == "first"
        sync.assert_not_awaited()


async def test_review_requires_same_rendered_snapshot(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    task.status, task.result_summary = S.IN_REVIEW, "old"
    path = tmp_path / "node.yaml"
    path.write_text(cfg.model_dump_json(), encoding="utf8")
    board = Stub(task)
    app = create_app(path, board=board, ides=IDEs(8765, tmp_path))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as c:
        await c.post("/api/sync", json={})
        visible = (await c.get("/api/tasks?explain=true")).json()
        dec = visible["decisions"]["001"]
        assert dec["code"] == "manual" and dec["why"]
        await board.update(task, result_summary="new")
        await c.post("/api/sync", json={})
        body = {"task_id": "001", "approved": True, "revision": dec["revision"]}
        response = await c.post("/api/review", json=body)
        assert response.status_code == 400 and "变化" in response.json()["detail"]
        assert board.rows["001"].status == S.IN_REVIEW
        fresh = (await c.get("/api/tasks?explain=true")).json()
        body["revision"] = fresh["decisions"]["001"]["revision"]
        assert (await c.post("/api/review", json=body)).json()["status"] == "DONE"
