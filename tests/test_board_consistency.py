from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from test_setup import FakeCLI

from dianjiang.boards.feishu_bitable import REQUIRED, FeishuBitable
from dianjiang.boards.lark_cli import LarkBoard, records
from dianjiang.boards.schema import CHINESE, LEGACY, ORDER, field
from dianjiang.config import FeishuConfig
from dianjiang.models import Task
from dianjiang.models import TaskStatus as S


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("when", ["before", "after", "ok"])
async def test_submit_is_verified_on_both_sides_of_write(
    task: Task, compact: bool, when: str
) -> None:
    class CompetingCLI(FakeCLI):
        async def run(self, *args: str, limit: float = 45) -> dict[str, Any]:
            result = await super().run(*args, limit=limit)
            if args[1] == "+record-upsert" and when == "after" and self.row.get(result_name):
                self.row[result_name] = "竞争者的结果"
            return result

    cfg = FeishuConfig(app_token="appX", table_id="tblX", field_mapping=CHINESE if compact else {})
    cli = CompetingCLI()
    cli.fields = [field(cfg, k, cli=True) for k in (ORDER if compact else LEGACY)]
    async with httpx.AsyncClient() as client:
        board = LarkBoard(cfg, client, cli)
        result_name = board.name("result_summary")
        current = await board.claim_task(await board.create(task), "here")
        cli.actions.clear()
        if when == "before":
            cli.row[board.name("reviewer")] = "beta"
        if when == "ok":
            updated = await board.update(current, status=S.IN_REVIEW, result_summary="  核实  ")
            assert updated.result_summary == "核实"
            assert cli.actions == ["+record-get", "+record-upsert", "+record-get"]
        else:
            with pytest.raises(ValueError, match="冲突|回读"):
                await board.update(current, status=S.IN_REVIEW, result_summary="核实")
            assert cli.actions.count("+record-upsert") == int(when == "after")


@pytest.mark.parametrize(
    "key,value", [("reviewer", "beta"), ("session_key", "s1"), ("acceptance_criteria", "验收")]
)
async def test_legacy_registration_cannot_silently_lose_fields(
    key: str, value: str, task: Task, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with httpx.AsyncClient() as client:
        board = FeishuBitable(FeishuConfig(), client)
        board.columns = {k: 1 for k in REQUIRED}
        request = AsyncMock()
        monkeypatch.setattr(board, "request", request)
        with pytest.raises(ValueError, match=key):
            await board.create(task.model_copy(update={"session_key": None, key: value}))
        request.assert_not_awaited()


async def test_http_repeated_token_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    async with httpx.AsyncClient() as client:
        board = FeishuBitable(FeishuConfig(), client)
        request = AsyncMock(
            side_effect=[
                {"has_more": True, "page_token": "same", "items": [{"record_id": str(i)}]}
                for i in range(2)
            ]
        )
        monkeypatch.setattr(board, "request", request)
        with pytest.raises(ValueError, match="分页"):
            await board.pages("/records")


async def test_cli_duplicate_pages_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeCLI()
    page = {"items": [{"record_id": "rec1", "fields": {}}], "has_more": True}
    monkeypatch.setattr(cli, "base", AsyncMock(side_effect=[page, page]))
    async with httpx.AsyncClient() as client:
        board = LarkBoard(FeishuConfig(app_token="appX", table_id="tblX"), client, cli)
        with pytest.raises(ValueError, match="分页"):
            await board.pages("/records")


def test_duplicate_cli_field_names_do_not_overwrite_another_column() -> None:
    with pytest.raises(ValueError, match="重复"):
        records(
            {"fields": ["状态", "状态"], "record_id_list": ["rec1"], "data": [["待执行", "已完成"]]}
        )


async def test_acceptance_without_description_roundtrips_and_node_survives_requeue(
    task: Task,
) -> None:
    task.acceptance_criteria = "单独的验收条件"
    task.target_node = "here"
    cli = FakeCLI()
    cfg = FeishuConfig(app_token="appX", table_id="tblX", field_mapping=CHINESE)
    cli.fields = [field(cfg, k, cli=True) for k in ORDER]
    async with httpx.AsyncClient() as client:
        board = LarkBoard(cfg, client, cli)
        created = await board.create(task)
        assert not created.description and created.acceptance_criteria == task.acceptance_criteria
        current = await board.claim_task(created, "here")
        submitted = await board.update(current, status=S.IN_REVIEW, result_summary="已完成")
        rejected = await board.update(submitted, status=S.REJECTED, review_feedback="请补充测试")
        ready = await board.update(rejected, status=S.READY, claimed_node="", retry_count=1)
        assert ready.target_node == "here" and not ready.claimed_node


@pytest.mark.parametrize(
    "bad",
    [
        {"items": None},
        {"items": [{"record_id": "rec1"}]},
        {"fields": ["f"], "record_id_list": ["rid"], "data": [["a", "b"]]},
    ],
)
def test_invalid_cli_matrix_is_not_an_empty_board(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="不完整"):
        records(bad)


async def test_compact_table_missing_optional_columns_still_reads_safely() -> None:
    cfg = FeishuConfig(app_token="appX", table_id="tblX", field_mapping=CHINESE)
    cli = FakeCLI()
    cli.fields = [field(cfg, k, cli=True) for k in ORDER if k in REQUIRED]
    cli.row = {
        "任务编号": "T1",
        "任务标题": "兼容",
        "状态": "待执行",
        "执行工具": "alpha",
        "所属项目": "web",
    }
    async with httpx.AsyncClient() as client:
        board = LarkBoard(cfg, client, cli)
        (task,) = await board.list_tasks()
        assert not task.reviewer and not task.exclusive and not task.depends_on
        with pytest.raises(ValueError, match="reviewer"):
            await board.create(task.model_copy(update={"reviewer": "beta"}))


async def test_http_truncated_result_differs_from_explicit_empty_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with httpx.AsyncClient() as client:
        board = FeishuBitable(FeishuConfig(), client)
        request = AsyncMock(
            side_effect=[
                {"items": [], "total": 2, "has_more": False},
                {"items": [{}], "has_more": True, "page_token": ["invalid"]},
                {"items": None, "total": 0, "has_more": False},
            ]
        )
        monkeypatch.setattr(board, "request", request)
        for _ in range(2):
            with pytest.raises(ValueError, match="分页"):
                await board.pages("/records")
        assert await board.pages("/records") == []


async def test_incomplete_active_task_cannot_be_mistaken_for_empty_draft() -> None:
    cfg = FeishuConfig(app_token="appX", table_id="tblX", field_mapping=CHINESE)
    cli = FakeCLI()
    cli.fields = [field(cfg, k, cli=True) for k in ORDER]
    cli.row = {"状态": "执行中"}
    async with httpx.AsyncClient() as client:
        board = LarkBoard(cfg, client, cli)
        with pytest.raises(ValueError, match="必填值"):
            await board.list_tasks()
        cli.row = {"状态": "待开始"}
        assert await board.list_tasks() == []
