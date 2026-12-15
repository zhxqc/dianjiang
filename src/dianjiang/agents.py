"""Public labels and stable routing names."""

from collections.abc import Iterable

GROK = "Grok Build (原 Cursor)"
DSH = "DeepSeek Harness"
LABELS = {"grok_build": GROK, "deepseek_harness": DSH}
ALIASES = {
    "cursor": "grok_build",
    "grok build": "grok_build",
    "grok-build": "grok_build",
    GROK.casefold(): "grok_build",
    "grok_build": "grok_build",
    DSH.casefold(): "deepseek_harness",
    "deepseek_harness": "deepseek_harness",
}


def identity(value: str) -> str:
    return ALIASES.get(value.casefold(), value)


def label(value: str) -> str:
    return LABELS.get(identity(value), value)


def resolve(value: str, configured: Iterable[str]) -> str:
    key = identity(value)
    return next((name for name in configured if identity(name) == key), key)
