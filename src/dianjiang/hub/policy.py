"""Side-effect-free dispatch and state-transition rules shared by HTTP, MCP and polling."""

from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import NamedTuple

from ..config import Config
from ..models import Task
from ..models import TaskStatus as S


class Decision(NamedTuple):
    code: str
    why: str


TRANSITIONS = {
    S.READY: {S.IN_PROGRESS, S.BLOCKED},
    S.IN_PROGRESS: {S.IN_REVIEW},
    S.IN_REVIEW: {S.DONE, S.REJECTED, S.BLOCKED},
    S.REJECTED: {S.READY, S.BLOCKED},
}


def check_transition(before: S, after: S) -> None:
    if after not in TRANSITIONS.get(before, set()):
        raise ValueError(f"不允许从 {before} 变更为 {after}")


def cycle(task: Task, tasks: Mapping[str, Task]) -> bool:
    """Only registration can add an edge. Follow it iteratively, even for deep graphs."""
    stack = task.depends_on.copy()
    seen: set[str] = set()
    while stack:
        key = stack.pop()
        if key == task.task_id:
            return True
        if key in tasks and key not in seen:
            seen.add(key)
            stack.extend(tasks[key].depends_on)
    return False


def cyclic_dependencies(tasks: Mapping[str, Task]) -> set[str]:
    """Tasks in or downstream of a cycle. Completed dependencies break the chain."""
    graph: TopologicalSorter[str] = TopologicalSorter()
    for key, t in tasks.items():
        if t.status != S.DONE and t.depends_on:
            graph.add(key, *(k for k in t.depends_on if k in tasks and tasks[k].status != S.DONE))
    try:
        graph.prepare()
    except CycleError:
        # After CycleError the acyclic part can still be drained.
        unresolved = {key for key, t in tasks.items() if t.status != S.DONE and t.depends_on}
        while graph.is_active():
            ready = graph.get_ready()
            unresolved.difference_update(ready)
            graph.done(*ready)
        return unresolved
    return set()


@dataclass(frozen=True)
class Policy:
    cfg: Config
    tasks: Mapping[str, Task]
    owners: Mapping[str, str]
    pending: Mapping[str, str]
    usage: Mapping[str, int]
    cycles: set[str]
    reviewing: Mapping[tuple[str, str], set[str]]

    def admit(self, t: Task, retries: int) -> Decision | None:
        if t.project not in self.cfg.projects:
            return Decision("project", "本机没有该项目")
        if t.status == S.IN_REVIEW and not t.reviewer:
            return Decision("manual", "等待人工在内置浏览器验收")
        if t.status != S.IN_REVIEW and t.target_node and t.target_node != self.cfg.node_id:
            return Decision("node", "任务指定其他节点")
        if t.status not in (S.READY, S.IN_REVIEW):
            return Decision(
                "skip",
                {
                    S.DONE: "已通过验收",
                    S.TODO: "草稿尚未开始，请在飞书改为待执行",
                    S.IN_PROGRESS: "执行者已认领，等待提交结果",
                    S.BLOCKED: "已阻塞，等待人工处理",
                    S.REJECTED: "等待打回重排",
                }[t.status],
            )
        if t.target not in self.cfg.agents:
            return Decision("agent", "本机未配置目标工具")
        if (
            t.status == S.IN_REVIEW
            and t.claimed_node
            and t.claimed_node != self.cfg.node_id
            and not self.cfg.projects[t.project].auto_fetch_on_review
        ):
            return Decision("node", "跨机审核请开启 auto_fetch_on_review 并先推送分支")
        if retries > self.cfg.max_retries:
            return Decision("blocked", "超过打回上限")
        if t.task_id in self.cycles:
            return Decision("cycle", "依赖链存在循环，请修改飞书中的前置依赖")
        for key in t.depends_on:
            if key not in self.tasks:
                return Decision("dependency", f"找不到前置任务 {key}")
            if self.tasks[key].status != S.DONE:
                return Decision("dependency", f"前置任务 {key} 尚未完成")
        if t.status == S.READY and (waiting := self.reviewing.get((t.project, t.session))):
            return Decision("session", f"等待 {min(waiting)} 完成验收，保护同一工作树的交付内容")
        occupied = {
            **self.owners,
            **{key: name for name, key in self.pending.items() if key != t.task_id},
        }
        for key, owner in occupied.items():
            other = self.tasks[key]
            if owner == t.target:
                return Decision("busy", f"目标工具正在处理 {key}")
            if t.exclusive and other.exclusive:
                return Decision("exclusive", f"等待 {key} 释放桌面独占锁")
            if other.project == t.project and other.session == t.session:
                return Decision("session", f"同一工作树正在被 {key} 使用")
        if self.usage.get(t.target, 0) >= self.cfg.agents[t.target].daily_quota:
            return Decision("quota", "今日认领配额已用完")
        return None

    def plan(self, t: Task, retries: int, *, cooling: bool) -> Decision:
        local = t.project in self.cfg.projects and (
            not t.target_node or t.target_node == self.cfg.node_id
        )
        if local and t.status in (S.REJECTED, S.READY):
            if max(retries, int(t.status == S.REJECTED)) > self.cfg.max_retries:
                return Decision("block", "超过打回上限，停止派发")
            if t.status == S.REJECTED:
                return Decision("retry", "打回任务重新排队")
        if reason := self.admit(t, retries):
            return reason
        if self.pending.get(t.target) == t.task_id:
            return Decision("pending", "已唤醒，等待目标工具认领")
        if cooling:
            return Decision("cooldown", "唤醒冷却期内，跳过重复通知")
        return Decision("dispatch", "可派发审核" if t.status == S.IN_REVIEW else "可派发执行")
