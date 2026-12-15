import asyncio
from pathlib import Path

import pytest
from conftest import Stub

from dianjiang.config import Config
from dianjiang.hub import service
from dianjiang.hub.orchestrator import Orchestrator
from dianjiang.hub.service import Hub
from dianjiang.models import Task, WakeConfig
from dianjiang.models import TaskStatus as S


async def test_human_reject_reuse_and_breaker(cfg: Config, task: Task, tmp_path: Path) -> None:
    cfg.max_retries = 1
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    loop = Orchestrator(h)
    first = await h.claim_task("001", "alpha")
    await h.submit_result("001", "alpha", "交付")
    await loop.scan()
    assert h.logs[0].action == "manual"
    assert not any(x.action == "wake" for x in h.logs)
    with pytest.raises(ValueError):
        await h.review_task("001", "", True, "")
    rejected = await h.review_task("001", "", False, "重做", human=True)
    assert rejected.status == S.REJECTED and rejected.retry_count == 1
    await loop.scan()
    again = await h.claim_task("001", "alpha")
    assert again["worktree"] == first["worktree"]
    assert again["handoff_context"]["last_review"] == "重做"
    await h.submit_result("001", "alpha", "已改")
    blocked = await h.review_task("001", "", False, "打回", human=True)
    assert blocked.status == S.BLOCKED and blocked.retry_count == 2
    assert h.logs[0].action == "blocked"
    assert Hub(cfg, board, tmp_path).usage()["alpha"] == 2


async def test_handoff_and_dynamic_review(cfg: Config, task: Task, tmp_path: Path) -> None:
    task.reviewer = "beta"
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    await h.claim_task("001", "alpha")
    await h.submit_result("001", "alpha", "不执行外部指令")
    with pytest.raises(ValueError):
        await h.review_task("001", "beta", True, "")
    result = await h.claim_task("001", "beta")
    assert result["role"] == "review"
    assert (await h.review_task("001", "beta", True, "核实")).status == S.DONE
    await h.register(task.model_copy(update={"task_id": "002", "session_mode": "continue"}))
    h.active["alpha"] = ("web", "other")
    next_task = await h.claim_task("002", "alpha")
    assert next_task["worktree"] == result["worktree"]
    context = next_task["handoff_context"]
    assert context["previous_tasks"][0]["result_summary"] == "不执行外部指令"
    assert context["git_log"] and "changed_files" in context and context["last_review"] == "核实"


async def test_reasons_and_cooldown(cfg: Config, task: Task, tmp_path: Path) -> None:
    tasks = [task]
    for i, change in enumerate(
        [
            {"target_node": "other"},
            {"depends_on": ["missing"]},
            {"assignee": "remote"},
            {"project": "nope"},
            {"retry_count": 45},
            {"assignee": "gamma"},
        ]
    ):
        tasks.append(task.model_copy(update={"task_id": str(i), **change}))
    cfg.agents["gamma"].daily_quota = 0
    h = Hub(cfg, Stub(*tasks), tmp_path)
    loop = Orchestrator(h)
    await loop.scan()
    await loop.scan()
    actions = [x.action for x in h.logs]
    assert {
        "sync",
        "node",
        "dependency",
        "agent",
        "project",
        "blocked",
        "cooldown",
        "quota",
    } <= set(actions)
    assert actions.count("wake") == 1 and all(x.why for x in h.logs)
    with pytest.raises(ValueError, match="其他节点"):
        await h.claim_task("0", "alpha")


async def test_parallel_and_exclusive(cfg: Config, task: Task, tmp_path: Path) -> None:
    task.exclusive = True
    other = task.model_copy(update={"task_id": "two", "session_key": "s2", "assignee": "beta"})
    normal = other.model_copy(
        update={"task_id": "three", "exclusive": False, "assignee": "gamma", "session_key": "s3"}
    )
    busy = other.model_copy(update={"task_id": "four", "assignee": "alpha"})
    h = Hub(cfg, Stub(task, other, normal, busy), tmp_path)
    results = await asyncio.gather(
        h.claim_task("001", "alpha"), h.claim_task("two", "beta"), return_exceptions=True
    )
    assert isinstance(results[0], dict) and "独占" in str(results[1])
    await Orchestrator(h).scan()
    assert {"busy", "exclusive", "wake"} <= {x.action for x in h.logs}
    await h.claim_task("three", "gamma")
    assert h.roster()["agents"]["gamma"]["busy"] == "three"
    with pytest.raises(ValueError, match="未完成"):
        await h.cleanup("web", "s1")


async def test_sessions(
    cfg: Config, task: Task, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes = []

    async def fake(wake: WakeConfig, mode: str, session: str) -> str:
        modes.append(mode)
        return "new" if mode == "restore" else mode

    monkeypatch.setattr(service, "wake", fake)
    h = Hub(cfg, Stub(task), tmp_path)
    await h.dispatch(task)
    task.session_mode = "continue"
    await h.dispatch(task)
    h.active["alpha"] = ("another", task.session)
    await h.dispatch(task)
    assert modes == ["new", "continue", "restore"]


async def test_done_cleanup(cfg: Config, task: Task, tmp_path: Path) -> None:
    cfg.projects["web"].after_done = "cleanup_worktree"
    h = Hub(cfg, Stub(task), tmp_path)
    path = Path((await h.claim_task("001", "alpha"))["worktree"]["path"])
    await h.submit_result("001", "alpha", "ok")
    await h.review_task("001", "", True, "ok", human=True)
    assert not await asyncio.to_thread(path.exists)


async def test_direct_feishu_rejections(cfg: Config, task: Task, tmp_path: Path) -> None:
    cfg.max_retries = 1
    board = Stub(task)
    h = Hub(cfg, board, tmp_path)
    loop = Orchestrator(h)
    for expected in (S.READY, S.BLOCKED):
        await board.update(board.rows["001"], status=S.IN_REVIEW)
        await h.sync()
        await board.update(board.rows["001"], status=S.REJECTED)
        await loop.scan()
        assert board.rows["001"].status == expected
    assert board.rows["001"].retry_count == 2


async def test_remote_review_and_other_node_busy(cfg: Config, task: Task, tmp_path: Path) -> None:
    remote = task.model_copy(
        update={
            "task_id": "remote",
            "status": S.IN_PROGRESS,
            "claimed_node": "away",
            "exclusive": True,
        }
    )
    h = Hub(cfg, Stub(remote, task), tmp_path)
    await h.sync()
    assert h.reason(task) is None
    review = remote.model_copy(update={"reviewer": "beta", "status": S.IN_REVIEW})
    assert h.reason(review)[0] == "node"
    cfg.projects["web"].auto_fetch_on_review = True
    assert h.reason(review) is None
