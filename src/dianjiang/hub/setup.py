import asyncio
import re
from io import StringIO
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
from fastapi import FastAPI
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from ruamel.yaml import YAML

from ..agents import label
from ..boards.base import TaskBoard
from ..boards.feishu_bitable import FeishuBitable
from ..boards.lark_cli import LarkBoard, LarkCLI
from ..boards.schema import CHINESE, INTERNAL, VISIBLE
from ..config import Config, FeishuConfig, config_snapshot, load_config, save_config
from ..models import Key, Model, Task
from ..wakers.dry_run import wake as simulate
from ..wakers.presets import ModeChange, preset
from ..workspace.git_worktree import git
from .diagnostics import diagnostic
from .ide import IDEs
from .orchestrator import Orchestrator
from .projects import ProjectSetup, inspect_project, workspace


class BoardSetup(Model):
    action: Literal["create", "bind", "repair"]
    mode: Literal["lark_cli", "app_credentials"] = "lark_cli"
    url: str = ""
    replace: bool = False
    layout: Literal["auto", "chinese", "legacy"] = "auto"


class Batch(Model):
    selections: dict[str, str]


class Apply(Model):
    revision: str


class Trial(Model):
    project: Key
    ide: str


def source(
    cfg: FeishuConfig, client: httpx.AsyncClient, cli: LarkCLI, agents: tuple[str, ...] = ()
) -> FeishuBitable:
    board = LarkBoard(cfg, client, cli) if cfg.mode == "lark_cli" else FeishuBitable(cfg, client)
    board.agent_names = agents
    return board


def board_url(token: str, tid: str, link: str = "") -> str:
    if not re.fullmatch(r"[\w-]+", token) or not re.fullmatch(r"tbl[\w-]+", tid):
        raise ValueError("请提供有效的多维表格和数据表标识")
    parsed = urlsplit(link)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not host.endswith(
        (".feishu.cn", ".larksuite.com", ".larkoffice.com")
    ):
        host = "www.feishu.cn"
    view = parse_qs(parsed.query).get("view", [""])[0]
    suffix = "&view=" + view if re.fullmatch(r"vew[\w-]+", view) else ""
    return f"https://{host}/base/{token}?table={tid}" + suffix


