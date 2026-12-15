"""Launch only configured executables with a Git-verified directory argument."""

import subprocess
import sys
import threading
from pathlib import Path


def command(program: str, folder: Path, platform: str) -> list[str]:
    if not program:
        if platform == "win32":
            return ["explorer.exe", str(folder)]
        if platform == "darwin":
            return ["/usr/bin/open", str(folder)]
        raise ValueError("当前系统不支持打开文件夹")
    app = Path(program).expanduser()
    if not app.is_absolute():
        raise ValueError("启动命令须为绝对路径")
    if platform == "darwin" and app.suffix == ".app" and app.is_dir():
        return ["/usr/bin/open", "-a", str(app), str(folder)]
    if not app.is_file() or (platform == "win32" and app.suffix.lower() != ".exe"):
        raise ValueError("找不到可用的 IDE 启动程序，请检查 launch_command")
    args = [str(app)]
    if app.stem.lower() == "codex" and app.parent.name.lower() != "app":
        args.append("app")
    return [*args, str(folder)]


def launch(program: str, folder: Path) -> None:
    if not folder.is_dir():
        raise ValueError("工作树目录不存在")
    args = command(program, folder, sys.platform)
    proc = subprocess.Popen(
        args,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    # Reap the launcher without blocking dispatch during a long-lived GUI session.
    threading.Thread(target=proc.wait, daemon=True).start()
