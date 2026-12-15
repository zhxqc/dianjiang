"""Client and log diagnostics must not expose transport URLs or validation input."""

import httpx
from pydantic import ValidationError


def diagnostic(exc: Exception) -> str:
    # Only application errors have intentionally user-facing messages. For example,
    # ValidationError is a ValueError subclass and its string contains input values.
    if type(exc) in (ValueError, RuntimeError):
        return str(exc)
    if isinstance(exc, ValidationError):
        return "数据格式有误，请核对字段和输入内容"
    if isinstance(exc, (httpx.HTTPError, TimeoutError)):
        return f"连接失败或超时（{type(exc).__name__}），写操作请先同步核实再重试"
    if isinstance(exc, OSError):
        return f"本机操作失败（{type(exc).__name__}），请检查路径、权限和磁盘空间"
    return f"操作失败（{type(exc).__name__}），请核实当前状态"
