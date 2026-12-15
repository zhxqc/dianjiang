import asyncio
import platform
import re
import shutil
import webbrowser
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from ..agents import label
from ..boards.base import TaskBoard
from ..boards.feishu_bitable import OPTIONAL, REQUIRED, FeishuBitable
from ..boards.lark_cli import LarkCLI
from ..boards.schema import INTERNAL, LABELS, VISIBLE
from ..config import config_snapshot, load_config, save_config
from ..models import Key, Model, Task, TaskStatus, WorktreeInfo
from ..wakers.base import wake
from ..wakers.cdp_waker import target
from ..wakers.presets import ModeChange, WakeTest, preset
from ..workspace.git_worktree import git
from ..workspace.launcher import launch
from .diagnostics import diagnostic
from .ide import IDEs
from .lease import writer_lease
from .mcp_server import create_mcp
from .orchestrator import Orchestrator
from .projects import ImportProjects, ProjectSetup, Scan, scan
from .service import Hub
from .setup import Apply, Batch, BoardSetup, Setup, Trial, board_url, source

WEB = Path(__file__).parents[1] / "web"


class Switch(Model):
    enabled: bool


class Edit(Model):
    yaml_text: str
    revision: str = ""


class OpenTree(Model):
    project: Key
    path: str
    ide: str | None = None


class ResetBinding(Model):
    confirmed: bool


class Cleanup(Model):
    project: Key
    session_key: Key


class Review(Model):
    task_id: Key
    approved: bool
    feedback: str = ""
    revision: str = ""


def tree_groups(hub: Hub, items: list[WorktreeInfo]) -> list[dict[str, Any]]:
    pending = set(hub.valid_pending().values())
    active = {
        t.project
        for t in hub.tasks.values()
        if t.status in (TaskStatus.IN_PROGRESS, TaskStatus.IN_REVIEW) or t.task_id in pending
    }
    groups = []
    for name, project in hub.cfg.projects.items():
        rows = [t for t in items if t.project == name]
        if not rows:
            continue
        dirty = sum(t.dirty for t in rows)
        groups.append(
            dict(
                project=name,
                path=str(project.path),
                count=len(rows),
                dirty=dirty,
                active=name in active,
                expanded=bool(dirty or name in active),
            )
        )
    if groups and not any(g["expanded"] for g in groups):
        groups[0]["expanded"] = True
    return groups


