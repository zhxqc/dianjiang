import socket
from pathlib import Path

import pytest

from dianjiang.config import Config
from dianjiang.models import Task
from dianjiang.workspace.git_worktree import Worktrees, git


def test_reuse_parallel_and_cleanup(cfg: Config, task: Task, tmp_path: Path) -> None:
    w = Worktrees(cfg.projects, tmp_path)
    a = w.ensure(task)
    b = w.ensure(task.model_copy(update={"session_key": "other"}))
    assert a.path != b.path and a.dev_port != b.dev_port
    assert a == Worktrees(cfg.projects, tmp_path).ensure(
        task.model_copy(update={"task_id": "2", "session_mode": "continue"})
    )
    assert len(w.list("web")) == 3
    assert w.history(a)["git_log"][0].endswith("初始提交")
    f = a.path / "新文件"
    f.write_text("new", encoding="utf-8")
    assert w.ensure(task).dirty and w.submit(task)
    cfg.projects["web"].require_clean_commit = True
    with pytest.raises(ValueError, match="提交"):
        w.submit(task)
    with pytest.raises(ValueError, match="未提交"):
        w.cleanup("web", "s1")
    f.unlink()
    w.cleanup("web", "s1")
    assert not a.path.exists() and b.path.exists()
    assert w.ensure(task).branch == a.branch
    with pytest.raises(ValueError):
        w.cleanup("web", "../bad")


def test_port_exhaustion(cfg: Config, task: Task, tmp_path: Path) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        cfg.projects["web"].port_pool = (port, port)
        with pytest.raises(ValueError, match="端口"):
            Worktrees(cfg.projects, tmp_path).ensure(task)


def test_push_fetch(cfg: Config, task: Task, tmp_path: Path, repo: Path) -> None:
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "origin", "main")
    cfg.projects["web"].auto_push_on_submit = True
    w = Worktrees(cfg.projects, tmp_path / "a")
    a = w.ensure(task)
    (a.path / "new.txt").write_text("交付", encoding="utf-8")
    git(a.path, "add", ".")
    git(a.path, "commit", "-m", "交付")
    assert w.history(a)["changed_files"] == ["new.txt"]
    w.submit(task)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-b", "main", str(remote), str(clone))
    cfg.projects["web"].path = clone
    cfg.projects["web"].worktree_root = tmp_path / "review"
    cfg.projects["web"].auto_fetch_on_review = True
    b = Worktrees(cfg.projects, tmp_path / "b").ensure(task, review=True)
    assert (b.path / "new.txt").read_text(encoding="utf-8") == "交付"
