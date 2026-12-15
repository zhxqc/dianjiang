import json

import httpx
import pytest

from dianjiang.boards.feishu_bitable import OPTIONAL, REQUIRED, FeishuBitable, as_text
from dianjiang.config import FeishuConfig
from dianjiang.models import TaskStatus


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        (True, "True"),
        (0, "0"),
        (3.14, "3.14"),
        ([{"text": "一"}, {"text": "二"}], "一二"),
        ("hello", "hello"),
    ],
)
def test_text(value: object, expected: str) -> None:
    assert as_text(value) == expected


@pytest.mark.parametrize("mode", ["minimal", "full", "race", "stale", "missing"])
async def test_board(mode: str) -> None:
    cfg = FeishuConfig(
        app_id="a", app_secret="s", app_token="b", table_id="c", fields={"title": "名称"}
    )
    fields = {
        "task_id": 42,
        "project": "web",
        "名称": [{"text": "你好"}],
        "assignee": "x",
        "status": "READY",
    }
    record = {"record_id": "rec_internal", "fields": fields}
    auth = 0
    writes = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal auth, writes
        path = req.url.path
        if path.endswith("/tenant_access_token/internal"):
            auth += 1
            assert json.loads(req.content) == {"app_id": "a", "app_secret": "s"}
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "token", "expire": 7200}
            )
        assert req.headers["Authorization"] == "Bearer token"
        assert "/apps/b/tables/c/" in path
        if path.endswith("/fields"):
            names = REQUIRED.copy()
            if mode == "missing":
                names.remove("title")
            if mode not in ("minimal", "missing"):
                names |= OPTIONAL
            data = {"items": [{"field_name": cfg.fields.get(k, k), "type": 1} for k in names]}
        elif path.endswith("/records") and req.method == "GET":
            data = (
                {"items": [record]}
                if req.url.params.get("page_token") == "next"
                else {"items": [{"fields": {}}], "has_more": True, "page_token": "next"}
            )
        elif req.method == "POST":
            assert path.endswith("/records")
            sent = json.loads(req.content)["fields"]
            assert sent["名称"] == "你好" and ("reviewer" in sent) == (mode != "minimal")
            data = {"record": record}
        else:
            assert path.endswith("/records/rec_internal")
            if req.method == "PUT":
                writes += 1
                sent = json.loads(req.content)["fields"]
                assert sent["status"] == "IN_PROGRESS"
                assert ("claimed_node" in sent) == (mode != "minimal")
                fields.update(sent)
                if mode == "race":
                    fields["claimed_node"] = "someone-else"
            elif mode == "stale":
                fields["status"] = "DONE"
            data = {"record": record}
        return httpx.Response(200, json={"code": 0, "data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        b = FeishuBitable(cfg, client)
        if mode == "missing":
            with pytest.raises(ValueError, match="名称"):
                await b.list_tasks()
            return
        (t,) = await b.list_tasks()
        assert t.record_id == "rec_internal" and t.title == "你好" and t.task_id == "42"
        assert not t.reviewer and not t.exclusive and t.session == "task-42"
        await b.create(t)
        if mode in ("race", "stale"):
            with pytest.raises(ValueError, match="抢单冲突"):
                await b.claim_task(t, "here")
        else:
            result = await b.claim_task(t, "here")
            assert result.status == TaskStatus.IN_PROGRESS
            assert result.claimed_node == ("" if mode == "minimal" else "here")
        assert auth == 1 and writes == int(mode != "stale")


async def test_no_auth_leak() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"code": 100, "msg": "unsafe"})
        )
    ) as c:
        with pytest.raises(RuntimeError, match="飞书错误 100") as err:
            await FeishuBitable(
                FeishuConfig(app_id="a", app_secret="secret", app_token="b", table_id="c"), c
            ).list_tasks()
        assert "unsafe" not in str(err.value)
