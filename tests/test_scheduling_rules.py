import asyncio
from itertools import product
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import Stub

from dianjiang.config import Config
from dianjiang.hub import service
from dianjiang.hub.orchestrator import Orchestrator
from dianjiang.hub.policy import check_transition, cyclic_dependencies
from dianjiang.hub.service import Hub
from dianjiang.models import Task, WakeConfig, WorktreeInfo
from dianjiang.models import TaskStatus as S


def test_full_transition_matrix() -> None:
    permitted = {
        (S.READY, S.IN_PROGRESS),
        (S.READY, S.BLOCKED),
        (S.IN_PROGRESS, S.IN_REVIEW),
        (S.IN_REVIEW, S.DONE),
        (S.IN_REVIEW, S.REJECTED),
        (S.IN_REVIEW, S.BLOCKED),
        (S.REJECTED, S.READY),
        (S.REJECTED, S.BLOCKED),
    }
    assert len(S) == 7
    for source, dest in product(S, repeat=2):
        if (source, dest) in permitted:
            check_transition(source, dest)
        else:
            with pytest.raises(ValueError, match="不允许"):
                check_transition(source, dest)


def test_cycle_index_deep_chain_and_completed_boundary(task: Task) -> None:
    tasks = {
        str(i): task.model_copy(update={"task_id": str(i), "depends_on": [str(i - 1)] if i else []})
        for i in range(3000)
    }
    assert not cyclic_dependencies(tasks)
    tasks["2"].depends_on = ["4"]
    assert cyclic_dependencies(tasks) == (tasks.keys() - {"0", "1"})
    tasks["3"].status = S.DONE
    assert not cyclic_dependencies(tasks)


async def test_remote_cycle_and_independent_task(cfg: Config, task: Task, tmp_path: Path) -> None:
    second = task.model_copy(update={"task_id": "B", "depends_on": ["001"]})
    first = task.model_copy(update={"depends_on": ["B"]})
    third = task.model_copy(update={"task_id": "C"})
    hub = Hub(cfg, Stub(first, second, third), tmp_path)
    await Orchestrator(hub).scan()
    decisions = hub.snapshot(list(hub.tasks.values()))["decisions"]
    assert {k: v["code"] for k, v in decisions.items()} == {
        "001": "cycle",
        "B": "cycle",
        "C": "cooldown",
    }
    assert [log.task_id for log in hub.logs if log.action == "wake"] == ["C"]
    with pytest.raises(ValueError, match="循环"):
        await hub.claim_task("001", "alpha")


