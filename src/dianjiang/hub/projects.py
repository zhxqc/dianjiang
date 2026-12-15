"""Bounded, read-only discovery of local Git working copies."""

import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter
from typing import Any

from pydantic import Field

from ..models import Key, Model
from ..workspace.git_worktree import git

SKIP = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "fork-repo",
    "dist",
    "build",
    "vendor",
    "__pycache__",
    "target",
    "$recycle.bin",
    "system volume information",
}


class Scan(Model):
    root: str
    depth: int = Field(default=3, ge=1, le=3)


class ProjectSetup(Model):
    path: str
    name: Key | None = None


class ImportProjects(Model):
    projects: list[ProjectSetup] = Field(min_length=1, max_length=200)


def workspace(config: Path) -> Path:
    return next(
        (
            p
            for p in config.parents
            if p.name.lower() in {"workspace", "workspaces", "projects", "code", "repos"}
        ),
        config.parent.parent,
    )


def identify(path: Path) -> dict[str, Any]:
    if not (path / ".git").exists():
        raise ValueError("未找到 Git 仓库")
    refs = git(
        path,
        "for-each-ref",
        "--format=%(refname:short)%09%(symref:short)%09%(HEAD)",
        "refs/heads",
        "refs/remotes/origin/HEAD",
    )
    branches = set()
    current = main = ""
    for line in refs.splitlines():
        name, target, head = line.split("\t")
        if target:
            main = target.removeprefix("origin/")
        else:
            branches.add(name)
        if head == "*":
            current = name
    branch = next((n for n in (main, "main", "master", current) if n in branches), "")
    if not branch:
        raise ValueError("仓库没有可用的本地主分支")
    last = git(path, "log", "-1", "--format=%cI", "HEAD", check=False)
    web = any(
        n.name == "package.json"
        or n.name.startswith(("vite.config.", "next.config.", "nuxt.config."))
        for n in path.iterdir()
    )
    return dict(
        name=re.sub(r"[^\w.-]", "-", path.name).strip(".")[:96] or "project",
        path=str(path),
        branch=branch,
        web=web,
        last_commit=last,
    )


def inspect_project(folder: str) -> dict[str, Any]:
    if not folder.strip():
        raise ValueError("请选择 Git 项目")
    p = Path(folder.strip().strip('"')).expanduser().resolve()
    if not p.is_dir():
        raise ValueError("项目目录不存在")
    root = Path(git(p, "rev-parse", "--show-toplevel")).resolve()
    return identify(root)


def scan(req: Scan) -> dict[str, Any]:
    start = perf_counter()
    root = Path(req.root.strip().strip('"')).expanduser().resolve()
    if not req.root.strip() or not root.is_dir():
        raise ValueError("请选择可读取的扫描目录")
    queue = [(root, 0)]
    repos = []
    skipped = 0
    while queue:
        path, depth = queue.pop()
        try:
            if (path / ".git").exists():
                repos.append(path)
                continue
            if depth >= req.depth:
                continue
            with os.scandir(path) as items:
                for item in items:
                    if (
                        item.name.startswith(".")
                        or item.name.lower() in SKIP
                        or not item.is_dir(follow_symlinks=False)
                    ):
                        continue
                    if (
                        getattr(item.stat(follow_symlinks=False), "st_file_attributes", 0)
                        & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        continue
                    queue.append((Path(item.path), depth + 1))
        except OSError:
            skipped += 1

    def read(p: Path) -> dict[str, Any]:
        try:
            return identify(p)
        except (ValueError, OSError) as exc:
            return dict(path=str(p), name=p.name, error=str(exc))

    with ThreadPoolExecutor(max_workers=6) as pool:
        projects = list(pool.map(read, sorted(repos)))
    projects.sort(key=lambda p: p.get("last_commit", ""), reverse=True)
    return dict(
        root=str(root),
        projects=projects,
        skipped=skipped,
        elapsed_ms=round((perf_counter() - start) * 1000),
    )
