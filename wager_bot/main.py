from __future__ import annotations

import logging
import os
from pathlib import Path

from .bot import WagerLeaderboardBot
from .data import PublicGoogleSheet, WagerDataService
from .disclaimer import DisclaimerConfig
from .health_server import start_health_server
from .storage import DisclaimerStateStore, ServerSetupStore

LOGGER = logging.getLogger("wager_bot")
DEFAULT_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1-PL-kUsmqWlIndbpfUGW9b36dX-LPSfozbjmzG7LSA8/edit?usp=sharing"
)
DEPRECATED_SHEET_IDS = ("1D8b_O6f2Je3aBY_MebpChpo_Wp8bK0GYXeUyQms2Q1o",)


def _resolve_sheet_url(value: str | None, fallback: str | None) -> str | None:
    if not value:
        return fallback
    if any(sheet_id in value for sheet_id in DEPRECATED_SHEET_IDS):
        LOGGER.warning(
            "Configured sheet URL points to a deleted sheet; using %s instead.",
            fallback or "none",
        )
        return fallback
    return value


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    token = os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN")
    if not token:
        raise SystemExit(
            "DISCORD_TOKEN is not configured. Add it as a secure runtime environment variable."
        )

    source_url = (
        _resolve_sheet_url(os.getenv("SHEET_URL"), DEFAULT_SHEET_URL)
        or DEFAULT_SHEET_URL
    )
    published_url = _resolve_sheet_url(os.getenv("PUBLISHED_SHEET_URL"), None)
    cache_ttl = int(os.getenv("CACHE_TTL_SECONDS", "300"))
    fallback_csv = Path(__file__).with_name("fallback_leaderboard.csv")

    sheet = PublicGoogleSheet(
        source_url=source_url,
        published_url=published_url,
        fallback_csv_path=fallback_csv,
    )
    service = WagerDataService(sheet, cache_ttl_seconds=cache_ttl)
    bot = WagerLeaderboardBot(
        service,
        ServerSetupStore(),
        disclaimer_state=DisclaimerStateStore(),
        disclaimer_config=DisclaimerConfig.from_environment(),
    )

    # Render Web Services require an open port before they consider the
    # deployment ready. This listener starts before Discord login so health
    # checks do not depend on gateway connection timing.
    health_server = start_health_server()
    try:
        bot.run(token, log_handler=None)
    finally:
        health_server.shutdown()
        health_server.server_close()


if __name__ == "__main__":
    main()
