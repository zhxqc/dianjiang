import logging

from ..models import WakeConfig


async def wake(cfg: WakeConfig, mode: str, session: str) -> str:
    logging.getLogger(__name__).info("Dry-run %s", mode)
    return "dry_run"
