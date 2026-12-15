from pathlib import Path

import pytest

from dianjiang.config import Config
from dianjiang.models import Task
from dianjiang.workspace.git_worktree import Worktrees, git


@pytest.mark.parametrize("option", ["--assume-unchanged", "--skip-worktree"])
def test_index_flags_preserve_hidden_work(
    cfg: Config, repo: Path, task: Task, tmp_path: Path, option: str
) -> None:
    w = Worktrees(cfg.projects, tmp_path)
    info = w.ensure(task)
    git(info.path, "update-index", option, "hello.txt")
    (info.path / "hello.txt").write_text("只在副本中的改动", encoding="utf8")
    assert not git(info.path, "status", "--porcelain")
    with pytest.raises(ValueError, match="索引|隐藏"):
        w.cleanup("web", "s1")
    assert (info.path / "hello.txt").read_text(encoding="utf8") == "只在副本中的改动"


def test_ignored_files_and_changed_git_link_prevent_cleanup(
    cfg: Config, task: Task, tmp_path: Path, repo: Path
) -> None:
    gitdir = Path(git(repo, "rev-parse", "--absolute-git-dir"))
    (gitdir / "info/exclude").write_text("keep.secret\n", encoding="utf8")
    w = Worktrees(cfg.projects, tmp_path)
    info = w.ensure(task)
    private = info.path / "keep.secret"
    private.write_bytes(b"private")
    with pytest.raises(ValueError, match="忽略"):
        w.cleanup("web", "s1")
    assert private.read_bytes() == b"private"
    private.unlink()
    git(repo, "worktree", "remove", str(info.path))
    git(repo, "worktree", "add", str(info.path), info.branch)
    with pytest.raises(ValueError, match="托管"):
        w.cleanup("web", "s1")
    assert info.path.exists()


def test_retained_branch_is_reusable_but_not_transferable(
    cfg: Config, task: Task, tmp_path: Path
) -> None:
    first = Worktrees(cfg.projects, tmp_path, "one")
    info = first.ensure(task)
    first.cleanup("web", "s1")
    other = Worktrees(cfg.projects, tmp_path, "two")
    with pytest.raises(ValueError, match="分支"):
        other.ensure(task)
    assert not info.path.exists()
    assert Worktrees(cfg.projects, tmp_path, "one").ensure(task) == info


def test_unassociated_local_branch_is_never_adopted(
    cfg: Config, task: Task, tmp_path: Path, repo: Path
) -> None:
    git(repo, "branch", "dj/s1")
    w = Worktrees(cfg.projects, tmp_path)
    with pytest.raises(ValueError, match="分支"):
        w.ensure(task)
    assert not w.bindings and not w.location("web", "s1").exists()


def test_git_environment_does_not_redirect_target(
    cfg: Config, task: Task, tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    foreign = tmp_path / "foreign"
    git(tmp_path, "init", "-b", "master", str(foreign))
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(foreign))
    monkeypatch.setenv("GIT_INDEX_FILE", str(foreign / ".git/index"))
    assert Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo.resolve()
    assert Worktrees(cfg.projects, tmp_path).ensure(task).branch == "dj/s1"
    assert not (foreign / ".git/index").exists()


def test_configured_project_must_be_the_real_repo_root(
    cfg: Config, task: Task, tmp_path: Path, repo: Path
) -> None:
    sub = repo / "subfolder"
    sub.mkdir()
    cfg.projects["web"].path = sub
    w = Worktrees(cfg.projects, tmp_path)
    with pytest.raises(ValueError, match="根目录"):
        w.ensure(task)
    assert not w.bindings
