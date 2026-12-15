"""One ordered task schema, with separate v1 HTTP and CLI representations."""

from typing import Any

from ..config import FeishuConfig
from ..models import TaskStatus

CHINESE = {
    "title": "任务标题",
    "status": "状态",
    "project": "所属项目",
    "assignee": "执行工具",
    "reviewer": "验收人",
    "description": "需求与验收",
    "result_summary": "执行汇报",
    "review_feedback": "审核意见",
    "task_id": "任务编号",
    "session_key": "工作流会话",
    "exclusive": "独占桌面",
    "depends_on": "前置依赖",
    "branch": "工作分支",
    "target_node": "执行机器",
    "retry_count": "重试次数",
}
ORDER = tuple(CHINESE)
VISIBLE, INTERNAL = ORDER[:8], ORDER[8:]
LEGACY = (
    "task_id",
    "title",
    "status",
    "project",
    "assignee",
    "reviewer",
    "description",
    "acceptance_criteria",
    "result_summary",
    "review_feedback",
    "target_node",
    "depends_on",
    "exclusive",
    "session_key",
    "session_mode",
    "claimed_node",
    "branch",
    "retry_count",
)
VIEWS = {"日常任务（精简）": VISIBLE, "全部字段（运维）": ORDER}
LABELS = {
    TaskStatus.TODO: "待开始",
    TaskStatus.READY: "待执行",
    TaskStatus.IN_PROGRESS: "执行中",
    TaskStatus.IN_REVIEW: "待验收",
    TaskStatus.REJECTED: "已打回",
    TaskStatus.DONE: "已完成",
    TaskStatus.BLOCKED: "已阻塞",
}
STATES = {v: k for k, v in LABELS.items()}
COLORS = ("Gray", "Blue", "Orange", "Purple", "Carmine", "Green", "Red")
KINDS = {"text": 1, "number": 2, "select": 3, "checkbox": 7}


def field(
    cfg: FeishuConfig, key: str, *, cli: bool, choices: list[str] | None = None
) -> dict[str, Any]:
    compact = bool(cfg.field_mapping)
    name = (cfg.field_mapping or cfg.fields).get(key, key)
    kind = {"exclusive": "checkbox", "retry_count": "number", "status": "select"}.get(key, "text")
    if compact and key in ("project", "assignee"):
        kind = "select"
    data: dict[str, Any] = (
        {"name": name, "type": kind} if cli else {"field_name": name, "type": KINDS[kind]}
    )
    if kind == "select":
        options = [{"name": n} for n in choices or []]
        if key == "status":
            options = [
                {
                    "name": label if compact else status.value,
                    **({"hue": hue, "lightness": "Light"} if cli else {"color": color}),
                }
                for (status, label), hue, color in zip(
                    LABELS.items(), COLORS, (10, 0, 6, 1, 9, 4, 8), strict=True
                )
            ]
        if cli:
            data.update(multiple=False, options=options)
            if key == "status":
                data["default_value"] = [LABELS[TaskStatus.TODO] if compact else "READY"]
        else:
            data["property"] = {"options": options}
    if kind == "number":
        if cli:
            data.update(style={"type": "plain", "precision": 0}, default_value=0)
        else:
            data["property"] = {"formatter": "0"}
    return data


def compact_values(values: dict[str, Any]) -> dict[str, Any]:
    result = values.copy()
    if "status" in values:
        result["status"] = LABELS[TaskStatus(values["status"])]
    if values.get("acceptance_criteria"):
        result["description"] = (
            values.get("description", "") + "\n\n【验收标准】\n" + values["acceptance_criteria"]
        )
    if values.get("session_key") and values.get("session_mode") == "new":
        result["session_key"] = "新建:" + values["session_key"]
    if "claimed_node" in values:
        result["target_node"] = values["claimed_node"] or values.get("target_node", "")
    return result


def expand_values(values: dict[str, Any], rid: str) -> None:
    values["status"] = STATES.get(values.get("status", ""), values.get("status", TaskStatus.TODO))
    values.setdefault("task_id", rid)
    description = values.get("description", "").replace("\r\n", "\n")
    header = "【验收标准】\n"
    if description.startswith(header):
        desc, acceptance = "", description.removeprefix(header)
    else:
        desc, _, acceptance = description.partition("\n\n" + header)
    values.update(description=desc, acceptance_criteria=acceptance)
    if session := values.get("session_key"):
        new = session.startswith(("新建:", "新建："))
        values.update(
            session_key=session[3:] if new else session, session_mode="new" if new else "continue"
        )
    if values["status"] not in (TaskStatus.TODO, TaskStatus.READY):
        values["claimed_node"] = values.get("target_node", "")
