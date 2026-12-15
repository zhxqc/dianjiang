import os
import platform
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal, Self

import yaml
from dotenv import dotenv_values
from pydantic import Field, ValidationError, model_validator

from .agents import identity, resolve
from .models import AgentProfile, Key, Model, ProjectConfig, Task


class ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError(f"第 {node.start_mark.line + 1} 行附近有重复的配置键")
        return result


class FeishuConfig(Model):
    mode: Literal["lark_cli", "app_credentials"] = "lark_cli"
    board_url: str = ""
    app_id: str = ""
    app_secret: str = Field(default="", repr=False)
    app_token: str = ""
    table_id: str = ""
    fields: dict[str, str] = {}
    field_mapping: dict[str, str] = {}

    @property
    def ready(self) -> bool:
        return bool(
            self.app_token.strip()
            and self.table_id.strip()
            and (self.mode == "lark_cli" or (self.app_id.strip() and self.app_secret.strip()))
        )

    @model_validator(mode="after")
    def unique_columns(self) -> Self:
        if self.field_mapping:
            from .boards.schema import CHINESE

            mapping = {**CHINESE, **self.field_mapping}
            if (
                mapping.keys() != CHINESE.keys()
                or len(set(mapping.values())) != len(CHINESE)
                or any(not v.strip() for v in mapping.values())
            ):
                raise ValueError("中文表字段映射存在未知字段、重名或空列名")
            self.field_mapping = mapping
        keys = Task.model_fields.keys() - {"record_id"}
        names = {self.fields.get(k, k) for k in keys}
        if (
            self.fields.keys() - keys
            or len(names) != len(keys)
            or any(not n.strip() for n in names)
        ):
            raise ValueError("飞书字段映射存在未知字段、重名或空列名")
        return self


class Config(Model):
    node_id: Key
    poll_seconds: float = Field(default=15, ge=1, allow_inf_nan=False)
    wake_cooldown_seconds: int = Field(default=180, ge=0)
    max_retries: int = Field(default=3, ge=0)
    feishu: FeishuConfig = FeishuConfig()
    projects: dict[Key, ProjectConfig] = {}
    agents: dict[Key, AgentProfile] = {}

    @model_validator(mode="after")
    def unique_agents(self) -> Self:
        if len({identity(k).casefold() for k in self.agents}) != len(self.agents):
            raise ValueError("存在指向同一工具的重复名字或别名，请只保留一个工位")
        return self

    def agent_key(self, name: str) -> str:
        return resolve(name, self.agents)


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with NamedTemporaryFile(
            "w", newline="", encoding="utf-8", dir=path.parent, delete=False
        ) as f:
            tmp = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def config_snapshot(path: Path, expected: str = "") -> dict[str, str]:
    raw = path.read_bytes()
    revision = sha256(raw).hexdigest()
    if expected and expected != revision:
        raise ValueError("配置已变化，已保留磁盘上的修改，请重新加载配置后再保存")
    return {"yaml_text": raw.decode("utf-8-sig"), "revision": revision}


def parse_config(path: Path, text: str) -> Config:
    env = {**dotenv_values(path.parent / ".env", encoding="utf-8", interpolate=False), **os.environ}

    def resolve(value: object, depth: int = 0) -> object:
        if depth > 20:
            raise ValueError("配置嵌套层数过深或存在循环引用")
        if isinstance(value, str):
            return re.sub(r"\$\{([A-Za-z_]\w*)\}", lambda m: env.get(m[1]) or "", value)
        if isinstance(value, dict):
            return {k: resolve(v, depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            return [resolve(v, depth + 1) for v in value]
        return value

    try:
        raw = yaml.load(text, Loader=ConfigLoader)
        values = resolve(raw)
        if isinstance(values, dict) and isinstance(f := values.get("feishu"), dict):
            if "mode" not in f and f.get("app_id") and f.get("app_secret"):
                f["mode"] = "app_credentials"
        cfg = Config.model_validate(values)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        raise ValueError(
            f"YAML 格式错误，第 {mark.line + 1} 行" if mark else "YAML 格式错误"
        ) from None
    except ValidationError as exc:
        raise ValueError(
            " | ".join(".".join(map(str, e["loc"])) + " " + e["msg"] for e in exc.errors())
        ) from None
    roots: set[Path] = set()
    for p in cfg.projects.values():
        p.path = (path.parent / p.path).resolve()
        p.worktree_root = (path.parent / p.worktree_root).resolve()
        if p.worktree_root == p.path or p.worktree_root in roots:
            raise ValueError("工作树根目录必须与项目目录及其他工作树根目录分开")
        roots.add(p.worktree_root)
    return cfg


def load_config(path: Path) -> Config:
    if not path.exists():
        example = Path(__file__).with_name("dianjiang.example.yaml")
        if not example.exists():
            example = Path(__file__).parents[2] / "dianjiang.example.yaml"
        template = example.read_text(encoding="utf-8")
        hostname = re.sub(r"[^\w-]", "-", platform.node().split(".")[0])[:80] or "studio-01"
        atomic_write(path, template.replace("node_id: studio-01", f'node_id: "{hostname}"', 1))
    return parse_config(path, path.read_text(encoding="utf-8-sig"))


def save_config(path: Path, text: str, expected: str = "") -> Config:
    cfg = parse_config(path, text)
    if expected:
        config_snapshot(path, expected)
    atomic_write(path, text)
    return cfg
