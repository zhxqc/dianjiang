"""Use the installed CLI's user identity. Never read its credential store."""

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from ..config import FeishuConfig
from .feishu_bitable import FeishuBitable
from .schema import KINDS

DAILY = ("base:field:read", "base:record:read", "base:record:create", "base:record:update")
CREATE = (
    "base:view:read",
    "base:view:write_only",
    "base:field:update",
    "base:app:create",
    "base:table:read",
    "base:table:create",
    "base:table:update",
    "base:table:delete",
)
BIND = ("base:block:read", "base:field:create")
SCOPES = {
    "daily": DAILY,
    "options": DAILY + ("base:field:update",),
    "views": DAILY + ("base:view:read", "base:view:write_only"),
    "create": DAILY + CREATE,
    "bind": DAILY + BIND,
    "wiki": DAILY + BIND + ("wiki:node:retrieve",),
    "repair": DAILY + ("base:field:create",),
}


def executable() -> str | None:
    for name in ("lark-cli", "lark", "feishu"):
        match = shutil.which(name)
        if not match:
            continue
        path = Path(match)
        if os.name == "nt" and path.suffix.lower() != ".exe":
            # The official npm wrapper forwards through cmd.exe. Use the native
            # binary so quotes and shell metacharacters in task data stay data.
            path = path.parent / "node_modules" / "@larksuite" / "cli" / "bin" / "lark-cli.exe"
        if path.is_file():
            return str(path)
    return None


