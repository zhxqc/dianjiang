from pathlib import Path

import pytest

from dianjiang.config import load_config, save_config
from dianjiang.models import Task


def test_example_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = tmp_path / "dianjiang.yaml"
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    (tmp_path / ".env").write_text("FEISHU_APP_ID=local", encoding="utf-8")
    cfg = load_config(p)
    assert cfg.feishu.app_id == "local"
    assert not cfg.agents and not cfg.projects
    assert cfg.feishu.mode == "lark_cli"
    monkeypatch.setenv("FEISHU_APP_ID", "value: # yaml")
    assert load_config(p).feishu.app_id == "value: # yaml"
    assert 'app_id: "${FEISHU_APP_ID}"' in p.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "node_id: ''",
        "node_id: n\npoll_seconds: 0",
        "node_id: n\nnode_id: duplicate",
        "node_id: n\nprojects: {p: {path: '', worktree_root: ./wt}}",
        "node_id: n\nfeishu: {fields: {title: status}}",
        "node_id: n\nprojects: {p: {path: x, worktree_root: y, port_pool: [50, 5]}}",
    ],
)
def test_safe_save(tmp_path: Path, text: str) -> None:
    p = tmp_path / "cfg.yaml"
    save_config(p, "node_id: original")
    with pytest.raises(ValueError):
        save_config(p, text)
    assert load_config(p).node_id == "original"


def test_invalid_session(task: Task) -> None:
    with pytest.raises(ValueError):
        Task.model_validate({**task.model_dump(), "session_key": "../bad"})
