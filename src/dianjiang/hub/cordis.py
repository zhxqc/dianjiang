"""Append one Cordis insertion without serializing unrelated profile entries."""

import json
from typing import Any

from ruamel.yaml import YAML, YAMLError

PLUGIN = "@deepseek-ai/dsh-mcp-client"


def plan_patch(old: str, url: str) -> tuple[str, str, bool]:
    config = {"serverName": "dianjiang", "transport": "streamable-http", "url": url}
    patch = {"insert": [{"id": "mcp-dianjiang", "name": PLUGIN, "config": config}]}
    snippet = (
        "- insert:\n    - id: mcp-dianjiang\n      name: '" + PLUGIN + "'\n"
        "      config:\n        serverName: dianjiang\n        transport: streamable-http\n        url: "
        + url
    )

    def parse(text: str) -> list[Any]:
        try:
            value = YAML(typ="rt").load(text)
        except (YAMLError, ValueError, TypeError):
            raise ValueError("DeepSeek Harness 配置无法解析，已停止写入") from None
        if value is None and all(
            not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()
        ):
            return []
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise ValueError("Cordis 补丁须为顶层数组，未覆盖")
        return value

    entries = parse(old)
    seen: set[int] = set()
    matches = []

    def visit(value: object) -> None:
        if not isinstance(value, (dict, list)) or id(value) in seen:
            return
        seen.add(id(value))
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        cfg = value.get("config")
        same = isinstance(cfg, dict) and cfg.get("serverName") == "dianjiang"
        if value.get("id") == "mcp-dianjiang" or (value.get("name") == PLUGIN and same):
            if not (
                same
                and value.get("name") == PLUGIN
                and all(cfg.get(k) == v for k, v in config.items())
                and not value.get("disabled")
            ):
                raise ValueError("已有同名 Cordis 服务，请核对配置")
            matches.append(value)
        for item in value.values():
            visit(item)

    visit(entries)
    if len(matches) > 1:
        raise ValueError("重复的点将台 MCP 服务")
    if matches:
        return old, snippet, True
    root = YAML(typ="rt").compose(old)
    if root is not None and root.flow_style:
        end = root.end_mark.index - 1
        new = (
            old[:end] + ("," if entries else "") + json.dumps(patch, ensure_ascii=False) + old[end:]
        )
    else:
        newline = "\r\n" if "\r\n" in old else "\n"
        new = (
            old
            + ("" if not old or old.endswith("\n") else newline)
            + snippet.replace("\n", newline)
            + newline
        )
    checked = parse(new)
    if len(checked) != len(entries) + 1 or checked[-1] != patch:
        raise ValueError("Cordis 合并校验未通过")
    return new, snippet, False