async def test_revision_and_restart_preserve_identity_without_storing_task_text(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    task.description = "private-content-不可保存"
    cfg.feishu.app_token = "fake-sensitive-token"
    board = Stub(task)
    hub = Hub(cfg, board, tmp_path)
    await hub.sync()
    visible = hub.snapshot([task])["decisions"]["001"]
    await board.update(task, description="another-private-content")
    with pytest.raises(ValueError, match="变化"):
        await hub.claim_task("001", "alpha", visible["revision"])
    assert not hub.trees.bindings
    fresh = hub.snapshot([hub.get("001")])["decisions"]["001"]
    claim = await hub.claim_task("001", "alpha", fresh["revision"])
    data = hub.file.read_text(encoding="utf8")
    assert "private-content" not in data and cfg.feishu.app_token not in data
    restart = Hub(cfg, board, tmp_path)
    with pytest.raises(ValueError, match="变化"):
        await restart.submit_result("001", "alpha", "过期", fresh["revision"])
    assert board.rows["001"].status == S.IN_PROGRESS
    result = await restart.submit_result("001", "alpha", "实测", claim["revision"])
    assert result["task"]["status"] == S.IN_REVIEW
    with pytest.raises(ValueError, match="打回"):
        await restart.review_task("001", "", False, "  ", human=True)


async def test_wake_visible_before_return_and_released_on_error(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg.wake_cooldown_seconds = 0
    profile = cfg.agents["alpha"]
    profile.open_worktree_on_wake = False
    profile.wake = WakeConfig(kind="win_uia", dry_run=False, window="Fake", auto_submit=True)
    board = Stub(task)
    hub = Hub(cfg, board, tmp_path)
    loop = Orchestrator(hub)
    notifications = []

    async def wake(cfg: WakeConfig, mode: str, session: str) -> str:
        notifications.append(hub.roster()["agents"]["alpha"]["pending"])
        if len(notifications) == 1:
            raise ValueError("模拟焦点丢失")
        return "new"

    monkeypatch.setattr(service, "wake", wake)
    await loop.scan()
    assert notifications == ["001"] and not hub.pending
    await loop.scan()
    await loop.scan()
    assert notifications == ["001", "001"]
    assert hub.plan(task).code == "pending"
    await board.update(task, record_id="replacement")
    await hub.sync()
    assert not hub.pending and hub.plan(hub.get("001")).code == "dispatch"


async def test_pause_during_worktree_preparation_cancels_open_and_signal(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg.agents["alpha"].launch_command = "simulation.exe"
    cfg.agents["alpha"].wake = WakeConfig(kind="win_uia", dry_run=False, window="Fake", delay=0)
    hub = Hub(cfg, Stub(task), tmp_path)
    loop = Orchestrator(hub)
    loop.toggle(True)
    opened, send = Mock(), AsyncMock()
    monkeypatch.setattr(service, "launch", opened)
    monkeypatch.setattr(service, "wake", send)
    event_loop = asyncio.get_running_loop()

    def prepare(*args: object) -> Mock:
        event_loop.call_soon_threadsafe(loop.toggle, False)
        return Mock(path=tmp_path)

    monkeypatch.setattr(hub.trees, "ensure", prepare)
    await loop.scan()
    assert not loop.enabled and not hub.pending
    opened.assert_not_called()
    send.assert_not_awaited()


async def test_reassignment_while_opening_ide_cancels_signal(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg.agents["alpha"].launch_command = "simulation.exe"
    cfg.agents["alpha"].wake = WakeConfig(kind="win_uia", dry_run=False, window="Fake", delay=0)
    board = Stub(task)
    hub = Hub(cfg, board, tmp_path)
    send = AsyncMock()

    def launch(*args: object) -> None:
        board.rows["001"] = task.model_copy(update={"assignee": "beta"})

    monkeypatch.setattr(service, "launch", launch)
    monkeypatch.setattr(service, "wake", send)
    await Orchestrator(hub).scan()
    assert hub.get("001").assignee == "beta" and not hub.pending
    send.assert_not_awaited()


async def test_switching_board_cannot_adopt_or_clean_previous_session(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    cfg.feishu.table_id = "tbl_original"
    h = Hub(cfg, Stub(task), tmp_path)
    path = Path((await h.claim_task("001", "alpha"))["worktree"]["path"])
    cfg.feishu.table_id = "tbl_other"
    other = Hub(cfg, Stub(task.model_copy(update={"status": S.DONE})), tmp_path)
    await other.sync()
    assert not any(row.managed for row in other.trees.list("web"))
    with pytest.raises(ValueError, match="托管"):
        other.trees.ensure(task)
    with pytest.raises(ValueError, match="托管"):
        await other.cleanup("web", "s1")
    assert await asyncio.to_thread(path.is_dir)


async def test_reopened_dependency_during_git_prepare_prevents_claim(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prerequisite = task.model_copy(update={"task_id": "A", "status": S.DONE})
    task.depends_on = ["A"]
    board = Stub(prerequisite, task)
    hub = Hub(cfg, board, tmp_path)
    history = hub.trees.history

    def reopen(info: WorktreeInfo) -> dict[str, list[str]]:
        board.rows["A"] = prerequisite.model_copy(update={"status": S.READY})
        return history(info)

    monkeypatch.setattr(hub.trees, "history", reopen)
    with pytest.raises(ValueError, match="变化"):
        await hub.claim_task("001", "alpha")
    assert board.rows["001"].status == S.READY
    assert not hub.usage() and not hub.ledger.claims


@pytest.mark.parametrize("reviewer", ["", "beta"])
async def test_unclaimed_review_holds_its_workspace_but_no_agent_or_desktop(
    cfg: Config, task: Task, tmp_path: Path, reviewer: str
) -> None:
    task.reviewer = reviewer
    task.exclusive = True
    next_task = task.model_copy(update={"task_id": "B", "assignee": "gamma"})
    independent = task.model_copy(update={"task_id": "C", "session_key": "s2"})
    board = Stub(task, next_task, independent)
    hub = Hub(cfg, board, tmp_path)
    await hub.claim_task("001", "alpha")
    await hub.submit_result("001", "alpha", "交付验收")
    for snapshot in (hub, Hub(cfg, board, tmp_path)):
        if not snapshot.tasks:
            await snapshot.sync()
        assert snapshot.plan(next_task).code == "session"
        assert snapshot.plan(independent).code == "dispatch"
        assert snapshot.plan(snapshot.get("001")).code == ("dispatch" if reviewer else "manual")
    if reviewer:
        await hub.claim_task("001", reviewer)
    await hub.review_task("001", reviewer, True, "通过", human=not reviewer)
    assert hub.plan(next_task).code == "dispatch"


async def test_automatic_cleanup_rechecks_for_new_work_in_the_same_session(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg.projects["web"].after_done = "cleanup_worktree"
    task.status = S.DONE
    board = Stub(task)
    hub = Hub(cfg, board, tmp_path)
    await hub.sync()
    hub.trees.bindings["web/s1"] = {}
    remove = Mock()
    monkeypatch.setattr(hub.trees, "cleanup", remove)
    await board.create(task.model_copy(update={"task_id": "B", "status": S.READY}))
    await hub.maybe_cleanup(task)
    remove.assert_not_called()
    assert hub.logs[0].action == "keep"
