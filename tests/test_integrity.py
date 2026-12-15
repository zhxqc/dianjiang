"""Adversarial scenarios exercise the public hub boundary, not just its helpers."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import Stub

from dianjiang.config import Config
from dianjiang.hub.orchestrator import Orchestrator
from dianjiang.hub.service import Hub
from dianjiang.models import Task
from dianjiang.models import TaskStatus as S
from dianjiang.workspace.git_worktree import Worktrees, git


async def test_cannot_submit_without_local_claim(cfg: Config, task: Task, tmp_path: Path) -> None:
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    h.trees.ensure(task)
    await board.update(task, status=S.IN_PROGRESS, claimed_node="here")
    with pytest.raises(ValueError, match="认领"):
        await h.submit_result("001", "alpha", "未领先交")
    assert board.rows["001"].status == S.IN_PROGRESS


@pytest.mark.parametrize(
    "modify",
    [
        {"record_id": "copy"},
        {"session_key": "another"},
        {"reviewer": "gamma"},
        {"description": "替换要求"},
    ],
)
async def test_task_changes_invalidate_claim_before_push(
    cfg: Config, task: Task, tmp_path: Path, modify: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    task.record_id = "original"
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    await h.claim_task("001", "alpha")
    await board.update(board.rows["001"], **modify)
    restart = Hub(cfg, board, tmp_path)
    push = Mock(return_value=[])
    monkeypatch.setattr(restart.trees, "submit", push)
    with pytest.raises(ValueError, match="认领"):
        await restart.submit_result("001", "alpha", "旧结果")
    push.assert_not_called()
    assert board.rows["001"].status == S.IN_PROGRESS


async def test_review_receipt_requires_same_result_across_restart(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    task.status, task.reviewer, task.result_summary = S.IN_REVIEW, "beta", "原结果"
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    await h.claim_task("001", "beta")
    await board.update(task, result_summary="新结果")
    restart = Hub(cfg, board, tmp_path)
    with pytest.raises(ValueError, match="认领"):
        await restart.review_task("001", "beta", True, "批准旧结果")
    assert board.rows["001"].status == S.IN_REVIEW
    await restart.claim_task("001", "beta")
    after = Hub(cfg, board, tmp_path)
    assert (await after.review_task("001", "beta", True, "复核新结果")).status == S.DONE


async def test_restart_preserves_rejection_count_exactly_once(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    task.status, task.retry_count = S.IN_REVIEW, 1
    cfg.max_retries = 1
    board = Stub(task)
    await Hub(cfg, board, tmp_path).sync()
    await board.update(task, status=S.REJECTED)
    for _ in range(2):
        await Hub(cfg, board, tmp_path).sync()
    await Orchestrator(Hub(cfg, board, tmp_path)).scan()
    row = board.rows["001"]
    assert (row.status, row.retry_count) == (S.BLOCKED, 2)


async def test_recycling_id_resets_budget_and_board_change_revokes_review(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    task.record_id, task.status, task.retry_count = "old", S.REJECTED, 2
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    await Orchestrator(h).scan()
    cfg.max_retries = 1
    replacement = await board.update(task, record_id="new", status=S.READY, retry_count=0)
    await h.sync()
    assert h.reason(replacement) is None
    await board.update(replacement, status=S.IN_REVIEW, reviewer="beta")
    await h.claim_task("001", "beta")
    cfg.feishu.table_id = "tbl_other"
    restart = Hub(cfg, board, tmp_path)
    with pytest.raises(ValueError, match="认领"):
        await restart.review_task("001", "beta", True, "来自旧表")


async def test_pause_fences_scan_already_waiting_for_sync(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow() -> list[Task]:
        entered.set()
        await release.wait()
        return [task]

    board = Stub(task)
    monkeypatch.setattr(board, "list_tasks", slow)
    h = Hub(cfg, board, tmp_path)
    loop = Orchestrator(h)
    dispatch = AsyncMock()
    monkeypatch.setattr(h, "dispatch", dispatch)
    loop.toggle(True)
    job = asyncio.create_task(loop.scan())
    await asyncio.wait_for(entered.wait(), timeout=2)
    loop.toggle(False)
    loop.toggle(True)
    release.set()
    await job
    dispatch.assert_not_awaited()
    assert not h.cooldown


async def test_registration_cannot_complete_dependency_cycle(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    task.depends_on = ["two"]
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    with pytest.raises(ValueError, match="循环"):
        await h.register(task.model_copy(update={"task_id": "two", "depends_on": ["001"]}))
    assert set(board.rows) == {"001"}


def test_no_adoption_or_submission_of_unmanaged_checkout(
    cfg: Config, task: Task, tmp_path: Path, repo: Path
) -> None:
    w = Worktrees(cfg.projects, tmp_path)
    path = w.location("web", "s1")
    git(repo, "worktree", "add", "-b", "dj/s1", str(path), "main")
    for action in (w.submit, w.ensure):
        with pytest.raises(ValueError, match="托管|绑定"):
            action(task)
    assert not w.bindings and path.exists()


def test_hidden_untracked_files_still_count_as_dirty(
    cfg: Config, task: Task, tmp_path: Path, repo: Path
) -> None:
    git(repo, "config", "status.showUntrackedFiles", "no")
    w = Worktrees(cfg.projects, tmp_path)
    info = w.ensure(task)
    (info.path / "untracked").write_text("local", encoding="utf8")
    assert w.ensure(task).dirty
    with pytest.raises(ValueError, match="未提交"):
        w.cleanup("web", "s1")
    assert info.path.exists()


async def test_register_failure_invalidates_snapshot_before_retry(
    tmp_path: Path, task: Task, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = Stub()
    h = Hub(Config(node_id="here"), board, tmp_path)

    async def lost_reply(task: Task) -> Task:
        board.rows[task.task_id] = task
        raise TimeoutError

    monkeypatch.setattr(board, "create", lost_reply)
    with pytest.raises(TimeoutError):
        await h.register(task)
    assert not h.connected and h.plan(task).code == "offline"
    with pytest.raises(ValueError, match="重复"):
        await h.register(task)
    assert h.connected and len(h.tasks) == 1


async def test_failed_state_write_is_retried_even_when_board_has_not_changed(
    tmp_path: Path, task: Task, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = Stub(task)
    h = Hub(Config(node_id="here"), board, tmp_path)
    await h.sync()
    await board.update(task, status=S.IN_REVIEW)
    with monkeypatch.context() as patch:
        patch.setattr("dianjiang.hub.service.atomic_write", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError):
            await h.sync()
    assert not h.connected
    await h.sync()
    assert h.connected and "001" in Hub(h.cfg, board, tmp_path).ledger.observed