def invoke(program: str, args: list[str], timeout: float = 45) -> str:
    try:
        p = subprocess.run(
            [program, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={
                **os.environ,
                "LARKSUITE_CLI_NO_UPDATE_NOTIFIER": "1",
                "LARKSUITE_CLI_NO_SKILLS_NOTIFIER": "1",
            },
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("飞书 CLI 调用失败或超时，请检查网络。写操作请先核实结果再重试") from exc
    if args == ["--version"] and p.returncode == 0:
        return p.stdout.strip()
    for raw in [p.stderr, p.stdout] if p.returncode else [p.stdout, p.stderr]:
        try:
            body = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(body, dict):
            continue
        if p.returncode or body.get("ok") is False or body.get("error"):
            err = body.get("error") or {}
            if not isinstance(err, dict):
                err = {}
            scopes = [
                s
                for s in err.get("missing_scopes", [])
                if isinstance(s, str) and re.fullmatch(r"[\w:]+", s)
            ]
            if scopes:
                raise ValueError(
                    '飞书缺少权限，按需授权 lark-cli auth login --scope "' + " ".join(scopes) + '"'
                )
            if err.get("type") in ("authentication", "authorization"):
                raise ValueError("飞书未授权，请在接入向导重新检测用户登录和表格访问权限")
            code = err.get("code")
            if code == 91403:
                raise ValueError("当前用户无权访问此表，请检查表格分享权限")
            action = args[1] if len(args) > 1 else "version"
            safe_code = code if isinstance(code, int) else p.returncode
            raise ValueError(f"飞书 CLI {action} 失败（{safe_code}），请检查目标、权限与字段类型")
        return raw
    raise ValueError("飞书 CLI 未返回有效 JSON，请核对版本、登录及网络状态")


class LarkCLI:
    def __init__(self, program: str | None = None) -> None:
        self.program = program or executable()
        self._pending_code = ""

    async def run(self, *args: str, limit: float = 45) -> dict[str, Any]:
        if not self.program:
            raise ValueError("未找到 lark-cli，请安装官方 CLI 或选择应用凭证")
        raw = await asyncio.to_thread(invoke, self.program, list(args), limit)
        return json.loads(raw)

    async def begin_login(self, operation: str) -> str:
        if operation not in SCOPES:
            raise ValueError("未知授权范围")
        auth = await self.inspect()
        missing = auth["missing"][operation]
        if not missing:
            raise ValueError("当前权限已满足，请重新检测")
        resp = await self.run("auth", "login", "--scope", " ".join(missing), "--no-wait", "--json")
        data = resp.get("data", resp)
        url = data.get("verification_url") or data.get("verification_uri_complete") or ""
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not (parsed.hostname or "").endswith(
                (".feishu.cn", ".larksuite.com", ".larkoffice.com")
            )
            or not data.get("device_code")
        ):
            raise ValueError("未取得飞书授权链接，请复制命令在终端完成授权")
        self._pending_code = data["device_code"]
        return url

    async def finish_login(self) -> None:
        code, self._pending_code = self._pending_code, ""
        if not code or not self.program:
            raise ValueError("请先发起新的浏览器授权")
        proc = await asyncio.create_subprocess_exec(
            self.program,
            "auth",
            "login",
            "--device-code",
            code,
            "--json",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            async with asyncio.timeout(180):
                if await proc.wait():
                    raise ValueError("授权未完成，请重新检测或用复制的命令登录")
        except TimeoutError as exc:
            raise ValueError("授权超时，请重新授权") from exc
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def base(self, action: str, *args: str) -> dict[str, Any]:
        result = await self.run("base", "+" + action, *args, "--as", "user", "--format", "json")
        if result.get("identity") not in (None, "user") or not isinstance(result.get("data"), dict):
            raise ValueError("飞书 CLI 身份或结果异常，已停止")
        return result["data"]

    async def inspect(self) -> dict[str, Any]:
        version = error = ""
        info: dict[str, Any] = {}
        if self.program:
            try:
                version = await asyncio.to_thread(invoke, self.program, ["--version"], 8)
                if "lark-cli" not in version.lower():
                    raise ValueError("请安装官方 lark-cli")
                info = await self.run("auth", "status", "--json", "--verify", limit=18)
            except ValueError as exc:
                error = str(exc)
        user = info.get("identities", {}).get("user") or {}
        logged = bool(
            user
            and user.get("verified", info.get("verified") and info.get("identity") == "user")
            and user.get("status") not in ("missing", "expired", "invalid")
            and user.get("available", True)
        )
        raw = user.get("scope") or []
        scopes = set(re.split(r"[\s,]+", raw) if isinstance(raw, str) else raw) if logged else set()
        missing = {k: [s for s in needed if s not in scopes] for k, needed in SCOPES.items()}
        return dict(
            installed=bool(self.program),
            version=version,
            verified=logged,
            status=user.get("tokenStatus") or user.get("status", "missing"),
            error=error,
            missing=missing,
            commands={
                k: 'lark-cli auth login --scope "' + " ".join(v) + '"' if v else ""
                for k, v in missing.items()
            },
        )


def records(data: dict[str, Any]) -> list[dict[str, Any]]:
    if "items" in data:
        items = data["items"]
        if not isinstance(items, list) or any(
            not isinstance(item, dict)
            or not item.get("record_id")
            or not isinstance(item.get("fields"), dict)
            for item in items
        ):
            raise ValueError("飞书记录不完整，已停止同步")
        return items
    fields, ids, rows = data.get("fields"), data.get("record_id_list"), data.get("data")
    if ids == [] and not rows:
        return []
    if not all(isinstance(x, list) for x in (fields, ids, rows)) or len(ids) != len(rows):
        raise ValueError("飞书记录矩阵不完整，已停止同步")
    if len(set(fields)) != len(fields):
        raise ValueError("飞书记录字段重复，已停止同步")
    if any(not isinstance(row, list) or len(row) != len(fields) for row in rows):
        raise ValueError("飞书记录矩阵不完整，已停止同步")
    return [
        {"record_id": rid, "fields": dict(zip(fields, row, strict=True))}
        for rid, row in zip(ids, rows, strict=True)
    ]


class LarkBoard(FeishuBitable):
    """Normalize v3 shortcut output before using the shared task and claim logic."""

    def __init__(self, cfg: FeishuConfig, client: httpx.AsyncClient, cli: LarkCLI) -> None:
        super().__init__(cfg, client)
        self.cli = cli

    @property
    def target_args(self) -> list[str]:
        if not self.cfg.ready:
            raise ValueError("请先创建或绑定飞书多维表格")
        return ["--base-token", self.cfg.app_token, "--table-id", self.cfg.table_id]

    async def pages(self, suffix: str) -> list[dict[str, Any]]:
        items = []
        seen: set[str] = set()
        while True:
            fields = suffix == "/fields"
            data = await self.cli.base(
                "field-list" if fields else "record-list",
                *self.target_args,
                "--limit",
                "100",
                "--offset",
                str(len(items)),
            )
            if fields:
                page = [
                    {
                        "field_name": f["name"],
                        "field_id": f.get("id", f["name"]),
                        "dynamic": bool(f.get("dynamic_options_source")),
                        "raw": f,
                        "type": KINDS.get(f["type"], -1) if not f.get("multiple") else -1,
                        "property": {"options": f.get("options", [])},
                    }
                    for f in data["fields"]
                ]
            else:
                page = records(data)
            for item in page:
                key = item["field_id" if fields else "record_id"]
                if key in seen:
                    raise ValueError("飞书分页返回重复记录，请重新同步")
                seen.add(key)
            items.extend(page)
            if not data.get("has_more") and len(items) >= int(data.get("total") or 0):
                return items
            if not page:
                raise ValueError("飞书分页未返回完整数据")

    async def request(
        self,
        method: str,
        suffix: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        rid = unquote(suffix.removeprefix("/records/")) if suffix.startswith("/records/") else ""
        target = self.target_args + (["--record-id", rid] if rid else [])
        if method == "GET" and rid:
            rows = records(await self.cli.base("record-get", *target))
            if len(rows) != 1 or rows[0]["record_id"] != rid:
                raise ValueError("飞书回读记录不匹配")
            return {"record": rows[0]}
        if method == "POST" and suffix == "/fields" and json:
            return await self.cli.base("field-create", *target, "--json", dumps(json))
        if json and ((method == "PUT" and rid) or (method == "POST" and suffix == "/records")):
            data = await self.cli.base("record-upsert", *target, "--json", dumps(json["fields"]))
            if not rid:
                row = data.get("record", {})
                new_id = row.get("record_id") or row.get("id")
                if not new_id:
                    raise ValueError("飞书未返回新记录 ID，请先同步核实")
                return await self.request("GET", "/records/" + new_id)
            return data
        raise ValueError("不支持的飞书操作")

    async def view_call(
        self, action: str, view_id: str = "", body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        args = self.target_args
        if view_id:
            args += ["--view-id", view_id]
        if body:
            args += ["--json", dumps(body)]
        return await self.cli.base("view-" + action, *args)

    async def append_options(self, entry: dict[str, Any], extra: list[str]) -> None:
        raw = entry["raw"]
        body = {
            k: raw[k]
            for k in ("name", "type", "multiple", "default_value", "description")
            if k in raw
        }
        body["options"] = [
            *raw.get("options", []),
            *(
                {"name": n, "hue": "Gray", "lightness": "Light"}
                if raw["name"] == self.name("status")
                else {"name": n}
                for n in extra
            ),
        ]
        await self.cli.base(
            "field-update",
            *self.target_args,
            "--field-id",
            entry["field_id"],
            "--json",
            dumps(body),
            "--yes",
        )

    async def create_board(self) -> tuple[str, str, str]:
        schema = [self.definition(k, True) for k in self.order]
        data = await self.cli.base(
            "base-create", "--name", "点将台", "--table-name", "任务", "--fields", dumps(schema)
        )
        base, table = data.get("base", {}), data.get("table", {})
        token = base.get("base_token") or base.get("app_token")
        tid = table.get("id") or table.get("table_id")
        if not token or not tid:
            raise ValueError("新表返回缺少标识，请从飞书复制新表链接绑定，勿重复创建")
        return token, tid, base.get("url", "")


def dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
