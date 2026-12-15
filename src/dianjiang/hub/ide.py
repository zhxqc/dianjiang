"""Known client formats are discovery hints, independent of scheduling roles."""

import hashlib
import json
import os
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from ..agents import identity, label
from ..config import Config, atomic_write
from .cordis import plan_patch


def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("配置键重复")
    return values


@dataclass(frozen=True)
class Client:
    name: str
    commands: tuple[str, ...]
    configs: tuple[str, ...]
    key: str


CLIENTS = (
    Client(
        "Antigravity",
        ("agy", "antigravity"),
        (
            ".gemini/config/mcp_config.json",
            ".gemini/antigravity-ide/mcp_config.json",
            ".gemini/antigravity/mcp_config.json",
        ),
        "serverUrl",
    ),
    Client("Codex", ("codex",), (".codex/config.toml",), "url"),
    Client("Cursor", ("grok-build", "cursor"), (".cursor/mcp.json", ".grok/mcp.json"), "url"),
    Client(
        "deepseek_harness",
        ("dsh",),
        (".dsh/profiles/desktop/cordis.patch.yml", ".dsh/cordis.patch.yml"),
        "url",
    ),
)


def registered_app(names: tuple[str, ...]) -> str:
    if os.name != "nt":
        return ""
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(
                hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
            ) as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as sub:
                            if (
                                winreg.QueryValueEx(sub, "DisplayName")[0].removesuffix(" (User)")
                                not in names
                            ):
                                continue
                            path = Path(
                                winreg.QueryValueEx(sub, "DisplayIcon")[0].split(",")[0].strip('"')
                            )
                            if path.is_file() and path.suffix.lower() == ".exe":
                                return str(path)
                    except OSError:
                        continue
        except OSError:
            continue
    return ""


def skill_text() -> str:
    source = Path(__file__).resolve().parents[1] / "SKILL.md"
    if not source.exists():
        source = Path(__file__).resolve().parents[3] / "skills/dianjiang/SKILL.md"
    return source.read_text(encoding="utf-8")


def check_path(path: Path) -> None:
    if (
        path.is_symlink()
        or path.resolve() != path.absolute()
        or (path.exists() and not path.is_file())
    ):
        raise ValueError("拒绝写入链接或非普通文件")


def fingerprint(path: Path) -> str:
    check_path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def backup_file(path: Path) -> Path | None:
    check_path(path)
    if not path.exists():
        return None
    dest = path.with_suffix(path.suffix + ".bak")
    if dest.exists() or dest.is_symlink():
        # The first .bak is immutable. A later, different preimage is needed for undo.
        digest = fingerprint(path)
        if fingerprint(dest) == digest:
            return dest
        dest = path.with_name(path.name + ".rollback-" + digest)
        if dest.exists() or dest.is_symlink():
            if fingerprint(dest) != digest:
                raise ValueError("回滚快照校验失败，已停止写入")
            return dest
    with dest.open("xb") as f:
        f.write(path.read_bytes())
    shutil.copymode(path, dest)
    return dest