def create_app(
    path: Path = Path("dianjiang.yaml"),
    port: int = 8765,
    browser: bool = False,
    board: TaskBoard | None = None,
    cli: LarkCLI | None = None,
    ides: IDEs | None = None,
) -> FastAPI:
    path = path.resolve()
    cfg = load_config(path)
    client = httpx.AsyncClient(timeout=12)
    cli = cli or LarkCLI()
    setup_ides = ides or IDEs(port)
    hub = Hub(
        cfg,
        board or source(cfg.feishu, client, cli, tuple(cfg.agents)),
        path.parent / ".dianjiang" / path.stem,
        setup_ides,
    )
    loop = Orchestrator(hub)
    setup = Setup(path, client, cli, setup_ides, loop, board)
    mcp = create_mcp(hub)
    transport = mcp.streamable_http_app()

    async def open_browser() -> None:
        await asyncio.sleep(0.6)
        await asyncio.to_thread(webbrowser.open, f"http://127.0.0.1:{port}/")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with writer_lease(hub.file.parent):
            async with runtime():
                yield

    @asynccontextmanager
    async def runtime() -> AsyncIterator[None]:
        async with client, mcp.session_manager.run():
            jobs = [asyncio.create_task(loop.run(), name="orchestrator")]
            if browser:
                jobs.append(asyncio.create_task(open_browser()))
            try:
                yield
            finally:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub = hub
    app.state.setup = setup
    app.state.scheduler = loop

    @app.middleware("http")
    async def local_only(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if (
            not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host, re.I)
            or (request.client and request.client.host not in {"127.0.0.1", "::1"})
            or len(request.headers.getlist("host")) != 1
            or len(request.headers.getlist("origin")) > 1
            or (origin is not None and origin != "http://" + host)
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return JSONResponse({"detail": "仅限同源本机访问"}, 403)
        if (
            request.url.path.startswith("/api/")
            and request.method != "GET"
            and (request.headers.get("content-type", "").split(";")[0] != "application/json")
        ):
            return JSONResponse({"detail": "请使用 JSON"}, 415)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def validation_error(
        request: Request, exc: RequestValidationError | ValidationError
    ) -> Response:
        # Validation exceptions may include raw YAML, authorization links or task text.
        first = exc.errors()[0]
        where = ".".join(map(str, first["loc"]))
        return JSONResponse({"detail": f"输入格式有误，请检查 {where}"}, 422)

    @app.exception_handler(ValueError)
    @app.exception_handler(RuntimeError)
    @app.exception_handler(httpx.HTTPError)
    @app.exception_handler(OSError)
    async def error(request: Request, exc: Exception) -> Response:
        return JSONResponse({"detail": diagnostic(exc)}, 400)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(WEB / "index.html")

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        f = hub.cfg.feishu
        return {
            **hub.roster(),
            "wake_settings": {
                n: preset(n, p.wake).model_dump(
                    include={
                        "window",
                        "focus_keys",
                        "new_chat_shortcut",
                        "auto_submit",
                        "input_selector",
                        "input_label",
                        "new_selector",
                        "cdp_window",
                        "port",
                        "process_names",
                    }
                )
                for n, p in hub.cfg.agents.items()
            },
            "os": platform.system(),
            "configured": f.ready,
            "labels": LABELS,
            "initialized": setup.initialized(),
            "mode": f.mode,
            "waiting": sum(t.status == "IN_REVIEW" and not t.reviewer for t in hub.tasks.values()),
            "in_progress": sum(t.status == "IN_PROGRESS" for t in hub.tasks.values()),
            "queued": sum(t.status == "READY" for t in hub.tasks.values()),
            "connected": hub.connected,
            "running": loop.enabled,
            "logs": list(hub.logs)[:100],
            "board_url": board_url(f.app_token, f.table_id, f.board_url)
            if f.ready and f.table_id.startswith("tbl")
            else "",
            "poll_seconds": hub.cfg.poll_seconds,
        }

    @app.post("/api/scheduler")
    async def schedule(data: Switch) -> dict[str, bool]:
        if data.enabled and not (hub.cfg.feishu.ready or board):
            raise ValueError("请先配置飞书并运行体检")
        loop.toggle(data.enabled)
        return {"running": loop.enabled}

    @app.post("/api/sync")
    async def sync() -> dict[str, int]:
        async with hub.lock:
            await hub.sync()
            return {"count": len(hub.tasks)}

    @app.get("/api/tasks")
    async def tasks(explain: bool = False) -> list[Task] | dict[str, Any]:
        rows = list(hub.tasks.values())
        return hub.snapshot(rows) if explain else rows

    @app.post("/api/review")
    async def review(data: Review) -> Task:
        return await hub.review_task(
            data.task_id, "", data.approved, data.feedback, human=True, revision=data.revision
        )

    @app.post("/api/agents/{name}/wake")
    async def change_mode(name: str, data: ModeChange) -> dict[str, str]:
        async with hub.lock:
            setup.save_mode(name, data)
            return {"kind": data.kind}

    @app.post("/api/agents/{name}/dry-run")
    async def dry_run(name: str, data: Switch) -> dict[str, bool]:
        async with hub.lock:
            if name not in hub.cfg.agents:
                raise ValueError("工具不存在")
            cfg = hub.cfg.agents[name].wake
            if not data.enabled and cfg.kind == "dry_run":
                raise ValueError("请先配置真实唤醒方式")
            cfg.dry_run = data.enabled
            hub.active.pop(name, None)
            hub.log("mode", "已启用模拟" if data.enabled else "已启用真实唤醒", agent=name)
            return {"dry_run": data.enabled}

    @app.post("/api/agents/{name}/test")
    async def test_wake(name: str, data: WakeTest | None = None) -> dict[str, str]:
        async with hub.lock:
            if name not in hub.cfg.agents:
                raise ValueError("工具不存在")
            cfg = hub.cfg.agents[name].wake.model_copy(
                update={"auto_submit": bool(data and data.auto_submit)}
            )
            if cfg.kind in ("win_uia", "cdp"):
                cfg = preset(name, cfg)
            if cfg.dry_run or cfg.kind == "dry_run":
                note = "当前为模拟模式，仅记日志不会操作真实窗口。请先切换为 win_uia 或 cdp。"
                hub.log("test", note, agent=name)
                return {"result": "dry_run", "message": note}
            if (
                any(
                    hub.owner(t) == name or (t.exclusive and hub.owner(t))
                    for t in hub.tasks.values()
                )
                or hub.valid_pending()
            ):
                raise ValueError("工具或桌面忙碌，请稍后测试")
            try:
                result = await wake(cfg, "continue", "")
            except Exception as exc:
                reason = (
                    diagnostic(exc)
                    if isinstance(exc, ValueError)
                    else f"唤醒失败（{type(exc).__name__}），请检查 IDE 是否已打开、窗口权限和聊天框快捷键"
                )
                hub.log("error", reason, agent=name)
                raise HTTPException(400, reason) from exc
            hub.active.pop(name, None)
            note = (
                "已填入并回车发送测试暗号"
                if cfg.auto_submit
                else "已填入测试暗号，未回车。请确认聊天框内容后手动清除。"
            )
            hub.log("test", note, agent=name)
            return {"result": result, "message": note}

    @app.get("/api/config")
    async def config() -> dict[str, str]:
        return config_snapshot(path)

    @app.put("/api/config")
    async def configure(data: Edit) -> dict[str, Any]:
        async with hub.lock:
            new = save_config(path, data.yaml_text, data.revision or setup.revision)
            setup.reload(new)
            return {"configured": new.feishu.ready, "revision": setup.revision, "warning": ""}

    @app.get("/api/setup")
    async def setup_info() -> dict[str, Any]:
        return await setup.info()

    @app.post("/api/setup/reset")
    async def reset_binding(data: ResetBinding) -> dict[str, bool]:
        if not data.confirmed:
            raise ValueError("请确认解除本机飞书绑定")
        async with hub.lock:
            setup.reset_board()
            return {"bound": False}

    @app.post("/api/setup/authorize/{operation}")
    async def authorize(operation: str) -> dict[str, str]:
        if operation == "finish":
            await cli.finish_login()
            return {"status": "finished"}
        return {"url": await cli.begin_login(operation)}

    @app.post("/api/setup/board")
    async def setup_board(data: BoardSetup) -> dict[str, Any]:
        async with hub.lock:
            return await setup.provision(data)

    @app.post("/api/setup/scan")
    async def scan_projects(data: Scan) -> dict[str, Any]:
        return await asyncio.to_thread(scan, data)

    @app.post("/api/setup/import")
    async def import_projects(data: ImportProjects) -> dict[str, Any]:
        async with hub.lock:
            return await setup.import_projects(data.projects)

    @app.post("/api/setup/options")
    async def sync_options() -> dict[str, str]:
        async with hub.lock:
            return {"warning": await setup.sync_options()}

    @app.post("/api/setup/install")
    async def install(data: Batch) -> dict[str, Any]:
        async with hub.lock:
            return await setup.install(data)

    @app.post("/api/setup/rollback")
    async def rollback() -> dict[str, Any]:
        async with hub.lock:
            return await setup.undo()

    @app.post("/api/setup/project")
    async def setup_project(data: ProjectSetup) -> dict[str, Any]:
        async with hub.lock:
            return await setup.add_project(data)

    @app.get("/api/setup/ides/{key}/preview")
    async def ide_preview(key: str) -> dict[str, Any]:
        return await asyncio.to_thread(setup.ides.preview, key)

    @app.post("/api/setup/ides/{key}/apply")
    async def ide_apply(key: str, data: Apply) -> dict[str, Any]:
        async with hub.lock:
            return await setup.connect(key, data.revision)

    @app.post("/api/setup/try")
    async def setup_try(data: Trial) -> dict[str, Any]:
        async with hub.lock:
            return await setup.trial(app, data)

    @app.get("/api/worktrees")
    async def trees() -> dict[str, Any]:
        items, errors = [], []
        async with hub.lock:
            for name in hub.cfg.projects:
                try:
                    items.extend(await asyncio.to_thread(hub.trees.list, name))
                except (ValueError, OSError):
                    errors.append(f"{name} 无法读取，请检查 Git 和项目路径")
            groups = tree_groups(hub, items)
            launchers = await asyncio.to_thread(setup.ides.launchers, hub.cfg)
        return {
            "items": items,
            "groups": groups,
            "errors": errors,
            "ides": [{"id": k, "display": label(k)} for k in launchers],
        }

    @app.post("/api/worktrees/open")
    async def open_tree(data: OpenTree) -> dict[str, bool]:
        async with hub.lock:
            folder = Path(data.path)
            if data.project not in hub.cfg.projects or not folder.is_absolute():
                raise ValueError("请从已登记的工作树中选择")
            entries = await asyncio.to_thread(hub.trees.entries, data.project)
            if folder not in entries or not await asyncio.to_thread(folder.is_dir):
                raise ValueError("工作树已移动或不存在，请刷新")
            program = ""
            if data.ide is not None:
                apps = await asyncio.to_thread(setup.ides.launchers, hub.cfg)
                program = apps.get(hub.cfg.agent_key(data.ide), "")
                if not program:
                    raise ValueError("未找到所选 IDE，请刷新")
            try:
                await asyncio.to_thread(launch, program, folder)
            except OSError as exc:
                raise ValueError("无法启动，请检查本机应用路径与访问权限") from exc
            hub.log("open", f"已请求打开 {folder}", agent=data.ide or "")
            return {"opened": True}

    @app.post("/api/worktrees/cleanup")
    async def cleanup(data: Cleanup) -> dict[str, bool]:
        async with hub.lock:
            await hub.sync()
            await hub.cleanup(data.project, data.session_key)
            return {"cleaned": True}

    @app.post("/api/doctor")
    async def doctor() -> list[dict[str, Any]]:
        checks = []

        def check(name: str, ok: bool, detail: str = "") -> None:
            checks.append(dict(name=name, ok=ok, detail=detail))

        check("Git", bool(shutil.which("git")), shutil.which("git") or "未安装")
        async with hub.lock:
            check("配置", True, hub.cfg.node_id)
            for name, p in hub.cfg.projects.items():
                try:
                    await asyncio.to_thread(
                        git, p.path, "rev-parse", "--verify", f"refs/heads/{p.main_branch}"
                    )
                    check(f"项目 {name}", True, str(p.path))
                except (OSError, ValueError):
                    check(f"项目 {name}", False, f"请检查 {p.path} 和分支 {p.main_branch}")
            try:
                if isinstance(hub.board, FeishuBitable):
                    missing = await hub.board.schema(refresh=True)
                else:
                    await hub.sync()
                    missing = set()
                check("飞书连通性", True)
                if isinstance(hub.board, FeishuBitable) and hub.board.conflicts:
                    hub.connected = False
                    check("字段类型", False, ", ".join(hub.board.conflicts))
                if missing & REQUIRED:
                    hub.connected = False
                groups = (
                    (("核心列", set(VISIBLE)), ("协作列", set(INTERNAL)))
                    if hub.cfg.feishu.field_mapping
                    else (("必填列", REQUIRED), ("可选列", OPTIONAL))
                )
                for title, keys in groups:
                    absent = sorted(hub.cfg.feishu.field_mapping.get(k, k) for k in missing & keys)
                    detail = "缺少 " + ", ".join(absent) if absent else "完整"
                    if "claimed_node" in absent:
                        detail += "。只能核对状态，无法确认认领节点"
                    if "retry_count" in absent:
                        detail += "。重试次数只在本机保留"
                    check(title, not absent, detail)
            except Exception as exc:
                hub.connected = False
                check(
                    "飞书连通性",
                    False,
                    diagnostic(exc),
                )
                for title in ("必填列", "可选列"):
                    check(title, False, "连接后核对")
            for name, profile in hub.cfg.agents.items():
                if profile.wake.kind == "cdp":
                    label = f"CDP {name} · {profile.wake.port}"
                    try:
                        await target(profile.wake)
                        check(label, True, "已找到唯一窗口")
                    except Exception:
                        check(label, False, "请检查本机 IDE 调试端口和窗口标题")
            hub.log("doctor", f"体检完成，{sum(not c['ok'] for c in checks)} 项待检查")
        return checks

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    # The SDK owns the exact /mcp route, avoiding /mcp/ redirects for POST clients.
    app.mount("/", transport)
    return app
