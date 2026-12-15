from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .agents import identity

Key = Annotated[
    str, Field(min_length=1, max_length=96, pattern=r"^[\p{L}\p{N}_-][\p{L}\p{N}_.-]*$")
]
Port = Annotated[int, Field(ge=1, le=65535)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskStatus(StrEnum):
    TODO = "TODO"
    READY = "READY"
    IN_PROGRESS = "IN_PROGRESS"
    IN_REVIEW = "IN_REVIEW"
    REJECTED = "REJECTED"
    DONE = "DONE"
    BLOCKED = "BLOCKED"


class Task(Model):
    record_id: str | None = None
    task_id: Key
    project: Key
    title: str = Field(min_length=1)
    description: str = ""
    assignee: Key
    status: TaskStatus = TaskStatus.READY
    result_summary: str = ""
    review_feedback: str = ""
    acceptance_criteria: str = ""
    reviewer: str = ""
    target_node: str = ""
    claimed_node: str = ""
    depends_on: list[str] = []
    exclusive: bool = False
    session_key: Key | None = None
    session_mode: Literal["new", "continue"] = "new"
    branch: str = ""
    retry_count: int = Field(default=0, ge=0)

    @field_validator("assignee", "reviewer", mode="before")
    @classmethod
    def accept_label(cls, value: object) -> object:
        return identity(value) if isinstance(value, str) and " " in value else value

    @property
    def session(self) -> str:
        return self.session_key or f"task-{self.task_id}"

    @property
    def target(self) -> str:
        return self.reviewer if self.status == TaskStatus.IN_REVIEW else self.assignee


class ProjectConfig(Model):
    path: Path
    worktree_root: Path
    main_branch: str = "main"
    port_pool: tuple[Port, Port] = (3100, 3199)
    require_clean_commit: bool = False
    auto_push_on_submit: bool = False
    auto_fetch_on_review: bool = False
    after_done: Literal["keep", "cleanup_worktree"] = "keep"

    @field_validator("path", "worktree_root", mode="before")
    @classmethod
    def required_path(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            raise ValueError("路径不能为空，请检查环境变量")
        return value

    @field_validator("path", "worktree_root")
    @classmethod
    def expand(cls, value: Path) -> Path:
        return value.expanduser()

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.port_pool[0] > self.port_pool[1]:
            raise ValueError("端口池起点不能大于终点")
        if not self.main_branch or self.main_branch.startswith("-"):
            raise ValueError("主分支名无效")
        return self


class WakeConfig(Model):
    kind: Literal["dry_run", "cdp", "win_uia", "mac_applescript"] = "dry_run"
    dry_run: bool = True
    port: Port = 9222
    window: str = ""
    workspace_title: str = ""
    input_selector: str = ""
    input_label: str = Field(default="", max_length=128)
    new_selector: str = ""
    session_selector: str = ""
    new_keys: str = "^n"
    focus_keys: str = ""
    new_chat_shortcut: str | None = None
    process_names: list[str] = []
    auto_submit: bool = True
    signal: str = Field(
        default="DJ_SYNC", min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$"
    )
    cdp_window: str = ""
    mac_modifiers: list[Literal["command", "shift", "control", "option"]] = ["command"]
    delay: float = Field(default=0.5, ge=0, le=10)


class AgentProfile(Model):
    launch_command: str = ""
    open_worktree_on_wake: bool = True
    capabilities: list[str] = []
    constraints: list[str] = []
    daily_quota: int = Field(default=20, ge=0)
    wake: WakeConfig = WakeConfig()


class WorktreeInfo(Model):
    project: str
    path: Path
    branch: str
    session_key: str | None = None
    dev_port: int | None = None
    dirty: bool
    managed: bool = False


class DecisionLog(Model):
    time: datetime = Field(default_factory=lambda: datetime.now().astimezone())
    action: str
    why: str
    task_id: str = ""
    agent: str = ""
    status: str = ""
