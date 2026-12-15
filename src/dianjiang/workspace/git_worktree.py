from __future__ import annotations

import json
import os
import socket
import subprocess
from pathlib import Path

from ..config import atomic_write
from ..models import ProjectConfig, Task, WorktreeInfo


def git(path: Path, *args: str, check: bool = True) -> str:
    try:
        return run_git(path, *args, check=check)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Git {args[0]} 超时，请检查仓库与远端连接") from exc


def run_git(path: Path, *args: str, check: bool) -> str:
    # A hub started inside a hook must not inherit that checkout's index or repository.
    env = os.environ.copy()
    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
    ):
        env.pop(name, None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(path), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        env=env,
    )
    if check and proc.returncode:
        raise ValueError(f"Git {args[0]} 失败，检查路径、分支、远端和工作树状态 ({path})")
    return proc.stdout.rstrip("\r\n") if not proc.returncode else ""


def dirty(path: Path) -> bool:
    return bool(
        git(path, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")
    )


def verify_index(path: Path) -> None:
    # A clean status cannot prove clean contents for these deliberately hidden entries.
    entries = git(path, "ls-files", "-v", "-z").split("\0")
    if any(row and (row[0] == "S" or row[0].islower()) for row in entries):
        raise ValueError("Git 索引存在隐藏检查标记或稀疏检出，请先人工核实文件")


def available(port: int) -> bool:
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


class Worktrees:
    """Only the hub's serialized mutations allocate ports or change bindings."""

    def __init__(self, projects: dict[str, ProjectConfig], state: Path, scope: str = "") -> None:
        self.scope = scope
        self.projects = projects
        self.file = state / "worktrees.json"
        state_data = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        # v1 was a flat map of project/session entries, without provenance.
        self.bindings: dict[str, dict[str, int | str]] = state_data.get("active", state_data)
        self.retained: dict[str, dict[str, str]] = state_data.get("retained", {})

    def save(self) -> None:
        data = {"active": self.bindings, "retained": self.retained}
        atomic_write(self.file, json.dumps(data, ensure_ascii=False, indent=2))

    def entries(self, project: str) -> dict[Path, str]:
        repo = self.projects[project].path
        if Path(git(repo, "rev-parse", "--show-toplevel")).resolve() != repo.resolve():
            raise ValueError("项目路径须指向 Git 仓库根目录")
        raw = git(repo, "worktree", "list", "--porcelain", "-z")
        result = {}
        for block in raw.split("\0\0"):
            if not block:
                continue
            parts = dict(line.partition(" ")[::2] for line in block.split("\0"))
            path = Path(parts["worktree"]).resolve()
            result[path] = parts.get("branch", "").removeprefix("refs/heads/") or "(detached)"
        return result

    def location(self, project: str, session: str) -> Path:
        root = self.projects[project].worktree_root.resolve()
        target = root / session
        if (
            target.resolve().parent != root
            or target.resolve() != target
            or session.endswith((".", ".lock"))
            or ".." in session
            or (
                os.path.isreserved(target)
                if hasattr(os.path, "isreserved")
                else os.name == "nt" and target.is_reserved()
            )
        ):
            raise ValueError("无效 session_key 或工作树路径")
        return target

    @staticmethod
    def proof(path: Path) -> str:
        """A replacement checkout at the same location is a different object."""
        link = path / ".git"
        if not link.is_file() or link.is_symlink():
            raise ValueError("无法核实托管工作树的 Git 目录")
        stat = link.stat()
        return f"{stat.st_dev}:{stat.st_ino}:{stat.st_mtime_ns}:{link.read_text(encoding='utf-8').strip()}"

    def managed(self, project: str, path: Path, branch: str) -> bool:
        binding = self.bindings.get(f"{project}/{path.name}")
        if not binding or binding.get("path") != str(path) or binding.get("branch") != branch:
            return False
        try:
            return (
                binding.get("scope") == self.scope
                and path != self.projects[project].path.resolve()
                and path == self.location(project, path.name)
                and branch == f"dj/{path.name}"
                and binding.get("proof") == self.proof(path)
            )
        except (OSError, ValueError):
            return False

    def list(self, project: str) -> list[WorktreeInfo]:
        result = []
        for path, branch in self.entries(project).items():
            binding = self.bindings.get(f"{project}/{path.name}", {})
            managed = self.managed(project, path, branch)
            result.append(
                WorktreeInfo(
                    project=project,
                    path=path,
                    branch=branch,
                    dirty=not path.exists() or dirty(path),
                    managed=managed,
                    session_key=path.name if managed else None,
                    dev_port=int(binding["port"]) if managed else None,
                )
            )
        return result

    def ensure(self, task: Task, review: bool = False) -> WorktreeInfo:
        project, session = task.project, task.session
        cfg = self.projects[project]
        path = self.location(project, session)
        key = f"{project}/{session}"
        branch = f"dj/{session}"
        git(cfg.path, "check-ref-format", "--branch", branch)
        binding = self.bindings.get(key)
        if binding and binding["path"] != str(path):
            raise ValueError("已有会话绑定其他目录，请先核对工作树根目录")
        if binding:
            port = int(binding["port"])
        else:
            used = {int(b["port"]) for b in self.bindings.values()}
            lo, hi = cfg.port_pool
            port = next((p for p in range(lo, hi + 1) if p not in used and available(p)), 0)
            if not port:
                raise ValueError("没有空闲开发端口，请扩大端口池")
        entries = self.entries(project)
        if path in entries and entries[path] != branch:
            raise ValueError("该目录已绑定其他分支")
        if path == cfg.path.resolve() or path == next(iter(entries)):
            raise ValueError("不能托管主工作树")
        if path in entries and not self.managed(project, path, branch):
            raise ValueError("已有同名工作树，缺少可验证的托管绑定，请使用其他会话")
        if binding and path not in entries:
            raise ValueError("托管工作树已丢失，请核实项目和会话绑定")
        fetch = review and cfg.auto_fetch_on_review
        if fetch:
            git(cfg.path, "fetch", "origin", f"refs/heads/{branch}:refs/remotes/origin/{branch}")
        if path not in entries:
            if path.exists() or branch in entries.values():
                raise ValueError("工作树目录或分支已被占用，请核对项目映射")
            path.parent.mkdir(parents=True, exist_ok=True)
            tip = git(cfg.path, "rev-parse", "--verify", f"refs/heads/{branch}", check=False)
            if tip:
                if self.retained.get(key) != {
                    "scope": self.scope,
                    "repo": str(cfg.path.resolve()),
                    "tip": tip,
                }:
                    raise ValueError("已有同名分支，来源或提交不符，请核对后换用其他会话")
                git(cfg.path, "worktree", "add", str(path), branch)
            else:
                git(cfg.path, "check-ref-format", f"refs/heads/{cfg.main_branch}")
                start = (
                    f"refs/remotes/origin/{branch}" if fetch else f"refs/heads/{cfg.main_branch}"
                )
                git(cfg.path, "worktree", "add", "-b", branch, str(path), start)
        if not binding:
            # A subsequent failed review merge must not strand a newly created checkout.
            self.retained.pop(key, None)
            self.bindings[key] = {
                "path": str(path),
                "port": port,
                "branch": branch,
                "proof": self.proof(path),
                "scope": self.scope,
            }
            self.save()
        if fetch:
            verify_index(path)
            if dirty(path):
                raise ValueError("审核工作树存在未提交改动，无法快进同步")
            git(path, "merge", "--ff-only", f"refs/remotes/origin/{branch}")
            if git(path, "rev-parse", "HEAD") != git(
                path, "rev-parse", f"refs/remotes/origin/{branch}"
            ):
                raise ValueError("审核分支与远端不一致")
        return WorktreeInfo(
            project=project,
            path=path,
            branch=branch,
            session_key=session,
            dev_port=port,
            dirty=dirty(path),
            managed=True,
        )

    def history(self, info: WorktreeInfo) -> dict[str, list[str]]:
        base = self.projects[info.project].main_branch
        files = git(
            info.path, "diff", "--name-only", f"refs/heads/{base}...HEAD", "--", check=False
        ).splitlines()
        return {
            "git_log": git(info.path, "log", "-5", "--oneline").splitlines(),
            "changed_files": files,
            "working_changes": git(
                info.path,
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignore-submodules=none",
            ).splitlines(),
        }

    def submit(self, task: Task) -> list[str]:
        cfg = self.projects[task.project]
        path = self.location(task.project, task.session)
        branch = f"dj/{task.session}"
        if self.entries(task.project).get(path) != branch or not self.managed(
            task.project, path, branch
        ):
            raise ValueError("找不到原托管工作树或分支已切换")
        warnings = []
        if cfg.require_clean_commit or cfg.auto_push_on_submit:
            verify_index(path)
        if dirty(path):
            if cfg.require_clean_commit:
                raise ValueError("请先提交工作树中的改动")
            warnings.append("工作树有未提交改动，远端无法看到这些改动")
        if cfg.auto_push_on_submit:
            git(path, "push", "origin", f"HEAD:refs/heads/{branch}")
        return warnings

    def cleanup(self, project: str, session: str) -> None:
        key = f"{project}/{session}"
        binding = self.bindings.get(key)
        path = self.location(project, session)
        entries = self.entries(project)
        if (
            not binding
            or not self.managed(project, path, f"dj/{session}")
            or path == next(iter(entries))
            or entries.get(path) != binding["branch"]
            or path == self.projects[project].path.resolve()
        ):
            raise ValueError("仅允许清理点将台托管的原工作树")
        verify_index(path)
        if dirty(path) or git(path, "ls-files", "--others", "--ignored", "--exclude-standard"):
            raise ValueError("存在未提交或已忽略文件，请先人工处理")
        repo = self.projects[project].path
        tip = git(path, "rev-parse", "HEAD")
        git(repo, "worktree", "remove", str(path))
        self.retained[key] = {"scope": self.scope, "repo": str(repo.resolve()), "tip": tip}
        del self.bindings[key]
        self.save()
