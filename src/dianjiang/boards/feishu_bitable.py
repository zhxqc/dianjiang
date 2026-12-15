import asyncio
import re
from time import monotonic
from typing import Any
from urllib.parse import quote

import httpx

from ..agents import label, resolve
from ..config import FeishuConfig
from ..models import Task, TaskStatus
from .schema import LABELS, LEGACY, ORDER, VIEWS, compact_values, expand_values, field

REQUIRED = {
    "task_id",
    "project",
    "title",
    "description",
    "assignee",
    "status",
    "result_summary",
    "review_feedback",
}
OPTIONAL = Task.model_fields.keys() - REQUIRED - {"record_id"}


def as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "".join(as_text(v.get("text")) if isinstance(v, dict) else as_text(v) for v in value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class FeishuBitable:
    def __init__(self, cfg: FeishuConfig, client: httpx.AsyncClient) -> None:
        self.cfg = cfg
        self.agent_names: tuple[str, ...] = ()
        self.client = client
        self.base = "https://open.feishu.cn/open-apis"
        self.table = f"/bitable/v1/apps/{quote(cfg.app_token, safe='')}/tables/{quote(cfg.table_id, safe='')}"
        self.token = ""
        self.expires = 0.0
        self.auth_lock = asyncio.Lock()
        self.columns: dict[str, int] | None = None
        self.conflicts: list[str] = []
        self.choices: dict[str, list[str]] = {}
        self.entries: list[dict[str, Any]] = []

    @property
    def order(self) -> tuple[str, ...]:
        return ORDER if self.cfg.field_mapping else LEGACY

    def definition(self, key: str, cli: bool) -> dict[str, Any]:
        return field(self.cfg, key, cli=cli, choices=self.choices.get(key))

    async def view_call(
        self, action: str, view_id: str = "", body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        url = self.base + f"/base/v3/bases/{self.cfg.app_token}/tables/{self.cfg.table_id}/views"
        if view_id:
            url += f"/{quote(view_id, safe='')}/visible_fields"
        resp = await self.client.request(
            {"list": "GET", "create": "POST", "set-visible-fields": "PUT"}[action],
            url,
            headers={"Authorization": f"Bearer {await self.auth()}"},
            json=body,
        )
        return self.checked(resp).get("data") or {}

    async def focus_views(self) -> str:
        fields = {f["field_name"]: f["field_id"] for f in self.entries}

        async def lookup() -> dict[str, str]:
            data = await self.view_call("list")
            return {v["name"]: v["id"] for v in data.get("views", data.get("items", []))}

        views = await lookup()
        for title, keys in VIEWS.items():
            if title not in views:
                await self.view_call("create", body={"name": title, "type": "grid"})
                views = await lookup()
            if not views.get(title):
                raise ValueError("视图未回读，请稍后重试")
            await self.view_call(
                "set-visible-fields",
                views[title],
                {"visible_fields": [fields[self.name(k)] for k in keys]},
            )
        return views[next(iter(VIEWS))]

    async def append_options(self, entry: dict[str, Any], extra: list[str]) -> None:
        definition = {key: entry[key] for key in ("field_name", "type", "property")}
        definition["property"] = {
            **definition["property"],
            "options": [*definition["property"].get("options", []), *({"name": n} for n in extra)],
        }
        await self.request("PUT", "/fields/" + quote(entry["field_id"], safe=""), json=definition)

    async def sync_choices(self) -> None:
        if not any(self.choices.values()):
            return
        await self.schema(refresh=True)
        for key, options in self.choices.items():
            if not options:
                continue
            row = next((r for r in self.entries if r["field_name"] == self.name(key)), None)
            if not self.cfg.field_mapping and (not row or row["type"] != 3):
                # Earlier boards usually stored both values as plain text.
                continue
            if not row or row["type"] != 3 or row.get("dynamic"):
                raise ValueError(f"{self.name(key)} 不是静态单选，未覆盖")
            existing = {o["name"] for o in (row.get("property") or {}).get("options", [])}
            if extra := [n for n in options if n not in existing]:
                await self.append_options(row, extra)
                await self.schema(refresh=True)
                updated = next(r for r in self.entries if r["field_name"] == self.name(key))
                if (existing | set(extra)) - {o["name"] for o in updated["property"]["options"]}:
                    raise ValueError(f"{self.name(key)} 选项回读未通过")

    async def auth(self) -> str:
        if not (self.cfg.app_id and self.cfg.app_secret):
            raise ValueError("请先填写飞书配置并运行体检")
        async with self.auth_lock:
            if monotonic() >= self.expires:
                resp = await self.client.post(
                    self.base + "/auth/v3/tenant_access_token/internal",
                    json={"app_id": self.cfg.app_id, "app_secret": self.cfg.app_secret},
                )
                data = self.checked(resp)
                self.token = data["tenant_access_token"]
                self.expires = monotonic() + max(0, data.get("expire", 7200) - 60)
            return self.token

    @staticmethod
    def checked(resp: httpx.Response) -> dict[str, Any]:
        if not resp.is_success:
            raise RuntimeError(f"飞书 HTTP {resp.status_code}")
        body = resp.json()
        if body.get("code") != 0:
            raise RuntimeError(f"飞书错误 {body.get('code')}，请检查凭据、表权限和字段类型")
        return body

    async def request(
        self,
        method: str,
        suffix: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = await self.auth()
        resp = await self.client.request(
            method,
            self.base + self.table + suffix,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            json=json,
        )
        if resp.status_code == 401 or (
            resp.is_success and resp.json().get("code") in (99991663, 99991664)
        ):
            self.expires = 0
        return self.checked(resp)["data"]

    async def create_board(self) -> tuple[str, str, str]:
        headers = {"Authorization": f"Bearer {await self.auth()}"}
        url = self.base + "/bitable/v1/apps"
        response = await self.client.post(url, headers=headers, json={"name": "点将台"})
        app = self.checked(response)["data"]["app"]
        token = app["app_token"]
        link = app.get("url") or "https://www.feishu.cn/base/" + token
        try:
            table = await self.client.post(
                f"{url}/{quote(token, safe='')}/tables",
                headers=headers,
                json={
                    "table": {
                        "name": "任务",
                        "fields": [self.definition(k, False) for k in self.order],
                    }
                },
            )
            tid = self.checked(table)["data"]["table_id"]
        except (ValueError, RuntimeError, KeyError, httpx.HTTPError) as exc:
            raise ValueError(
                f"多维表格已创建，任务表未确认。请检查 {link} 后绑定补列，勿重复创建"
            ) from exc
        return token, tid, link

    async def complete_status(self) -> None:
        """Only extend a known six-state workflow on explicit repair."""
        await self.schema(refresh=True)
        row = next((r for r in self.entries if r["field_name"] == self.name("status")), None)
        if not row or row["type"] != 3 or row.get("dynamic"):
            return
        existing = {o["name"] for o in (row.get("property") or {}).get("options", [])}
        expected = set(LABELS.values()) if self.cfg.field_mapping else set(TaskStatus)
        todo = LABELS[TaskStatus.TODO] if self.cfg.field_mapping else TaskStatus.TODO.value
        if expected - existing == {todo}:
            await self.append_options(row, [todo])
            await self.schema(refresh=True)
            updated = next(r for r in self.entries if r["field_name"] == self.name("status"))
            if (existing | {todo}) - {o["name"] for o in updated["property"]["options"]}:
                raise ValueError("状态选项回读未通过")

    async def repair(self) -> list[str]:
        missing = await self.schema(refresh=True)
        if self.conflicts:
            raise ValueError("保留已有列，类型或选项冲突：" + ", ".join(self.conflicts))
        created = []
        for key in self.order:
            if key in missing:
                await self.request(
                    "POST", "/fields", json=self.definition(key, self.cfg.mode == "lark_cli")
                )
                created.append(self.name(key))
        remaining = await self.schema(refresh=True)
        if remaining or self.conflicts:
            raise ValueError(
                "回读未通过，请检查并重新补齐：" + ", ".join(sorted(remaining) + self.conflicts)
            )
        return created

    async def pages(self, suffix: str) -> list[dict[str, Any]]:
        params = {"page_size": "100"}
        items = []
        cursors: set[str] = set()
        while True:
            data = await self.request("GET", suffix, params=params)
            page = data.get("items")
            total = data.get("total")
            more = data.get("has_more", False)
            if page is None and total == 0 and not more and not items:
                return []
            if not isinstance(page, list) or not isinstance(more, bool):
                raise ValueError("飞书分页不完整，已停止同步")
            items.extend(page)
            if not more:
                if total is not None and total != len(items):
                    raise ValueError("飞书分页总数不符，请重新同步")
                return items
            token = data.get("page_token")
            if not page or not isinstance(token, str) or not token or token in cursors:
                raise ValueError("飞书分页重复或不完整，已停止同步")
            cursors.add(token)
            params["page_token"] = token

    def name(self, key: str) -> str:
        return (self.cfg.field_mapping or self.cfg.fields).get(key, key)

    async def schema(self, refresh: bool = False) -> set[str]:
        if self.columns is None or refresh:
            if not self.cfg.app_token or not self.cfg.table_id:
                raise ValueError("请先创建或绑定飞书表格")
            entries = await self.pages("/fields")
            self.entries = entries
            fields = {f["field_name"]: f["type"] for f in entries}
            if len(fields) != len(entries):
                raise ValueError("飞书字段名重复，已停止同步")
            self.conflicts = []
            for key in self.order:
                name = self.name(key)
                kind = fields.get(name)
                if kind is None:
                    continue
                supported = {self.definition(key, False)["type"]}
                if not self.cfg.field_mapping:
                    supported.add(1)
                    if key in ("project", "assignee"):
                        supported.add(3)
                if kind not in supported:
                    self.conflicts.append(name)
                elif key == "status" and kind == 3:
                    row = next(f for f in entries if f["field_name"] == name)
                    options = (row.get("property") or {}).get("options") or []
                    expected = (
                        set(LABELS.values())
                        if self.cfg.field_mapping
                        else set(TaskStatus) - {TaskStatus.TODO}
                    )
                    if expected - {o["name"] for o in options}:
                        self.conflicts.append(name + " 缺少状态选项")
            self.columns = {k: fields[self.name(k)] for k in self.order if self.name(k) in fields}
        return set(self.order) - self.columns.keys()

    async def require_columns(self) -> None:
        missing = await self.schema() & REQUIRED
        if self.conflicts:
            raise ValueError("字段类型或选项冲突：" + ", ".join(self.conflicts))
        if missing:
            raise ValueError("飞书缺少必填列 " + ", ".join(sorted(self.name(k) for k in missing)))

    def parse(self, record: dict[str, Any]) -> Task:
        fields = record["fields"]
        values: dict[str, Any] = {}
        for k in self.order:
            text = as_text(fields.get(self.name(k))).strip()
            if text:
                values[k] = text
        values["depends_on"] = [x for x in re.split(r"[,，\s]+", values.get("depends_on", "")) if x]
        if self.cfg.field_mapping:
            expand_values(values, record["record_id"])
        if "status" not in values:
            raise ValueError(f"记录 {record['record_id']} 缺少 status")
        for key in ("assignee", "reviewer"):
            if values.get(key):
                values[key] = resolve(values[key], self.agent_names)
        return Task(record_id=record["record_id"], **values)

    async def list_tasks(self) -> list[Task]:
        await self.require_columns()
        tasks = []
        seen: set[str] = set()
        for record in await self.pages("/records"):
            if record.get("record_id"):
                if record["record_id"] in seen:
                    raise ValueError("飞书分页返回重复记录，请重新同步")
                seen.add(record["record_id"])
            if not any(as_text(record["fields"].get(self.name(k))).strip() for k in REQUIRED):
                continue
            if self.cfg.field_mapping:
                row = record["fields"]
                if as_text(row.get(self.name("status"))).strip() in (
                    "",
                    LABELS[TaskStatus.TODO],
                ) and any(
                    not as_text(row.get(self.name(k))).strip()
                    for k in ("project", "assignee", "title")
                ):
                    continue
            try:
                tasks.append(self.parse(record))
            except ValueError:
                raise ValueError(
                    f"请检查记录 {record['record_id']} 的必填值、状态和字段格式"
                ) from None
        return tasks

    def encode(self, values: dict[str, Any]) -> dict[str, Any]:
        values = values.copy()
        if self.cfg.field_mapping:
            values = compact_values(values)
        if values.get("assignee") and (
            self.cfg.field_mapping or (self.columns or {}).get("assignee") == 3
        ):
            values["assignee"] = label(values["assignee"])
        fields = {}
        for k, kind in (self.columns or {}).items():
            if k not in values or values[k] is None:
                continue
            value = values[k]
            if k == "depends_on":
                value = ",".join(value)
            if kind == 1:
                value = as_text(value)
            fields[self.name(k)] = value
        return {"fields": fields}

    async def create(self, task: Task) -> Task:
        await self.require_columns()
        keys = {"exclusive", "depends_on", "target_node", "reviewer", "session_key"}
        if not self.cfg.field_mapping:
            keys.add("acceptance_criteria")
            if task.session_mode == "continue":
                keys.add("session_mode")
        needed = sorted(k for k in keys if getattr(task, k) and k not in (self.columns or {}))
        if needed:
            raise ValueError("无法保留指定的调度限制，请先补列 " + ", ".join(needed))
        payload = self.encode(task.model_dump())
        data = await self.request("POST", "/records", json=payload)
        record = data["record"]
        actual = self.parse(record)
        expected = self.parse({"record_id": record["record_id"], **payload})
        if actual != expected:
            raise ValueError("飞书创建回读不一致，请同步核实，勿重复登记")
        return actual

    @staticmethod
    def route(task: Task) -> str:
        if not task.record_id:
            raise ValueError("缺少飞书 record_id")
        return "/records/" + quote(task.record_id, safe="")

    async def update(self, task: Task, **changes: object) -> Task:
        """Optimistic check/write/read. Feishu has no atomic compare-and-swap here."""
        await self.require_columns()
        route = self.route(task)
        before = (await self.request("GET", route))["record"]
        claim = changes.get("status") == TaskStatus.IN_PROGRESS
        conflict = "抢单冲突" if claim else "更新冲突"
        if self.parse(before) != task:
            raise ValueError(f"{conflict}，任务已变化，请重新同步")
        if self.cfg.field_mapping and changes.get("claimed_node") == "":
            # The compact board shares a column for routing and current ownership.
            changes.setdefault("target_node", task.target_node)
        payload = self.encode(changes)
        expected = self.parse(
            {
                "record_id": task.record_id,
                "fields": {**before["fields"], **payload["fields"]},
            }
        )
        await self.request("PUT", route, json=payload)
        try:
            result = self.parse((await self.request("GET", route))["record"])
        except (KeyError, ValueError, RuntimeError, httpx.HTTPError) as exc:
            raise ValueError("飞书写入后未能回读，请同步核实，勿重复提交") from exc
        if result != expected:
            raise ValueError(f"{conflict}，写入回读不一致，请重新同步核实")
        return result

    async def claim_task(self, task: Task, node_id: str) -> Task:
        if task.status != TaskStatus.READY or (task.target_node and task.target_node != node_id):
            raise ValueError("抢单冲突，状态已变或任务指定其他机器")
        changes: dict[str, Any] = {"status": TaskStatus.IN_PROGRESS, "claimed_node": node_id}
        if self.cfg.field_mapping:
            changes["task_id"] = task.task_id
        return await self.update(task, **changes)
