import asyncio
from time import monotonic

from ..models import Task
from ..models import TaskStatus as S
from .diagnostics import diagnostic
from .service import Hub


class Orchestrator:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        self.enabled = False
        self.trigger = asyncio.Event()
        self.generation = 0

    def toggle(self, enabled: bool) -> None:
        if self.enabled != enabled or not enabled:
            self.generation += 1
        self.enabled = enabled
        self.hub.log("scheduler", "自动调度已启动" if enabled else "自动调度已暂停")
        self.trigger.set()

    async def decide(self, t: Task) -> None:
        h = self.hub
        generation = self.generation
        if t.status == S.DONE:
            await h.maybe_cleanup(t)
            return
        decision = h.plan(t)
        if decision.code in {"block", "retry"}:
            blocked = decision.code == "block"
            changes = {}
            if t.status == S.REJECTED:
                changes = {"claimed_node": "", "retry_count": max(h.ledger.retries(t), 1)}
            t = await h.change(t, status=S.BLOCKED if blocked else S.READY, **changes)
            h.log("blocked" if blocked else "retry", decision.why, t)
            if blocked or generation != self.generation:
                return
            decision = h.plan(t)
        if decision.code != "dispatch":
            h.log(*decision, t)
            return
        key = h.cooldown_key(t)
        h.cooldown[key] = monotonic() + h.cfg.wake_cooldown_seconds
        await h.dispatch(t, lambda: generation == self.generation)

    async def scan(self) -> None:
        generation = self.generation
        async with self.hub.lock:
            if generation != self.generation:
                return
            await self.hub.sync()
            now = monotonic()
            self.hub.cooldown = {k: v for k, v in self.hub.cooldown.items() if v > now}
            rows = list(self.hub.tasks.values())
        for t in rows:
            # Yield between effects. A pause + resume also invalidates the previous round.
            await asyncio.sleep(0)
            async with self.hub.lock:
                if generation != self.generation or not self.hub.connected:
                    return
                if self.hub.tasks.get(t.task_id) != t:
                    continue
                try:
                    await self.decide(t)
                except Exception as exc:
                    self.hub.log("error", diagnostic(exc), t)

    async def run(self) -> None:
        while True:
            self.trigger.clear()
            if self.enabled:
                try:
                    await self.scan()
                except Exception as exc:
                    self.hub.log("error", f"扫描失败，稍后重试 ({type(exc).__name__})")
            try:
                async with asyncio.timeout(self.hub.cfg.poll_seconds):
                    await self.trigger.wait()
            except TimeoutError:
                pass
