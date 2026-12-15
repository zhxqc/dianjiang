"""Small local proofs and counters. Feishu remains the only source of tasks."""

import json
from hashlib import sha256
from typing import Any

from ..config import Config
from ..models import Task
from ..models import TaskStatus as S


def digest(*parts: object) -> str:
    data = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


class Ledger:
    """Bind a claim to the exact board row, task contents and local checkout mapping."""

    def __init__(self, cfg: Config, local: dict[str, Any]) -> None:
        self.cfg = cfg
        self.scope = digest(cfg.node_id, cfg.feishu.app_token, cfg.feishu.table_id)
        if local.get("scope") != self.scope:
            if "scope" in local:
                local.pop("setup", None)
                local.pop("trial", None)
            # Old unscoped names are not proof of a claim on this board.
            for key in ("reviews", "retries", "observed", "claims"):
                local.pop(key, None)
            local["scope"] = self.scope
        self.observed: dict[str, dict[str, Any]] = local.setdefault("observed", {})
        self.claims: dict[str, str] = local.setdefault("claims", {})

    def revision(self, task: Task) -> str:
        project = self.cfg.projects.get(task.project)
        paths = (str(project.path), str(project.worktree_root)) if project else None
        return digest(self.scope, paths, task.model_dump(mode="json"))

    def claimed(self, task: Task) -> bool:
        return task.task_id in self.claims and self.claims[task.task_id] == self.revision(task)

    def retries(self, task: Task) -> int:
        previous = self.observed.get(task.task_id)
        if not previous or previous["record"] != task.record_id:
            return task.retry_count
        return max(previous["count"], task.retry_count)

    def observe(self, task: Task, *, claim: bool = False, count: int | None = None) -> bool:
        key = task.task_id
        previous = self.observed.get(key)
        retries = self.retries(task)
        if count is not None:
            # A rejection written by this node is already counted.
            retries = max(retries, count)
        elif (
            task.status == S.REJECTED
            and previous
            and previous["record"] == task.record_id
            and previous["status"] == S.IN_REVIEW
        ):
            retries = max(previous["count"] + 1, task.retry_count)
        current = {"record": task.record_id, "status": task.status.value, "count": retries}
        # Keep only the previous review edge or a non-zero counter, never a board mirror.
        if task.status != S.IN_REVIEW and retries == 0:
            changed = self.observed.pop(key, None) is not None
        else:
            changed = previous != current
            if changed:
                self.observed[key] = current
        if claim:
            self.claims[key] = self.revision(task)
            return True
        if key in self.claims and not self.claimed(task):
            del self.claims[key]
            return True
        return changed

    def reconcile(self, tasks: dict[str, Task]) -> bool:
        changed = False
        for index in (self.claims, self.observed):
            for key in index.keys() - tasks.keys():
                del index[key]
                changed = True
        for task in tasks.values():
            changed |= self.observe(task)
        return changed
