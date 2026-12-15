"""Smoke-test an installed distribution using a temporary config and loopback only."""

import asyncio
import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from dianjiang.hub.lease import writer_lease
from dianjiang.hub.web_api import create_app

TOOLS = {"get_roster", "register_task", "list_tasks", "claim_task", "submit_result", "review_task"}


async def verify(base: str, server: uvicorn.Server, job: asyncio.Task[None]) -> None:
    async with asyncio.timeout(20):
        while not server.started:
            if job.done():
                await job
                raise RuntimeError("Preview exited early")
            await asyncio.sleep(0.05)
    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
        response = await client.get(base + "/api/status")
        response.raise_for_status()
        status = response.json()
        assert not status["running"] and not status["configured"] and not status["agents"]
        for path in ("/", "/static/style.css", "/static/app.js", "/static/setup.js"):
            r = await client.get(base + path)
            assert r.status_code == 200 and r.content
        assert (await client.get(base + "/api/tasks?explain=true")).json() == {
            "tasks": [],
            "decisions": {},
        }
        async with (
            streamable_http_client(base + "/mcp", http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            assert {t.name for t in (await session.list_tools()).tools} == TOOLS
            roster = await session.call_tool("get_roster", {})
            assert (roster.structuredContent or {}).get("node_id") == status["node_id"]


async def main() -> None:
    for key in list(os.environ):
        if key.upper().startswith(("FEISHU_", "LARK_")):
            del os.environ[key]
    with TemporaryDirectory(prefix="dianjiang-smoke-") as temp, socket.socket() as sock:
        directory = Path(temp)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        path = directory / "dianjiang.yaml"
        app = create_app(path, port, browser=False)
        server = uvicorn.Server(
            uvicorn.Config(app, ws="none", log_level="warning", access_log=False)
        )
        job = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await verify(f"http://127.0.0.1:{port}", server, job)
            assert await asyncio.to_thread(path.is_file)
            # A separate interpreter must be refused during lifespan, even on another port.
            command = [
                sys.executable,
                "-I",
                "-X",
                "utf8",
                "-c",
                "from pathlib import Path\nfrom dianjiang.hub.lease import writer_lease\nwith writer_lease(Path('.dianjiang/dianjiang')): pass",
            ]
            other = await asyncio.to_thread(
                subprocess.run,
                command,
                cwd=directory,
                capture_output=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            assert other.returncode and b"writer_lease" in other.stderr
        finally:
            server.should_exit = True
            await asyncio.wait_for(job, timeout=10)
        with writer_lease(app.state.hub.file.parent):
            pass
    print(
        "Passed: fresh config, paused scheduler, assets, six MCP tools, roster, duplicate writer refusal, graceful shutdown"
    )


if __name__ == "__main__":
    asyncio.run(main())