class Setup:
    def __init__(
        self,
        path: Path,
        client: httpx.AsyncClient,
        cli: LarkCLI,
        ides: IDEs,
        loop: Orchestrator,
        override: TaskBoard | None,
    ) -> None:
        self.path, self.client, self.cli, self.ides = path, client, cli, ides
        self.revision = config_snapshot(path)["revision"]
        self.loop, self.hub, self.override = loop, loop.hub, override

    def reload(self, cfg: Config) -> None:
        h = self.hub
        self.revision = config_snapshot(self.path)["revision"]
        self.loop.toggle(False)
        h.configure(
            cfg, self.override or source(cfg.feishu, self.client, self.cli, tuple(cfg.agents))
        )
        if h.needs_save:
            h.persist()
        h.log("config", "配置已保存并加载，请重新体检")

    def save_mode(self, name: str, data: ModeChange) -> None:
        hub = self.hub
        if name not in hub.cfg.agents:
            raise ValueError("工具不存在")
        codec = YAML()
        codec.preserve_quotes = True
        raw = codec.load(config_snapshot(self.path, self.revision)["yaml_text"])
        agent = raw["agents"][name]
        current = hub.cfg.agents[name].wake
        wake = preset(name, current)
        changes = data.model_dump(exclude_none=True)
        if data.kind == "mac_applescript":
            changes.setdefault("window", current.window or label(name))
        changes["dry_run"] = data.kind == "dry_run"
        stored = agent.setdefault("wake", {})
        for k, v in wake.model_dump(exclude_unset=True).items():
            if k not in stored or (
                k == "window" and current.kind == "cdp" and not current.cdp_window
            ):
                stored[k] = v
        stored.update(changes)
        if hasattr(stored, "fa"):
            stored.fa.set_block_style()
        buf = StringIO()
        codec.dump(raw, buf)
        cfg = save_config(self.path, buf.getvalue(), self.revision)
        self.revision = config_snapshot(self.path)["revision"]
        hub.set_wake(name, cfg.agents[name].wake)

    def merge(self, remove: tuple[str, ...] = (), **parts: dict[str, Any]) -> None:
        codec = YAML()
        codec.preserve_quotes = True
        raw = codec.load(config_snapshot(self.path, self.revision)["yaml_text"])
        # Flow-style mappings may leave URLs containing '?' ambiguous for PyYAML.
        raw.fa.set_block_style()
        for name in remove:
            if raw.get("agents", {}).get(name) == {"wake": {"kind": "dry_run"}}:
                del raw["agents"][name]
        for key, values in parts.items():
            section = raw.setdefault(key, {})
            if hasattr(section, "fa"):
                section.fa.set_block_style()
            section.update(values)
        buf = StringIO()
        codec.dump(raw, buf)
        self.reload(save_config(self.path, buf.getvalue(), self.revision))

    def initialized(self) -> bool:
        cfg = self.hub.cfg
        return bool(
            cfg.feishu.ready
            and cfg.projects
            and cfg.agents
            and (
                set(self.hub.local.get("installed", [])) & cfg.agents.keys()
                or self.hub.local.get("setup", {}).get("agent") in cfg.agents
            )
        )

    async def info(self) -> dict[str, Any]:
        cli, ides = await asyncio.gather(self.cli.inspect(), asyncio.to_thread(self.ides.scan))
        cfg = self.hub.cfg
        for item in ides:
            item["agent"] = cfg.agent_key(item["name"])
        disk = load_config(self.path).feishu
        projects = [
            {"name": k, "path": str(p.path), "branch": p.main_branch}
            for k, p in cfg.projects.items()
            if (p.path / ".git").exists()
        ]
        return dict(
            cli=cli,
            ides=ides,
            agents=list(cfg.agents),
            projects=projects,
            mode=cfg.feishu.mode,
            credentials=bool(disk.app_id.strip() and disk.app_secret.strip()),
            bound=cfg.feishu.ready,
            initialized=self.initialized(),
            visible=[CHINESE[k] for k in VISIBLE],
            internal=[CHINESE[k] for k in INTERNAL],
            root=str(workspace(self.path)),
            chinese=bool(cfg.feishu.field_mapping),
            rollback=bool(self.hub.local.get("rollback")),
            backups=[
                i["backup"]
                for i in self.hub.local.get("rollback", {}).get("changes", [])
                if i["backup"]
            ],
            last=self.hub.local.get("trial"),
            endpoint=self.ides.url,
        )

    def reset_board(self) -> None:
        self.merge(feishu={"app_token": "", "table_id": "", "board_url": ""})
        self.hub.log("setup", "已解除本机绑定，飞书原表保持不变")

    async def provision(self, req: BoardSetup) -> dict[str, Any]:
        config_snapshot(self.path, self.revision)
        current = load_config(self.path).feishu
        cfg = current.model_copy(update={"mode": req.mode})
        if req.action == "repair" and (not current.ready or current.mode != req.mode):
            raise ValueError("请先绑定目标表格")
        if req.action == "create" and current.ready and not req.replace:
            raise ValueError("本机已有绑定，为防止重复创建，请使用补齐字段或绑定其他表")
        if req.mode == "lark_cli":
            auth = await self.cli.inspect()
            operation = "wiki" if req.action == "bind" and "/wiki/" in req.url else req.action
            if not auth["verified"] or auth["missing"][operation]:
                raise ValueError("请先在第一步完成飞书授权。" + auth["commands"][operation])
        elif not cfg.app_id or not cfg.app_secret:
            raise ValueError("应用模式需要 FEISHU_APP_ID 和 FEISHU_APP_SECRET，请配置后重试")
        link = cfg.board_url
        if req.action == "create":
            cfg.field_mapping = CHINESE.copy()
            new = source(cfg, self.client, self.cli)
            new.choices = self.choices()
            cfg.app_token, cfg.table_id, link = await new.create_board()
        elif req.action == "bind":
            url = urlsplit(req.url.strip())
            if url.scheme != "https" or not (url.hostname or "").endswith(
                (".feishu.cn", ".larkoffice.com", ".larksuite.com")
            ):
                raise ValueError("请粘贴飞书数据表的 HTTPS 链接")
            if req.mode == "lark_cli":
                coords = await self.cli.base("url-resolve", "--url", req.url.strip())
                if coords.get("block_type", "table") != "table":
                    raise ValueError("所选链接不是数据表，请在飞书中选中任务表后复制")
                cfg.app_token = coords.get("base_token", "")
                cfg.table_id = coords.get("table_id", "")
            else:
                cfg.app_token = url.path.split("/base/")[-1] if "/base/" in url.path else ""
                cfg.table_id = parse_qs(url.query).get("table", [""])[0]
            link = req.url
        cfg.board_url = board_url(cfg.app_token, cfg.table_id, link)
        board = source(cfg, self.client, self.cli)
        board.choices = self.choices()
        if req.action == "bind":
            entries = await board.pages("/fields")
            names = {e["field_name"] for e in entries}
            mapped = current.field_mapping or CHINESE
            chinese = req.layout == "chinese" or (
                req.layout == "auto"
                and bool(names & set(mapped.values()))
                and not {"task_id", "title"} & names
            )
            cfg.field_mapping = mapped.copy() if chinese else {}
            await board.schema(refresh=True)
            if board.conflicts:
                raise ValueError("已有字段类型或选项不兼容，未改动：" + ", ".join(board.conflicts))

        # Persist the destination first so a partial field write can resume safely.
        def save_board() -> None:
            self.merge(
                feishu=cfg.model_dump(
                    include={"mode", "app_token", "table_id", "board_url", "field_mapping"}
                )
            )

        save_board()
        try:
            if req.action == "repair":
                await board.complete_status()
            added = await board.repair()
        except Exception:
            self.hub.log("error", "目标已记录，字段未全部确认，请重新补齐")
            raise
        warnings = []
        if cfg.field_mapping:
            if req.action != "bind":
                try:
                    view = await board.focus_views()
                    cfg.board_url = cfg.board_url.split("&view=")[0] + "&view=" + view
                    save_board()
                except (
                    ValueError,
                    RuntimeError,
                    OSError,
                    httpx.HTTPError,
                    KeyError,
                    TypeError,
                ) as exc:
                    warnings.append(
                        "看板已绑定，视图设置未完成。前 8 列为日常字段，请重试补齐视图。"
                        + diagnostic(exc)
                    )
            if msg := await self.sync_options():
                warnings.append(msg)
        count = len(board.order)
        self.hub.log("setup", f"已回读 {count} 列，本轮补齐 {len(added)} 列")
        return dict(board_url=cfg.board_url, added=added, verified=count, warnings=warnings)

    def choices(self) -> dict[str, list[str]]:
        return {
            "project": list(self.hub.cfg.projects),
            "assignee": list(dict.fromkeys(label(n) for n in self.hub.cfg.agents)),
        }

    async def sync_options(self) -> str:
        b = self.hub.board
        if isinstance(b, FeishuBitable) and b.cfg.ready:
            b.choices = self.choices()
            try:
                await b.sync_choices()
            except (ValueError, RuntimeError, httpx.HTTPError, OSError, KeyError) as exc:
                msg = f"本机配置已保存，飞书选项待重试。{diagnostic(exc)}"
                self.hub.log("error", msg)
                return msg
        return ""

    async def import_projects(self, items: list[ProjectSetup]) -> dict[str, Any]:
        projects = self.hub.cfg.projects
        existing = {p.path: k for k, p in projects.items()}
        added: dict[str, Any] = {}
        results = []
        for req in items:
            meta = await asyncio.to_thread(inspect_project, req.path)
            root = Path(meta["path"])
            name = req.name or meta["name"]
            if root in existing:
                name = existing[root]
                if name in projects:
                    meta["branch"] = projects[name].main_branch
            else:
                if req.name and (name in projects or name in added):
                    raise ValueError("项目代号已占用，请换一个代号")
                i = 1
                while name in projects or name in added:
                    i += 1
                    name = meta["name"][:89] + "-" + str(i)
                existing[root] = name
                added[name] = dict(
                    path=str(root),
                    main_branch=meta["branch"],
                    worktree_root=str(root.parent / ".dianjiang-worktrees" / name),
                )
                if meta["web"]:
                    added[name]["port_pool"] = [3100, 3199]
            results.append({**meta, "name": name})
        if added:
            self.merge(projects=added)
        return dict(projects=results, added=len(added), warning=await self.sync_options())

    async def add_project(self, req: ProjectSetup) -> dict[str, Any]:
        data = await self.import_projects([req])
        return {**data["projects"][0], "warning": data["warning"]}

    async def install(self, req: Batch) -> dict[str, Any]:
        h = self.hub
        config_snapshot(self.path, self.revision)
        result = await asyncio.to_thread(self.ides.install, req.selections)
        result["names"] = [h.cfg.agent_key(name) for name in result["names"]]
        new = {n: {"wake": {"kind": "dry_run"}} for n in result["names"] if n not in h.cfg.agents}
        previous = h.local.get("installed", [])
        try:
            if new:
                self.merge(agents=new)
            if result["changes"] or new:
                h.local["rollback"] = dict(
                    changes=result["changes"], added=list(new), previous=previous
                )
            installed = sorted(set(previous) | set(result["names"]))
            if result["changes"] or new or installed != previous:
                h.local["installed"] = installed
                h.persist()
        except Exception:
            await asyncio.to_thread(self.ides.rollback, result["changes"])
            raise
        result["unchanged"] = [label(n) for n in result["unchanged"]]
        h.log(
            "setup",
            ("已接入（无变更）" if not result["changes"] else "已接入 MCP 和技能")
            + " · "
            + ", ".join(map(label, result["names"])),
        )
        return {**result, "warning": await self.sync_options()}

    async def undo(self) -> dict[str, Any]:
        h = self.hub
        last = h.local.get("rollback")
        if not last:
            raise ValueError("没有可以回滚的接入记录")
        config_snapshot(self.path, self.revision)
        await asyncio.to_thread(self.ides.rollback, last["changes"])
        self.merge(remove=tuple(last["added"]))
        h.local["installed"] = last["previous"]
        h.local.pop("rollback")
        h.persist()
        h.log("setup", "已回滚最近一次 IDE 批量接入")
        return dict(restored=len(last["changes"]))

    async def connect(self, key: str, revision: str) -> dict[str, Any]:
        config_snapshot(self.path, self.revision)
        result = await asyncio.to_thread(self.ides.apply, key, revision)
        name = self.hub.cfg.agent_key(result["name"])
        if name not in self.hub.cfg.agents:
            self.merge(agents={name: {"wake": {"kind": "dry_run"}}})
        self.hub.log("setup", "MCP 配置已回读，重新加载客户端后生效", agent=name)
        return {**result, "warning": await self.sync_options()}

    async def trial(self, app: FastAPI, req: Trial) -> dict[str, Any]:
        run = "try-" + uuid4().hex[:10]
        h = self.hub
        report: dict[str, Any] = {"id": run, "steps": [], "ok": False}

        def record(why: str, ok: bool = True) -> None:
            report["steps"].append({"ok": ok, "why": why})
            h.log("trial" if ok else "error", f"{run} · {why}")

        try:
            if not h.cfg.feishu.ready:
                raise ValueError("请先创建或绑定看板")
            if isinstance(h.board, FeishuBitable):
                missing = await h.board.schema(refresh=True)
                if missing:
                    raise ValueError("请先补齐字段：" + ", ".join(sorted(missing)))
            await h.sync()
            record(f"飞书已同步 {len(h.tasks)} 条任务")
            if req.project not in h.cfg.projects:
                raise ValueError("请添加本机项目")
            p = h.cfg.projects[req.project]
            await asyncio.to_thread(
                git, p.path, "rev-parse", "--verify", "refs/heads/" + p.main_branch
            )
            record(f"Git 项目 {req.project} · {p.main_branch}")
            meta = await asyncio.to_thread(self.ides.preview, req.ide)
            agent = h.cfg.agent_key(meta["name"])
            if not meta["connected"] or agent not in h.cfg.agents:
                raise ValueError("请先接入一个 IDE")
            record(f"{label(agent)} 的配置地址正确")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
                async with (
                    streamable_http_client(self.ides.url, http_client=client) as (read, write, _),
                    ClientSession(read, write) as session,
                ):
                    await session.initialize()
                    tools = await session.list_tools()
                    r = await session.call_tool("get_roster", {})
                    if len(tools.tools) != 6 or agent not in (r.structuredContent or {}).get(
                        "agents", {}
                    ):
                        raise ValueError("未找到六个 MCP 工具或目标工位")
            record("本机 MCP 握手成功，六个工具和工位已核对")
            task = Task(task_id=run, project=req.project, title="接入试跑", assignee=agent)
            if reason := h.reason(task):
                raise ValueError(reason[1])
            profile = h.cfg.agents[agent]
            if profile.open_worktree_on_wake and (
                profile.launch_command
                or agent in await asyncio.to_thread(self.ides.launchers, h.cfg)
            ):
                record(
                    f"Dry-Run · 将用 {label(agent)} 打开 {h.trees.location(task.project, task.session)}"
                )
            result = await simulate(
                h.cfg.agents[agent].wake.model_copy(update={"dry_run": True}), "new", task.session
            )
            if result != "dry_run":
                raise ValueError("模拟唤醒未确认")
            record("调度检查与模拟唤醒完成，未写任务、未操作窗口")
            report["ok"] = True
            h.local["setup"] = dict(
                project=req.project,
                agent=agent,
                table=h.cfg.feishu.table_id,
                mode=h.cfg.feishu.mode,
                url=self.ides.url,
            )
        except Exception as exc:
            record(diagnostic(exc), False)
        h.local["trial"] = report
        h.persist()
        return report