class IDEs:
    def __init__(self, port: int, home: Path | None = None) -> None:
        self.home = home or Path.home()
        self.url = f"http://127.0.0.1:{port}/mcp"
        self.custom = home is not None

    def paths(self, c: Client) -> list[Path]:
        if c.configs[0].endswith(".toml") and not self.custom and os.getenv("CODEX_HOME"):
            return [Path(os.environ["CODEX_HOME"]).expanduser() / "config.toml"]
        if c.name == "deepseek_harness":
            root = self.user_root("DSH_HOME", ".dsh")
            desktop = root / "profiles/desktop/cordis.patch.yml"
            original = root / "cordis.patch.yml"
            if desktop.is_file() or desktop.parent.is_dir():
                return [desktop]
            return [original]
        paths = [self.home / p for p in c.configs]
        return [p for p in paths if p.is_file()] or paths[:1]

    def user_root(self, var: str, default: str) -> Path:
        return (
            Path(os.environ[var]).expanduser().resolve()
            if not self.custom and os.getenv(var)
            else self.home / default
        )

    def detect(self, c: Client) -> str:
        programs = self.home / "AppData/Local/Programs"
        if not self.custom and os.name == "nt":
            programs = Path(os.getenv("LOCALAPPDATA", str(programs.parent))) / "Programs"
        names = {"Cursor": ("Grok Build", "Cursor"), "deepseek_harness": ("DeepSeek Harness",)}.get(
            c.name, (c.name,)
        )
        apps = []
        for name in names:
            apps.extend(
                [programs / name / (name + ".exe"), self.home / "Applications" / (name + ".app")]
            )
            if not self.custom:
                apps.extend(
                    [
                        Path("/Applications") / (name + ".app"),
                        Path(os.getenv("ProgramFiles", "C:/Program Files"))
                        / name
                        / (name + ".exe"),
                    ]
                )
        for path in apps:
            if path.exists():
                return str(path)
        if self.custom:
            return ""
        if c.name in ("Cursor", "deepseek_harness") and (program := registered_app(names)):
            return program
        for cmd in c.commands:
            if file := shutil.which(cmd):
                if os.name == "nt" and cmd == "codex" and (native := shutil.which("codex.exe")):
                    return native
                if (
                    cmd in ("grok-build", "cursor")
                    and Path(file).suffix.lower() == ".cmd"
                    and len(Path(file).parents) > 3
                ):
                    for name in names:
                        native_path = Path(file).parents[3] / (name + ".exe")
                        if native_path.is_file():
                            return str(native_path)
                return file
        return ""

    def launchers(self, cfg: Config) -> dict[str, str]:
        result = {}
        for client in CLIENTS:
            if client.name == "deepseek_harness":
                continue
            name = cfg.agent_key(client.name)
            if app := self.detect(client):
                if os.name != "nt" or Path(app).suffix.lower() == ".exe":
                    result[name] = app
        for name, profile in cfg.agents.items():
            if profile.launch_command.strip():
                result[name] = profile.launch_command
        return result

    def candidates(self) -> list[tuple[str, Client, Path]]:
        items = []
        for client in CLIENTS:
            for path in self.paths(client):
                suffix = next(
                    (i for i, loc in enumerate(client.configs) if self.home / loc == path), 0
                )
                items.append((f"{client.name}-{suffix}", client, path))
        return items

    def skill_paths(self, key: str) -> list[Path]:
        _, client, path = next(row for row in self.candidates() if row[0] == key)
        roots = [path.parent]
        if client.name == "Antigravity":
            roots = [self.home / ".gemini/config"]
        if client.name == "Cursor":
            roots = [self.home / ".cursor", self.home / ".grok"]
        if client.name == "deepseek_harness":
            roots = [
                self.user_root("DSH_HOME", ".dsh"),
                self.user_root("DSH_AGENTS_HOME", ".agents"),
            ]
        return list(dict.fromkeys(r / "skills/dianjiang/SKILL.md" for r in roots))

    def skill_path(self, key: str) -> Path:
        return self.skill_paths(key)[0]

    def scan(self) -> list[dict[str, Any]]:
        result = []
        for key, c, path in self.candidates():
            program = self.detect(c)
            entry = dict(
                id=key,
                name=c.name,
                display=label(c.name),
                agent=identity(c.name),
                path=str(path),
                program=program,
                found=bool(program or path.is_file()),
                exists=path.is_file(),
                connected=False,
                error="",
            )
            try:
                meta = self.preview(key)
                skills = self.skill_paths(key)
                entry.update(
                    connected=meta["connected"],
                    diff=meta["diff"],
                    revision=meta["revision"],
                    skill_path=str(skills[0]),
                    skill_paths=list(map(str, skills)),
                    synced=all(
                        fingerprint(skill) == hashlib.sha256(skill_text().encode()).hexdigest()
                        for skill in skills
                    ),
                    modified=path.stat().st_mtime_ns if path.exists() else 0,
                )
            except (ValueError, OSError):
                entry["error"] = "已有配置无法安全合并，请检查格式、权限或同名服务"
            result.append(entry)
        for c in CLIENTS:
            group = [e for e in result if e["name"] == c.name]
            best = max(
                group,
                key=lambda e: (not e["error"], e["connected"], e["exists"], e.get("modified", 0)),
            )
            for entry in group:
                entry["recommended"] = entry is best and entry["found"] and not entry["error"]
        return result

    def plan(self, key: str) -> tuple[Path, str, str, dict[str, Any]]:
        item = next((row for row in self.candidates() if row[0] == key), None)
        if not item:
            raise ValueError("未知 IDE，请重新扫描")
        _, c, path = item
        if path.is_symlink() or path.resolve() != path.absolute():
            raise ValueError("配置路径包含链接，已停止写入")
        raw = path.read_bytes() if path.exists() else b""
        old = raw.decode("utf-8-sig")
        if c.name == "deepseek_harness":
            new, snippet, connected = plan_patch(old, self.url)
            if raw.startswith(b"\xef\xbb\xbf"):
                new = "\ufeff" + new
        else:
            toml = path.suffix == ".toml"
            group = "mcp_servers" if toml else "mcpServers"
            try:
                parsed = (
                    tomllib.loads(old)
                    if toml
                    else json.loads(old if old.strip() else "{}", object_pairs_hook=unique_keys)
                )
            except ValueError:
                raise ValueError("原配置格式无效，未覆盖") from None
            if not isinstance(parsed, dict) or not isinstance(parsed.get(group, {}), dict):
                raise ValueError("原 MCP 配置不是对象，未覆盖")
            servers = parsed.setdefault(group, {})
            spec = {c.key: self.url}
            if "dianjiang" in servers and servers["dianjiang"] != spec:
                raise ValueError("已有不同的 dianjiang 服务，请先核对同名配置")
            connected = "dianjiang" in servers
            snippet = (
                f'[mcp_servers.dianjiang]\nurl = "{self.url}"'
                if toml
                else json.dumps({group: {"dianjiang": spec}}, ensure_ascii=False, indent=2)
            )
            servers["dianjiang"] = spec
            if toml:
                new = old.rstrip() + "\n\n" + snippet + "\n" if old else snippet + "\n"
                if not connected and tomllib.loads(new) != parsed:
                    raise ValueError("TOML 无法安全追加")
            else:
                new = json.dumps(parsed, ensure_ascii=False, indent=2) + "\n"
        files = [(str(p), fingerprint(p)) for p in self.skill_paths(key)]
        preview = [
            key,
            str(path),
            path.exists(),
            hashlib.sha256(raw).hexdigest(),
            self.url,
            files,
            hashlib.sha256(skill_text().encode()).hexdigest(),
        ]
        digest = hashlib.sha256(json.dumps(preview).encode()).hexdigest()
        return (
            path,
            old,
            new,
            dict(
                id=key,
                name=c.name,
                path=str(path),
                connected=connected,
                revision=digest,
                diff="" if connected else "\n".join("+ " + s for s in snippet.splitlines()),
            ),
        )

    def preview(self, key: str) -> dict[str, Any]:
        return self.plan(key)[3]

    def apply(self, key: str, revision: str) -> dict[str, Any]:
        path, _, new, meta = self.plan(key)
        if revision != meta["revision"]:
            raise ValueError("预览后配置已变化，请重新预览")
        if meta["connected"]:
            return {**meta, "backup": None}
        backup = backup_file(path)
        if self.preview(key)["revision"] != revision:
            raise ValueError("备份期间配置已变化，未写入")
        atomic_write(path, new)
        checked = self.preview(key)
        if not checked["connected"]:
            raise ValueError("写入后回读失败，请检查备份")
        return {**checked, "backup": str(backup) if backup else None}

    def install(self, selections: dict[str, str]) -> dict[str, Any]:
        if not selections:
            raise ValueError("请选择要接入的 IDE")
        changes: list[dict[str, Any]] = []
        names = []
        plans = []
        for key, revision in selections.items():
            path, _, new, meta = self.plan(key)
            if revision != meta["revision"] or meta["name"] in names:
                raise ValueError("配置已变化或重复选择，请重新扫描")
            names.append(meta["name"])
            if not meta["connected"]:
                plans.append((key, path, new, fingerprint(path)))
            for skill in self.skill_paths(key):
                plans.append((key, skill, skill_text(), fingerprint(skill)))
        # Verify all snapshots again after collecting file preimages, before the first write.
        if any(self.preview(k)["revision"] != rev for k, rev in selections.items()):
            raise ValueError("预览后的配置或技能已变化，请重新扫描")
        if len({path for _, path, _, _ in plans}) != len(plans):
            raise ValueError("多个 IDE 指向同一文件，请核实配置目录")
        try:
            for key, path, body, before in plans:
                after = hashlib.sha256(body.encode()).hexdigest()
                if fingerprint(path) != before:
                    raise ValueError("文件已变化，请重新检测")
                if before == after:
                    continue
                if path == self.plan(key)[0] and self.preview(key)["revision"] != selections[key]:
                    raise ValueError("配置已变化，请重新检测")
                backup = backup_file(path)
                if fingerprint(path) != before or (backup and fingerprint(backup) != before):
                    raise ValueError("备份时文件已变化，停止接入")
                atomic_write(path, body)
                changes.append(
                    dict(
                        key=key,
                        path=str(path),
                        backup=str(backup) if backup else "",
                        before=before,
                        after=after,
                    )
                )
                if fingerprint(path) != after:
                    raise ValueError("文件回读校验失败")
            if any(
                fingerprint(p) != hashlib.sha256(b.encode()).hexdigest() for _, p, b, _ in plans
            ):
                raise ValueError("接入期间文件已变化，请重新核对配置和技能")
            if not all(self.preview(k)["connected"] for k in selections):
                raise ValueError("MCP 配置回读失败")
        except Exception:
            self.rollback(changes)
            raise
        changed = {row["key"] for row in changes}
        unchanged = [n for key, n in zip(selections, names, strict=True) if key not in changed]
        return dict(names=names, changes=changes, unchanged=unchanged)

    def rollback(self, changes: list[dict[str, Any]]) -> None:
        for row in changes:
            path = Path(row["path"])
            key = row["key"]
            allowed = {p for k, _, p in self.candidates() if k == key}
            if (
                not allowed
                or path not in allowed | set(self.skill_paths(key))
                or fingerprint(path) != row["after"]
            ):
                raise ValueError("接入后文件已变化，已停止回滚以保护你的修改")
            if row["backup"]:
                backup = Path(row["backup"])
                if (
                    backup.parent != path.parent
                    or not backup.name.startswith(path.name + ".")
                    or (
                        backup.suffix != ".bak"
                        and backup.name != path.name + ".rollback-" + row["before"]
                    )
                    or fingerprint(backup) != row["before"]
                ):
                    raise ValueError("备份缺失或已变化，停止回滚")
            elif row["before"]:
                raise ValueError("缺少原始备份")
        for row in reversed(changes):
            path = Path(row["path"])
            if fingerprint(path) != row["after"]:
                raise ValueError("回滚时文件已变化")
            if row["backup"]:
                with NamedTemporaryFile(dir=path.parent, delete=False) as f:
                    tmp = Path(f.name)
                    f.write(Path(row["backup"]).read_bytes())
                try:
                    shutil.copymode(row["backup"], tmp)
                    tmp.replace(path)
                finally:
                    tmp.unlink(missing_ok=True)
            else:
                path.unlink()
