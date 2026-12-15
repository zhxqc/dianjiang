import asyncio
import json
from collections import deque
from collections.abc import Callable
from datetime import date
from pathlib import Path
from time import monotonic
from typing import Any, NamedTuple

from ..agents import label
from ..boards.base import TaskBoard
from ..config import Config, atomic_write
from ..models import DecisionLog, Task, WakeConfig
from ..models import TaskStatus as S
from ..wakers.base import wake
from ..wakers.presets import preset
from ..workspace.git_worktree import Worktrees
from ..workspace.launcher import launch
from .diagnostics import diagnostic
from .ide import IDEs
from .ledger import Ledger
from .policy import Decision, Policy, check_transition, cycle, cyclic_dependencies


class Notification(NamedTuple):
    task_id: str
    until: float
    revision: str


class Hub:
    def __init__(
        self, cfg: Config, board: TaskBoard, state: Path, ides: IDEs | None = None
    ) -> None:
        self.ides = ides or IDEs(8765)
        self.lock = asyncio.Lock()
        self.tasks: dict[str, Task] = {}
        self.logs: deque[DecisionLog] = deque(maxlen=500)
        self.active: dict[str, tuple[str, str]] = {}
        self.pending: dict[str, Notification] = {}
        self.cooldown: dict[tuple[str, str, bool], float] = {}
        self.file = state / "node.json"
        self.local: dict[str, Any] = (
            json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        )
        self.owners: dict[str, str] = {}
        self.reviewing: dict[tuple[str, str], set[str]] = {}
        self.needs_save = False
        self.cycles: set[str] = set()
        self.configure(cfg, board)
        self.log("start", "本机服务就绪，自动调度已暂停")

    def configure(self, cfg: Config, board: TaskBoard) -> None:
        """Replace all board-dependent state together, also on a live YAML reload."""
        previous = self.local.get("scope")
        # Prepare both local stores before replacing any live state.
        local = self.local.copy()
        ledger = Ledger(cfg, local)
        trees = Worktrees(cfg.projects, self.file.parent, ledger.scope)
        self.local, self.ledger, self.trees = local, ledger, trees
        self.cfg, self.board = cfg, board
        self.connected = False
        self.tasks.clear()
        self.owners.clear()
        self.reviewing.clear()
        self.cycles.clear()
        self.active.clear()
        self.pending.clear()
        self.cooldown.clear()
        self.needs_save |= previous != self.ledger.scope

    def set_wake(self, agent: str, wake_config: WakeConfig) -> None:
        self.cfg.agents[agent].wake = wake_config
        self.active.pop(agent, None)
        self.log("mode", f"已保存唤醒模式 · {wake_config.kind}", agent=agent)

    def persist(self) -> None:
        try:
            atomic_write(self.file, json.dumps(self.local, ensure_ascii=False))
        except OSError:
            self.connected = False
            self.needs_save = True
            self.log("error", "本机记录未能保存，请检查磁盘空间与权限后重新同步")
            raise
        self.needs_save = False

    def usage(self) -> dict[str, int]:
        today = date.today().isoformat()
        if self.local.get("date") != today:
            self.local.update(date=today, usage={})
        return self.local["usage"]

    def log(self, action: str, why: str, task: Task | None = None, agent: str = "") -> None:
        self.logs.appendleft(
            DecisionLog(
                action=action,
                why=why,
                task_id=task.task_id if task else "",
                agent=agent or (task.target if task else ""),
                status=task.status if task else "",
            )
        )

    def roster(self) -> dict[str, Any]:
        result = {}
        pending = self.valid_pending()
        for name, profile in self.cfg.agents.items():
            current = self.active.get(name)
            busy = next((k for k, n in self.owners.items() if n == name), None)
            result[name] = dict(
                display=label(name),
                capabilities=profile.capabilities,
                constraints=profile.constraints,
                daily_quota=profile.daily_quota,
                used=self.usage().get(name, 0),
                active_session_key=current[1] if current else None,
                active_project=current[0] if current else None,
                busy=busy,
                pending=pending.get(name),
                kind=profile.wake.kind,
                dry_run=profile.wake.dry_run or profile.wake.kind == "dry_run",
            )
        return {"node_id": self.cfg.node_id, "projects": list(self.cfg.projects), "agents": result}

    def routed(self, t: Task) -> Task:
        return t.model_copy(
            update={
                "assignee": self.cfg.agent_key(t.assignee),
                "reviewer": self.cfg.agent_key(t.reviewer),
            }
        )

    def owner(self, t: Task) -> str:
        if (
            t.status == S.IN_PROGRESS
            and (t.claimed_node or t.target_node or self.cfg.node_id) == self.cfg.node_id
        ):
            return t.assignee
        if t.status == S.IN_REVIEW:
            return t.reviewer if self.ledger.claimed(t) else ""
        return ""

    def index_resources(self, t: Task) -> None:
        # An unclaimed review reserves its workspace, but no tool or desktop.
        if t.status == S.IN_REVIEW:
            self.reviewing.setdefault((t.project, t.session), set()).add(t.task_id)
        if owner := self.owner(t):
            self.owners[t.task_id] = owner
        else:
            self.owners.pop(t.task_id, None)

    def remember(self, t: Task) -> None:
        """Update the same indexes used for complete board snapshots."""
        previous = self.tasks.get(t.task_id)
        if previous and previous.status == S.IN_REVIEW:
            key = previous.project, previous.session
            self.reviewing[key].discard(t.task_id)
            if not self.reviewing[key]:
                del self.reviewing[key]
        self.tasks[t.task_id] = t
        self.index_resources(t)
        if not previous or previous.depends_on != t.depends_on or t.status == S.DONE:
            self.cycles = cyclic_dependencies(self.tasks)

    async def sync(self) -> None:
        try:
            rows = [self.routed(t) for t in await self.board.list_tasks()]
            tasks = {t.task_id: t for t in rows}
            if len(tasks) != len(rows):
                raise ValueError("飞书中 task_id 重复，请先修正")
        except Exception as exc:
            self.connected = False
            self.log("error", diagnostic(exc))
            raise
        if self.ledger.reconcile(tasks) or self.needs_save:
            self.persist()
        self.tasks, self.connected = tasks, True
        self.owners.clear()
        self.reviewing.clear()
        for task in tasks.values():
            self.index_resources(task)
        self.cycles = cyclic_dependencies(tasks)
        for name, (key, until, revision) in list(self.pending.items()):
            if (
                key not in tasks
                or revision != self.ledger.revision(tasks[key])
                or tasks[key].target != name
                or tasks[key].status not in (S.READY, S.IN_REVIEW)
                or monotonic() >= until
                or self.owner(tasks[key])
            ):
                del self.pending[name]
        self.log("sync", f"已同步 {len(rows)} 条飞书任务")

    async def register(self, task: Task) -> Task:
        async with self.lock:
            await self.sync()
            if task.task_id in self.tasks or task.task_id in task.depends_on:
                raise ValueError("任务编号重复或依赖自身")
            if cycle(task, self.tasks):
                raise ValueError("任务依赖存在循环")
            if task.status != S.READY or task.record_id or task.claimed_node or task.retry_count:
                raise ValueError("仅可登记新任务")
            try:
                created = self.routed(await self.board.create(self.routed(task)))
            except Exception:
                self.connected = False
                self.log("conflict", "任务登记未确认，请先同步核实，勿重复登记", task)
                raise
            self.remember(created)
            self.log("register", "任务已登记", created)
            return created

    def get(self, key: str) -> Task:
        if key not in self.tasks:
            raise ValueError("任务不存在")
        return self.tasks[key]

    def reserve(self, t: Task) -> None:
        self.pending[t.target] = Notification(
            t.task_id,
            monotonic() + max(30, self.cfg.wake_cooldown_seconds),
            self.ledger.revision(t),
        )

    def valid_pending(self) -> dict[str, str]:
        now = monotonic()
        return {
            name: key
            for name, (key, until, _) in self.pending.items()
            if until > now and key in self.tasks
        }

    def policy(self) -> Policy:
        return Policy(
            self.cfg,
            self.tasks,
            self.owners,
            self.valid_pending(),
            self.usage(),
            self.cycles,
            self.reviewing,
        )

    def reason(self, t: Task) -> Decision | None:
        return self.policy().admit(t, self.ledger.retries(t))

    def cooldown_key(self, t: Task) -> tuple[str, str, bool]:
        wake = self.cfg.agents[t.target].wake
        return self.ledger.revision(t), wake.kind, wake.dry_run

    def plan(self, t: Task, policy: Policy | None = None) -> Decision:
        if not self.connected:
            return Decision("offline", "当前为上次快照，请重新同步飞书")
        if t.status == S.IN_PROGRESS and self.owner(t) and not self.ledger.claimed(t):
            return Decision("unconfirmed", "本机缺少有效认领，核实后请在飞书改回待执行并重新认领")
        return (policy or self.policy()).plan(
            t,
            self.ledger.retries(t),
            cooling=t.target in self.cfg.agents
            and monotonic() < self.cooldown.get(self.cooldown_key(t), 0),
        )

    def snapshot(self, rows: list[Task]) -> dict[str, Any]:
        policy = self.policy()
        return {
            "tasks": [t.model_dump(mode="json") for t in rows],
            "decisions": {
                t.task_id: {**self.plan(t, policy)._asdict(), "revision": self.ledger.revision(t)}
                for t in rows
            },
        }

    async def dispatch(self, t: Task, current: Callable[[], bool] | None = None) -> None:
        agent = t.target
        profile = self.cfg.agents[agent]
        cfg = profile.wake
        if cfg.kind in ("win_uia", "cdp"):
            cfg = preset(agent, cfg)
        real = not cfg.dry_run and cfg.kind != "dry_run"

        async def allowed() -> bool:
            if not current:
                return True
            if real and current():
                await self.sync()
                if self.tasks.get(t.task_id) != t or self.reason(t):
                    self.log("conflict", "待派任务或资源已变化，已取消本次唤醒", t)
                    return False
            return current()

        if profile.open_worktree_on_wake:
            program = profile.launch_command or (
                await asyncio.to_thread(self.ides.launchers, self.cfg)
            ).get(agent)
            if program:
                target = self.trees.location(t.project, t.session)
                if cfg.dry_run or cfg.kind == "dry_run":
                    self.log("open", f"Dry-Run · 将用 {label(agent)} 打开 {target}", t)
                else:
                    info = await asyncio.to_thread(self.trees.ensure, t, t.status == S.IN_REVIEW)
                    if not await allowed():
                        return
                    await asyncio.to_thread(launch, program, info.path)
                    self.log("open", f"已请求 {label(agent)} 打开 {info.path}", t)
                    if agent.casefold() in {"antigravity", "cursor", "grok_build"}:
                        cfg = cfg.model_copy(update={"workspace_title": info.path.name})
                    await asyncio.sleep(cfg.delay)
        mode = "new"
        if t.session_mode == "continue":
            mode = "continue" if self.active.get(agent) == (t.project, t.session) else "restore"
        if not await allowed():
            return
        # get_roster may arrive as soon as the IDE receives Enter, before wake returns.
        if real:
            self.reserve(t)
        delivered = False
        try:
            result = await wake(cfg, mode, t.session)
            delivered = result != "dry_run"
        finally:
            if real and not delivered:
                self.pending.pop(agent, None)
        if delivered:
            self.active[agent] = (t.project, t.session)
            self.reserve(t)
        self.log(
            "wake",
            "唤醒暗号已填入，等待手动回车"
            if result != "dry_run" and not cfg.auto_submit
            else {
                "dry_run": "Dry-Run 模拟派发，未操作窗口",
                "continue": "在当前会话发送暗号",
                "restored": "切回匹配会话并发送暗号",
                "new": "新建对话并发送暗号",
            }[result],
            t,
        )

    def verify_revision(self, t: Task, revision: str) -> None:
        if revision and revision != self.ledger.revision(t):
            raise ValueError("任务内容已变化，请刷新并重新核实")

    async def claim_task(self, task_id: str, agent: str, revision: str = "") -> dict[str, Any]:
        async with self.lock:
            await self.sync()
            agent = self.cfg.agent_key(agent)
            t = self.get(task_id)
            self.verify_revision(t, revision)
            if agent != t.target or not agent:
                raise ValueError("当前工具与任务指派不符")
            if reason := self.reason(t):
                self.log(*reason, t)
                raise ValueError(reason[1])
            review = t.status == S.IN_REVIEW
            info = await asyncio.to_thread(self.trees.ensure, t, review)
            history = await asyncio.to_thread(self.trees.history, info)
            # Git preparation may take seconds. A per-row preflight alone cannot detect
            # a newly occupied desktop or a prerequisite that was reopened meanwhile.
            await self.sync()
            if t != self.get(task_id) or self.reason(t):
                self.log("conflict", "工作树准备期间任务或资源已变化，请重新认领", t)
                raise ValueError("任务或资源已变化，请重新同步后认领")
            previous = [
                dict(
                    task_id=p.task_id,
                    result_summary=p.result_summary,
                    review_feedback=p.review_feedback,
                )
                for p in self.tasks.values()
                if p.project == t.project
                and p.session == t.session
                and p.task_id != t.task_id
                and (p.result_summary or p.review_feedback)
            ]
            if not review:
                check_transition(t.status, S.IN_PROGRESS)
                try:
                    t = self.routed(await self.board.claim_task(t, self.cfg.node_id))
                except Exception:
                    self.connected = False
                    self.log("conflict", "认领未确认，请重新同步", t)
                    raise
            self.pending.pop(agent, None)
            self.ledger.observe(t, claim=True)
            self.remember(t)
            self.active[agent] = (t.project, t.session)
            usage = self.usage()
            usage[agent] = usage.get(agent, 0) + 1
            self.persist()
            self.log("claim", "已认领审核" if review else "已认领执行", t)
            return dict(
                task=t.model_dump(mode="json"),
                revision=self.ledger.revision(t),
                worktree=info.model_dump(mode="json"),
                role="review" if review else "execute",
                handoff_context=dict(
                    previous_tasks=previous,
                    last_review=t.review_feedback
                    or next(
                        (p["review_feedback"] for p in reversed(previous) if p["review_feedback"]),
                        "",
                    ),
                    **history,
                ),
            )

    async def change(
        self, t: Task, *, status: S, retry_count: int | None = None, **changes: object
    ) -> Task:
        check_transition(t.status, status)
        if retry_count is not None:
            changes["retry_count"] = retry_count
        try:
            updated = self.routed(await self.board.update(t, status=status, **changes))
        except Exception:
            self.connected = False
            self.log("conflict", "飞书未确认更新，请先同步核实再操作", t)
            raise
        self.ledger.observe(updated, count=retry_count)
        self.remember(updated)
        self.persist()
        return updated

    async def submit_result(
        self, task_id: str, agent: str, result_summary: str, revision: str = ""
    ) -> dict[str, Any]:
        async with self.lock:
            await self.sync()
            agent = self.cfg.agent_key(agent)
            t = self.get(task_id)
            if (
                not agent
                or t.status != S.IN_PROGRESS
                or self.owner(t) != agent
                or not self.ledger.claimed(t)
            ):
                raise ValueError("只有本机执行者可以提交已认领任务")
            self.verify_revision(t, revision)
            if not result_summary.strip():
                raise ValueError("请填写执行结果和验证摘要")
            warnings = await asyncio.to_thread(self.trees.submit, t)
            updated = await self.change(
                t, status=S.IN_REVIEW, result_summary=result_summary, branch=f"dj/{t.session}"
            )
            self.log(
                "submit", "等待指派的审核者" if t.reviewer else "等待人工在内置浏览器验收", updated
            )
            return {"task": updated.model_dump(mode="json"), "warnings": warnings}

    async def review_task(
        self,
        task_id: str,
        agent: str,
        approved: bool,
        feedback: str,
        *,
        human: bool = False,
        revision: str = "",
    ) -> Task:
        async with self.lock:
            if human and not revision:
                revision = self.ledger.revision(self.get(task_id))
            await self.sync()
            self.verify_revision(self.get(task_id), revision)
            if not approved and not feedback.strip():
                raise ValueError("打回时请填写可复核的原因")
            agent = self.cfg.agent_key(agent)
            t = self.get(task_id)
            if (
                t.status != S.IN_REVIEW
                or (human and t.reviewer)
                or (not human and (not agent or agent != t.reviewer or not self.ledger.claimed(t)))
            ):
                raise ValueError("请由指定审核者认领审核，人工验收仅限控制台")
            attempts = self.ledger.retries(t) + int(not approved)
            status = (
                S.DONE
                if approved
                else (S.BLOCKED if attempts > self.cfg.max_retries else S.REJECTED)
            )
            updated = await self.change(
                t, status=status, review_feedback=feedback, retry_count=attempts
            )
            self.log(
                "review" if status != S.BLOCKED else "blocked",
                {
                    S.DONE: "验收通过",
                    S.REJECTED: "已打回，下一轮重新排队",
                    S.BLOCKED: "超出重试次数，停止派发",
                }[status],
                updated,
            )
            await self.maybe_cleanup(updated)
            return updated

    async def maybe_cleanup(self, t: Task) -> None:
        if (
            t.status == S.DONE
            and t.project in self.cfg.projects
            and self.cfg.projects[t.project].after_done == "cleanup_worktree"
            and f"{t.project}/{t.session}" in self.trees.bindings
        ):
            try:
                await self.sync()
                if self.tasks.get(t.task_id) != t:
                    self.log("keep", "验收记录已变化，保留工作树", t)
                    return
                await self.cleanup(t.project, t.session)
            except Exception as exc:
                # A failed optional cleanup must not turn a confirmed review into a retry.
                self.log("keep", diagnostic(exc), t)

    async def cleanup(self, project: str, session: str) -> None:
        if not self.connected:
            raise ValueError("需先成功同步飞书，才能确认工作树没有未完成任务")
        if project not in self.cfg.projects:
            raise ValueError("未知项目")
        if any(
            t.project == project and t.session == session and t.status != S.DONE
            for t in self.tasks.values()
        ):
            raise ValueError("该会话仍有未完成任务")
        await asyncio.to_thread(self.trees.cleanup, project, session)
        self.log("cleanup", f"已清理 {project} / {session}，保留分支")
