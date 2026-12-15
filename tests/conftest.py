from pathlib import Path

import pytest

from dianjiang.config import Config
from dianjiang.models import AgentProfile, ProjectConfig, Task, TaskStatus
from dianjiang.workspace.git_worktree import git


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "本地 项目"
    path.mkdir()
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Tester")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "commit.gpgsign", "false")
    (path / "hello.txt").write_text("你好", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-m", "初始提交")
    return path


@pytest.fixture
def cfg(repo: Path, tmp_path: Path) -> Config:
    return Config(
        node_id="here",
        projects={"web": ProjectConfig(path=repo, worktree_root=tmp_path / "副本")},
        agents={k: AgentProfile() for k in ("alpha", "beta", "gamma")},
    )


@pytest.fixture
def task() -> Task:
    return Task(task_id="001", project="web", title="界面", assignee="alpha", session_key="s1")


class Stub:
    def __init__(self, *tasks: Task) -> None:
        self.rows = {t.task_id: t for t in tasks}

    async def list_tasks(self) -> list[Task]:
        return list(self.rows.values())

    async def create(self, task: Task) -> Task:
        self.rows[task.task_id] = task
        return task

    async def update(self, task: Task, **changes: object) -> Task:
        return await self.create(task.model_copy(update=changes))

    async def claim_task(self, task: Task, node_id: str) -> Task:
        assert self.rows[task.task_id].status == TaskStatus.READY
        return await self.update(task, status=TaskStatus.IN_PROGRESS, claimed_node=node_id)
