from __future__ import annotations

import os
from dataclasses import dataclass

import discord

DISCLAIMER_CHANNEL_ID = 1546457705768816681
SUPPORT_TICKET_CHANNEL_ID = 1410326670463995904
DISCLAIMER_INTERVAL_SECONDS = 2 * 60 * 60
DISCLAIMER_DELETE_AFTER_SECONDS = 60 * 60
DISCLAIMER_TITLE = "🚨 SERVER DISCLAIMER"
DISCLAIMER_MARKER = "Managed server disclaimer"
DEFAULT_DISCLAIMER_TEXT = (
    "**This is a community server.**\n"
    "We kindly ask everyone to maintain respect and dignity towards each other and help keep "
    "the server environment positive.\n\n"
    "**Please remember:**\n"
    "Any behaviour that disturbs the community may result in a **mute or ban**.\n\n"
    "**🎫 Need help or have an issue?**\n"
    "Please use the support ticket system to contact our team.\n"
    "> Repeatedly pinging staff outside the ticket may result in a mute.\n\n"
    "**Thank you for keeping the community respectful!** ❤️"
)


def _env_int(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer.") from exc
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero.")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false.")


@dataclass(frozen=True)
class DisclaimerConfig:
    enabled: bool = True
    channel_id: int = DISCLAIMER_CHANNEL_ID
    support_ticket_channel_id: int = SUPPORT_TICKET_CHANNEL_ID
    interval_seconds: int = DISCLAIMER_INTERVAL_SECONDS
    delete_after_seconds: int = DISCLAIMER_DELETE_AFTER_SECONDS
    text: str = DEFAULT_DISCLAIMER_TEXT

    @classmethod
    def from_environment(cls) -> "DisclaimerConfig":
        custom_text = os.getenv("DISCLAIMER_TEXT", "").strip()
        return cls(
            enabled=_env_bool("DISCLAIMER_ENABLED", True),
            channel_id=_env_int("DISCLAIMER_CHANNEL_ID", DISCLAIMER_CHANNEL_ID),
            support_ticket_channel_id=_env_int(
                "SUPPORT_TICKET_CHANNEL_ID", SUPPORT_TICKET_CHANNEL_ID
            ),
            interval_seconds=_env_int(
                "DISCLAIMER_INTERVAL_SECONDS", DISCLAIMER_INTERVAL_SECONDS
            ),
            delete_after_seconds=_env_int(
                "DISCLAIMER_DELETE_AFTER_SECONDS", DISCLAIMER_DELETE_AFTER_SECONDS
            ),
            text=custom_text or DEFAULT_DISCLAIMER_TEXT,
        )


def disclaimer_embed(config: DisclaimerConfig) -> discord.Embed:
    embed = discord.Embed(
        title=DISCLAIMER_TITLE,
        description=config.text,
        colour=discord.Colour(0xFF0000),
    )
    embed.set_footer(text=DISCLAIMER_MARKER)
    return embed


def disclaimer_view(config: DisclaimerConfig, guild_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="🎫 Open Support Ticket",
            style=discord.ButtonStyle.link,
            url=f"https://discord.com/channels/{guild_id}/{config.support_ticket_channel_id}",
        )
    )
    return view


def is_managed_disclaimer_message(message: discord.Message, bot_user_id: int) -> bool:
    if message.author.id != bot_user_id:
        return False
    return any(
        embed.title == DISCLAIMER_TITLE
        and embed.footer
        and embed.footer.text == DISCLAIMER_MARKER
        for embed in message.embeds
    )