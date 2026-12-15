import json
import tomllib
from pathlib import Path

import pytest

from dianjiang.hub.ide import IDEs


@pytest.mark.parametrize(
    ("key", "rel", "key_name"),
    [
        ("Codex-0", ".codex/config.toml", "url"),
        ("Antigravity-0", ".gemini/config/mcp_config.json", "serverUrl"),
        ("Antigravity-1", ".gemini/antigravity-ide/mcp_config.json", "serverUrl"),
        ("Cursor-0", ".cursor/mcp.json", "url"),
    ],
)
def test_preview_backup_preserve(tmp_path: Path, key: str, rel: str, key_name: str) -> None:
    ide = IDEs(9988, tmp_path)
    p = tmp_path / rel
    p.parent.mkdir(parents=True)
    old = (
        b'[mcp_servers.other]\nurl="private"\n# preserve\n'
        if p.suffix == ".toml"
        else b'{"mcpServers":{"other":{"url":"private"}},"theme":"light"}'
    )
    p.write_bytes(old)
    assert next(i for i in ide.scan() if i["id"] == key)["found"]
    preview = ide.preview(key)
    assert "private" not in str(preview) and "9988/mcp" in preview["diff"]
    assert p.read_bytes() == old
    result = ide.apply(key, preview["revision"])
    assert result["connected"] and Path(result["backup"]).read_bytes() == old
    new = p.read_text(encoding="utf-8")
    if p.suffix == ".toml":
        servers = tomllib.loads(new)["mcp_servers"]
        assert "# preserve" in new
    else:
        servers = json.loads(new)["mcpServers"]
        assert json.loads(new)["theme"] == "light"
    assert servers["other"]["url"] == "private"
    assert servers["dianjiang"] == {key_name: ide.url}
    assert ide.apply(key, result["revision"])["backup"] is None
    assert p.read_text(encoding="utf-8") == new


def test_concurrent_edit_invalid_conflict(tmp_path: Path) -> None:
    i = IDEs(8765, tmp_path)
    key = "Cursor-0"
    original = i.preview(key)
    p = Path(original["path"])
    assert not p.exists()
    p.parent.mkdir()
    p.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="变化"):
        i.apply(key, original["revision"])
    for raw in (
        '{"mcpServers":{},"mcpServers":{}}',
        "not json",
        '{"mcpServers":{"dianjiang":{"command":"something"}}}',
    ):
        p.write_text(raw, encoding="utf-8")
        with pytest.raises(ValueError):
            i.preview(key)
        assert p.read_text(encoding="utf-8") == raw
    with pytest.raises(ValueError):
        i.preview("../../other")
    assert not list(p.parent.glob("*.bak"))


def test_detect_platform_roots_and_empty_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    apps = [
        tmp_path / "Applications/Codex.app",
        tmp_path / "AppData/Local/Programs/Cursor/Cursor.exe",
    ]
    apps[0].mkdir(parents=True)
    apps[1].parent.mkdir(parents=True)
    apps[1].touch()
    ide = IDEs(1234, tmp_path)
    assert {i["name"] for i in ide.scan() if i["found"]} == {"Codex", "Cursor"}
    path = tmp_path / ".gemini/config/mcp_config.json"
    path.parent.mkdir(parents=True)
    path.touch()
    path.with_suffix(".json.bak").write_bytes(b"older")
    result = ide.apply("Antigravity-0", ide.preview("Antigravity-0")["revision"])
    assert Path(result["backup"]).read_bytes() == b""
    assert path.with_suffix(".json.bak").read_bytes() == b"older"
