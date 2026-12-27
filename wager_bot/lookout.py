from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.database import DB

if TYPE_CHECKING:
    from discord.ext.commands import Bot

LOGGER = logging.getLogger("wager_bot.lookout")

LOOKOUT_PREFIX = ","
ALLOWED_GUILD_ID = int(os.getenv("ALLOWED_GUILD_ID", "1223005329936089139"))
CHAT_RULES_CHANNEL_ID = int(os.getenv("CHAT_RULES_CHANNEL_ID", "0"))
USERNAME_BONUS_CHANNEL_ID = int(os.getenv("USERNAME_BONUS_CHANNEL_ID", "0"))
LOG_CHANNEL_ID = int(os.getenv("LOG_CHANNEL_ID", "1416457623070445598"))
SUBMISSION_ROLE_ID = int(os.getenv("SUBMISSION_ROLE_ID", "1502574664457650279"))
CHAT_RULES_INTERVAL_HOURS = int(os.getenv("CHAT_RULES_INTERVAL_HOURS", "6"))
USERNAME_BONUS_INTERVAL_HOURS = int(os.getenv("USERNAME_BONUS_INTERVAL_HOURS", "6"))
RESUBMISSION_COOLDOWN_DAYS = int(os.getenv("RESUBMISSION_COOLDOWN_DAYS", "7"))
SELF_PING_URL = os.getenv("SELF_PING_URL", "").strip()

COOLDOWN_FILE = os.getenv("COOLDOWN_FILE", "cooldowns.json")
DAILY_FILE = os.getenv("DAILY_FILE", "daily_submissions.json")
BONUS_MSG_FILE = os.getenv("BONUS_MSG_FILE", "bonus_message.json")
SUBMISSION_CHANNELS_FILE = os.getenv(
    "SUBMISSION_CHANNELS_FILE", "data/submission_channels.json"
)
SUBMISSION_LOG_CHANNEL_KEY = "submission_log_channel"

_bot: "Bot | None" = None


# ── Persistence helpers ────────────────────────────────────────────────
def _load(path: str):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError):
        return []


def _save(path: str, data) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.tmp")
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
    os.replace(temporary, target)


def load_cooldowns() -> dict:
    if not os.path.exists(COOLDOWN_FILE):
        return {}
    try:
        with open(COOLDOWN_FILE, "r", encoding="utf-8") as file:
            parsed = json.load(file)
            return parsed if isinstance(parsed, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_cooldowns(data: dict) -> None:
    _save(COOLDOWN_FILE, data)


def load_daily_submissions() -> dict:
    """Load submissions grouped by guild, retaining pre-migration entries separately."""
    saved = _load(DAILY_FILE)
    if isinstance(saved, list):
        return {"guilds": {}, "legacy": saved}
    if not isinstance(saved, dict):
        return {"guilds": {}, "legacy": []}

    guilds = saved.get("guilds", {})
    legacy = saved.get("legacy", [])
    return {
        "guilds": guilds if isinstance(guilds, dict) else {},
        "legacy": legacy if isinstance(legacy, list) else [],
    }


def save_daily_submissions() -> None:
    _save(DAILY_FILE, daily_submissions)


def load_submission_channel_overrides() -> dict[str, int]:
    saved = _load(SUBMISSION_CHANNELS_FILE)
    if not isinstance(saved, dict):
        return {}
    overrides: dict[str, int] = {}
    for guild_id, channel_id in saved.items():
        try:
            parsed_channel_id = int(channel_id)
        except (TypeError, ValueError):
            continue
        if parsed_channel_id > 0:
            overrides[str(guild_id)] = parsed_channel_id
    return overrides


def save_submission_channel_overrides() -> None:
    _save(SUBMISSION_CHANNELS_FILE, submission_channel_overrides)


def load_bonus_msg() -> dict | None:
    if not os.path.exists(BONUS_MSG_FILE):
        return None
    try:
        with open(BONUS_MSG_FILE, "r", encoding="utf-8") as file:
            parsed = json.load(file)
            return parsed if isinstance(parsed, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def save_bonus_msg(channel_id: int, message_id: int) -> None:
    _save(BONUS_MSG_FILE, {"channel_id": channel_id, "message_id": message_id})


def clear_bonus_msg() -> None:
    if os.path.exists(BONUS_MSG_FILE):
        os.remove(BONUS_MSG_FILE)


cooldowns: dict = load_cooldowns()
daily_submissions: dict = load_daily_submissions()
submission_channel_overrides: dict[str, int] = load_submission_channel_overrides()


# ── Access checks ──────────────────────────────────────────────────────
def lookout_prefix_check(ctx: commands.Context) -> bool:
    """Restrict LookOut prefix commands to ',' inside the configured server."""
    return (
        ctx.prefix == LOOKOUT_PREFIX
        and ctx.guild is not None
        and ctx.guild.id == ALLOWED_GUILD_ID
    )


async def ensure_allowed_guild(interaction: discord.Interaction) -> bool:
    """Restrict LookOut slash commands to the configured server."""
    if interaction.guild_id == ALLOWED_GUILD_ID:
        return True
    await interaction.response.send_message(
        "This command is only available in its configured server.",
        ephemeral=True,
    )
    return False


# ── Embeds & formatting helpers ────────────────────────────────────────
def chat_rules_embed() -> discord.Embed:
    return discord.Embed(
        title="⚠️ Chat Rules",
        description="- No spam\n- No fake claims\n- Respect all members\n- Follow server rules",
        color=0xFFA500,
    )


def giveaway_embed(user: discord.abc.User) -> discord.Embed:
    return discord.Embed(
        title="🎁 YouTube Giveaway Claim",
        description=(
            f"<@{user.id}>\n\n"
            "1. Subscribe to channel\n"
            "2. Like the video\n"
            "3. Send proof screenshot"
        ),
        color=0x5865F2,
    )


def daily_summary_embed(entries: list, date_str: str) -> discord.Embed:
    embed = discord.Embed(
        title=f"📊 Daily Username Summary — {date_str}",
        description=f"**{len(entries)} submission(s)** received today.",
        color=0x9B59B6,
    )
    if entries:
        chunk, parts = "", []
        for index, entry in enumerate(entries):
            line = (
                f"`{index + 1}.` **{entry['username']}** — "
                f"{entry['discord']} (`{entry['id']}`)\n"
            )
            if len(chunk) + len(line) > 1024:
                parts.append(chunk.strip())
                chunk = line
            else:
                chunk += line
        if chunk:
            parts.append(chunk.strip())
        for idx, part in enumerate(parts):
            label = (
                "Submitted Usernames"
                if len(parts) == 1
                else f"Submitted Usernames (part {idx + 1})"
            )
            embed.add_field(name=label, value=part, inline=False)
    else:
        embed.add_field(
            name="No submissions today",
            value="Nobody submitted today.",
            inline=False,
        )
    embed.set_footer(text="Auto-reset every 24 hours")
    return embed


def format_code_block(text: str) -> str:
    """Format one-line submitted text as a Markdown code block without fence collisions."""
    longest_backtick_run = 0
    current_backtick_run = 0
    for character in text:
        if character == "`":
            current_backtick_run += 1
            longest_backtick_run = max(longest_backtick_run, current_backtick_run)
        else:
            current_backtick_run = 0
    fence = "`" * max(3, longest_backtick_run + 1)
    return f"{fence}\n{text}\n{fence}"


def build_help_embed() -> discord.Embed:
    embed = discord.Embed(title="📖 Bot Commands", color=0x5865F2)
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}assist @user` / `/assist user`",
        value="Send giveaway claim instructions to a member.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}rules`",
        value="Post the chat rules.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}bonus`",
        value="Post the username submission dropdown.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}summary`",
        value="Show today's username submissions. Administrator only.",
        inline=False,
    )
    embed.add_field(
        name="`/setsubmissionchannel [#channel]`",
        value="Set the submission log channel, or omit the channel to reset it. Administrator only.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}lockcat` / `{LOOKOUT_PREFIX}lockat`",
        value="Choose a category and hide its channels from @everyone. Administrator only.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}unlockcat`",
        value="Choose a category and restore its channels for @everyone. Administrator only.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}lockall [reason]`",
        value="Prevent @everyone from sending messages in text channels. Administrator only.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}unlockall [reason]`",
        value="Restore @everyone message access in text channels. Administrator only.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}ping`",
        value="Check bot latency.",
        inline=False,
    )
    embed.add_field(
        name=f"`{LOOKOUT_PREFIX}help` / `/help`",
        value="Show this command list.",
        inline=False,
    )
    embed.add_field(
        name="`!lb` / `/leaderboard` / `/top_wagers`",
        value="Display the wager leaderboard (available in any server).",
        inline=False,
    )
    embed.add_field(
        name="`/wager_stats`",
        value="Show your personal wager statistics (available in any server).",
        inline=False,
    )
    embed.add_field(
        name="`/setup_leaderboard` / `/refresh_wagers`",
        value="Configure automatic leaderboard updates or refresh sheet data. Administrator only.",
        inline=False,
    )
    embed.set_footer(
        text=(
            f"One submission every {RESUBMISSION_COOLDOWN_DAYS} days • "
            "Daily summary resets every 24h • Wager leaderboard refreshes every 3h"
        )
    )
    return embed


# ── Submission channel helpers ─────────────────────────────────────────
def submission_log_channel_id(guild_id: int) -> tuple[int | None, bool]:
    """Return (channel_id, is_guild_override), using the legacy global ID by default."""
    configured_id = submission_channel_overrides.get(str(guild_id))
    if configured_id is None:
        configured_id = DB.get_guild_settings(guild_id).get(SUBMISSION_LOG_CHANNEL_KEY)
    if configured_id is not None:
        try:
            return int(configured_id), True
        except (TypeError, ValueError):
            return None, True
    return (LOG_CHANNEL_ID or None), False


def guild_submissions(guild_id: int) -> list:
    return daily_submissions["guilds"].get(str(guild_id), [])


async def resolve_submission_log_channel(guild_id: int):
    """Resolve a server's configured log channel without routing to another server."""
    if _bot is None:
        return None
    channel_id, is_override = submission_log_channel_id(guild_id)
    if not channel_id:
        return None

    channel = _bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await _bot.fetch_channel(channel_id)
        except discord.HTTPException:
            return None

    if not hasattr(channel, "send"):
        return None
    if is_override and (
        not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id
    ):
        return None
    return channel


# ── Persistent UI views & modal ────────────────────────────────────────
class CopyView(discord.ui.View):
    """Attached to daily summary embeds."""

    def __init__(self, entries: list):
        super().__init__(timeout=None)
        self._entries = entries

    @discord.ui.button(label="📋 Copy Usernames", style=discord.ButtonStyle.secondary)
    async def copy_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not self._entries:
            await interaction.response.send_message(
                "No usernames to copy.", ephemeral=True
            )
            return
        text = "\n".join(entry["username"] for entry in self._entries)
        await interaction.response.send_message(
            f"```\n{text}\n```\nSelect all the text above and copy it.",
            ephemeral=True,
        )


class CopySubmissionUsernameView(discord.ui.View):
    """Persistent copy button attached to each individual username submission."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Copy username",
        emoji="📋",
        style=discord.ButtonStyle.secondary,
        custom_id="submission:copy_username",
    )
    async def copy_username(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        message = interaction.message
        username = None
        if message and message.embeds:
            for field in message.embeds[0].fields:
                if field.name == "Username":
                    code_lines = field.value.splitlines()
                    if len(code_lines) >= 3:
                        username = "\n".join(code_lines[1:-1])
                    break

        if username is None:
            await interaction.response.send_message(
                "❌ I could not read the username from this submission.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            format_code_block(username),
            ephemeral=True,
        )


class UsernameModal(discord.ui.Modal, title="Submit Username"):
    username = discord.ui.TextInput(
        label="Username", placeholder="Enter your username", max_length=100
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "❌ Username submissions must be made in a server.",
                ephemeral=True,
            )
            return

        user_id = str(interaction.user.id)
        now = datetime.now(timezone.utc)

        last = cooldowns.get(user_id)
        if last:
            last_time = datetime.fromisoformat(last)
            if now - last_time < timedelta(days=RESUBMISSION_COOLDOWN_DAYS):
                remaining = (
                    last_time + timedelta(days=RESUBMISSION_COOLDOWN_DAYS)
                ) - now
                hours = int(remaining.total_seconds() // 3600)
                await interaction.response.send_message(
                    f"❌ You can only submit once every {RESUBMISSION_COOLDOWN_DAYS} days. "
                    f"Try again in **{hours}h**.",
                    ephemeral=True,
                )
                return

        log_channel = await resolve_submission_log_channel(interaction.guild_id)
        if log_channel is None:
            await interaction.response.send_message(
                "❌ Submissions are temporarily unavailable because this server's logging channel "
                "could not be reached. Please contact an administrator.",
                ephemeral=True,
            )
            return

        entry = {
            "username": str(self.username),
            "discord": str(interaction.user),
            "id": user_id,
            "guild_id": interaction.guild_id,
            "time": now.isoformat(),
        }

        await interaction.response.defer(ephemeral=True)
        try:
            submission_embed = discord.Embed(
                title="New Username Submission",
                color=0x2ECC71,
                timestamp=now,
            )
            submission_embed.add_field(
                name="Username",
                value=format_code_block(entry["username"]),
                inline=False,
            )
            submission_embed.add_field(
                name="Submitted by",
                value=f'{interaction.user.mention} (`{entry["discord"]}`)',
                inline=False,
            )
            await log_channel.send(
                embed=submission_embed,
                view=CopySubmissionUsernameView(),
            )
        except discord.HTTPException:
            await interaction.followup.send(
                "❌ Your submission could not be delivered to the logging channel. "
                "Please try again later or contact a moderator.",
                ephemeral=True,
            )
            return

        role = (
            interaction.guild.get_role(SUBMISSION_ROLE_ID)
            if interaction.guild
            else None
        )
        role_error = None
        if role is None:
            role_error = (
                f"Configured submission role {SUBMISSION_ROLE_ID} was not found in the server."
            )
        else:
            try:
                await interaction.user.add_roles(role, reason="Submitted a username")
            except discord.Forbidden:
                role_error = (
                    "The username was logged, but Discord did not allow the bot to assign "
                    "the submission role. Check Manage Roles permission and the bot role hierarchy."
                )
            except discord.HTTPException as error:
                role_error = (
                    "The username was logged, but the submission role could not be assigned."
                )
                LOGGER.warning(
                    "Could not assign submission role %s: %s",
                    SUBMISSION_ROLE_ID,
                    error,
                )

        cooldowns[user_id] = now.isoformat()
        save_cooldowns(cooldowns)
        daily_submissions["guilds"].setdefault(str(interaction.guild_id), []).append(
            entry
        )
        save_daily_submissions()
        if role_error:
            LOGGER.warning("Submission role issue: %s", role_error)
            await interaction.followup.send(
                f"✅ Your username was submitted. ❌ {role_error}",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            "✅ Username submitted, logged, and the submission role has been assigned. "
            f"You can submit again in {RESUBMISSION_COOLDOWN_DAYS} days.",
            ephemeral=True,
        )


class UsernameSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(
            placeholder="Click here",
            options=[
                discord.SelectOption(
                    label="Submit Username", value="submit_username"
                )
            ],
            custom_id="username_select_v1",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(UsernameModal())


class UsernameView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(UsernameSelect())


class NextStepView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=300)

    @discord.ui.button(label="Next Step", style=discord.ButtonStyle.primary)
    async def next_step(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_message(
            "Send your YouTube username + proof screenshot", ephemeral=True
        )


class StartVerificationView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=300)

    @discord.ui.button(label="Start Verification", style=discord.ButtonStyle.success)
    async def start_verification(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed = discord.Embed(
            title="🎁 YouTube Giveaway Claim",
            description="1. Subscribe to channel\n2. Like the video\n3. Send proof screenshot",
            color=0x5865F2,
        )
        await interaction.response.send_message(
            embed=embed, view=NextStepView(), ephemeral=True
        )


class CategorySelectView(discord.ui.View):
    def __init__(self, guild: discord.Guild, action: str):
        super().__init__(timeout=60)
        self._action = action
        categories = [category for category in guild.categories if category.channels]
        options = [
            discord.SelectOption(
                label=category.name[:100],
                value=f"{action}:{category.id}",
                description=f"{len(category.channels)} channel(s)",
            )
            for category in categories[:25]
        ]
        select = discord.ui.Select(
            placeholder="Select a category...",
            options=options,
            min_values=1,
            max_values=1,
        )
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        try:
            raw = interaction.data["values"][0]  # type: ignore[index]
            action, cat_id = raw.split(":", 1)
            category = interaction.guild.get_channel(int(cat_id))  # type: ignore[union-attr]
            if not category:
                await interaction.response.send_message(
                    "❌ Category not found.", ephemeral=True
                )
                return

            everyone = interaction.guild.default_role  # type: ignore[union-attr]
            count, failed = 0, 0
            for channel in category.channels:
                try:
                    if action == "lock":
                        await channel.set_permissions(everyone, view_channel=False)
                    else:
                        await channel.set_permissions(everyone, view_channel=None)
                    count += 1
                except discord.HTTPException:
                    failed += 1

            if action == "lock":
                embed = discord.Embed(
                    title=f"🔒 Category Locked — {category.name}",
                    description=f"**{count}** channel(s) hidden from @everyone.",
                    color=0xE74C3C,
                )
            else:
                embed = discord.Embed(
                    title=f"🔓 Category Unlocked — {category.name}",
                    description=f"**{count}** channel(s) restored for @everyone.",
                    color=0x2ECC71,
                )
            if failed:
                embed.set_footer(
                    text=f"⚠️ {failed} channel(s) skipped (missing permissions)"
                )
            await interaction.response.edit_message(embed=embed, view=None)
        except Exception as exc:
            LOGGER.exception("Category toggle failed: %s", exc)
            await interaction.response.send_message(
                f"❌ Error: {exc}", ephemeral=True
            )


# ── Background task loops ──────────────────────────────────────────────
@tasks.loop(hours=CHAT_RULES_INTERVAL_HOURS)
async def chat_rules_loop() -> None:
    if _bot is None or not CHAT_RULES_CHANNEL_ID:
        return
    channel = _bot.get_channel(CHAT_RULES_CHANNEL_ID)
    if channel and hasattr(channel, "send"):
        await channel.send(embed=chat_rules_embed())


@chat_rules_loop.before_loop
async def _before_chat_rules() -> None:
    if _bot is not None:
        await _bot.wait_until_ready()


@tasks.loop(hours=USERNAME_BONUS_INTERVAL_HOURS)
async def username_bonus_loop() -> None:
    if _bot is None or not USERNAME_BONUS_CHANNEL_ID:
        return
    channel = _bot.get_channel(USERNAME_BONUS_CHANNEL_ID)
    if channel and hasattr(channel, "send"):
        await channel.send(view=UsernameView())


@username_bonus_loop.before_loop
async def _before_username_bonus() -> None:
    if _bot is not None:
        await _bot.wait_until_ready()


@tasks.loop(hours=24)
async def daily_summary_loop() -> None:
    """Post a separate daily summary to each server's submission log, then reset."""
    global daily_submissions
    if _bot is None:
        return
    date_str = datetime.now(timezone.utc).strftime("%d %B %Y")

    for guild_id, entries in list(daily_submissions["guilds"].items()):
        if not entries:
            continue
        try:
            log_channel = await resolve_submission_log_channel(int(guild_id))
            if log_channel:
                await log_channel.send(
                    embed=daily_summary_embed(entries, date_str),
                    view=CopyView(list(entries)),
                )
            else:
                LOGGER.warning(
                    "No submission log channel available for server %s", guild_id
                )
        except discord.HTTPException as exc:
            LOGGER.warning(
                "Could not post daily summary for server %s: %s", guild_id, exc
            )

    legacy_entries = daily_submissions["legacy"]
    if legacy_entries and LOG_CHANNEL_ID:
        legacy_channel = _bot.get_channel(LOG_CHANNEL_ID)
        if legacy_channel is None:
            try:
                legacy_channel = await _bot.fetch_channel(LOG_CHANNEL_ID)
            except discord.HTTPException:
                legacy_channel = None
        if legacy_channel and hasattr(legacy_channel, "send"):
            try:
                await legacy_channel.send(
                    embed=daily_summary_embed(legacy_entries, date_str),
                    view=CopyView(list(legacy_entries)),
                )
            except discord.HTTPException as exc:
                LOGGER.warning("Could not post legacy summary: %s", exc)

    daily_submissions = {"guilds": {}, "legacy": []}
    save_daily_submissions()


@daily_summary_loop.before_loop
async def _before_daily_summary() -> None:
    if _bot is not None:
        await _bot.wait_until_ready()


@tasks.loop(minutes=5)
async def self_ping_loop() -> None:
    """Optional keep-alive ping when SELF_PING_URL is configured."""
    if not SELF_PING_URL:
        return
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                SELF_PING_URL, timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                LOGGER.debug("Self-ping status: %s", resp.status)
    except Exception as exc:
        LOGGER.warning("Self-ping failed: %s", exc)


@self_ping_loop.before_loop
async def _before_self_ping() -> None:
    if _bot is not None:
        await _bot.wait_until_ready()


# ── Registration & lifecycle hooks ─────────────────────────────────────
def register_lookout(bot: "Bot") -> None:
    """Attach all LookOut prefix commands, slash commands, and persistent views."""
    global _bot
    _bot = bot

    bot.add_view(UsernameView())
    bot.add_view(CopySubmissionUsernameView())

    @bot.command(name="assist")
    @commands.check(lookout_prefix_check)
    async def assist_prefix(ctx: commands.Context, user: discord.Member) -> None:
        await ctx.send(embed=giveaway_embed(user), view=StartVerificationView())

    @bot.command(name="rules")
    @commands.check(lookout_prefix_check)
    async def rules_prefix(ctx: commands.Context) -> None:
        await ctx.send(embed=chat_rules_embed())

    @bot.command(name="bonus")
    @commands.check(lookout_prefix_check)
    async def bonus_prefix(ctx: commands.Context) -> None:
        msg = await ctx.send(view=UsernameView())
        save_bonus_msg(ctx.channel.id, msg.id)

    @bot.command(name="summary")
    @commands.check(lookout_prefix_check)
    @commands.has_permissions(administrator=True)
    async def summary_prefix(ctx: commands.Context) -> None:
        date_str = datetime.now(timezone.utc).strftime("%d %B %Y")
        entries = guild_submissions(ctx.guild.id)  # type: ignore[union-attr]
        await ctx.send(
            embed=daily_summary_embed(entries, date_str),
            view=CopyView(list(entries)),
        )

    @bot.command(name="lockcat", aliases=["lockat"])
    @commands.check(lookout_prefix_check)
    @commands.has_permissions(administrator=True)
    async def lockcat_prefix(ctx: commands.Context) -> None:
        if not ctx.guild or not ctx.guild.categories:
            await ctx.send("❌ No categories found in this server.")
            return
        embed = discord.Embed(
            title="🔒 Lock Category",
            description="Select a category to hide from @everyone.",
            color=0xE74C3C,
        )
        await ctx.send(embed=embed, view=CategorySelectView(ctx.guild, "lock"))

    @bot.command(name="unlockcat")
    @commands.check(lookout_prefix_check)
    @commands.has_permissions(administrator=True)
    async def unlockcat_prefix(ctx: commands.Context) -> None:
        if not ctx.guild or not ctx.guild.categories:
            await ctx.send("❌ No categories found in this server.")
            return
        embed = discord.Embed(
            title="🔓 Unlock Category",
            description="Select a category to restore visibility for @everyone.",
            color=0x2ECC71,
        )
        await ctx.send(embed=embed, view=CategorySelectView(ctx.guild, "unlock"))

    @bot.command(name="lockall")
    @commands.check(lookout_prefix_check)
    @commands.has_permissions(administrator=True)
    async def lockall_prefix(
        ctx: commands.Context, *, reason: str = "No reason provided"
    ) -> None:
        everyone = ctx.guild.default_role  # type: ignore[union-attr]
        locked, failed = 0, 0
        for channel in ctx.guild.text_channels:  # type: ignore[union-attr]
            try:
                await channel.set_permissions(
                    everyone,
                    send_messages=False,
                    reason=f"Lockdown by {ctx.author} — {reason}",
                )
                locked += 1
            except discord.HTTPException:
                failed += 1
        embed = discord.Embed(
            title="🔒 Server Locked Down",
            description=f"**{locked}** channel(s) locked.\n**Reason:** {reason}",
            color=0xE74C3C,
        )
        if failed:
            embed.set_footer(
                text=f"⚠️ {failed} channel(s) could not be locked (missing permissions)"
            )
        await ctx.send(embed=embed)

    @bot.command(name="unlockall")
    @commands.check(lookout_prefix_check)
    @commands.has_permissions(administrator=True)
    async def unlockall_prefix(
        ctx: commands.Context, *, reason: str = "No reason provided"
    ) -> None:
        everyone = ctx.guild.default_role  # type: ignore[union-attr]
        unlocked, failed = 0, 0
        for channel in ctx.guild.text_channels:  # type: ignore[union-attr]
            try:
                await channel.set_permissions(
                    everyone,
                    send_messages=None,
                    reason=f"Unlock by {ctx.author} — {reason}",
                )
                unlocked += 1
            except discord.HTTPException:
                failed += 1
        embed = discord.Embed(
            title="🔓 Server Unlocked",
            description=f"**{unlocked}** channel(s) unlocked.\n**Reason:** {reason}",
            color=0x2ECC71,
        )
        if failed:
            embed.set_footer(
                text=f"⚠️ {failed} channel(s) could not be unlocked (missing permissions)"
            )
        await ctx.send(embed=embed)

    @bot.command(name="ping")
    @commands.check(lookout_prefix_check)
    async def ping_prefix(ctx: commands.Context) -> None:
        latency = round(bot.latency * 1000)
        await ctx.send(
            embed=discord.Embed(
                description=f"🏓 Pong! `{latency}ms`", color=0x2ECC71
            )
        )

    @bot.command(name="help")
    @commands.check(lookout_prefix_check)
    async def help_prefix(ctx: commands.Context) -> None:
        await ctx.send(embed=build_help_embed())

    @bot.tree.command(name="help", description="Show the bot command list")
    async def help_slash(interaction: discord.Interaction) -> None:
        if not await ensure_allowed_guild(interaction):
            return
        await interaction.response.send_message(
            embed=build_help_embed(), ephemeral=True
        )

    @bot.tree.command(
        name="assist", description="Send giveaway claim embed to a user"
    )
    @app_commands.describe(user="User to tag in the giveaway claim embed")
    async def assist_slash(
        interaction: discord.Interaction, user: discord.Member
    ) -> None:
        if not await ensure_allowed_guild(interaction):
            return
        await interaction.response.send_message(
            embed=giveaway_embed(user), view=StartVerificationView()
        )

    @bot.tree.command(
        name="setsubmissionchannel",
        description="Set or reset this server's username submission log channel",
    )
    @app_commands.describe(
        channel="Text channel for username submission logs; omit to use the legacy default"
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def set_submission_channel_slash(
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if not await ensure_allowed_guild(interaction):
            return
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if channel is not None:
            if channel.guild.id != guild.id:
                await interaction.response.send_message(
                    "❌ Choose a text channel from this server.",
                    ephemeral=True,
                )
                return

            bot_member = guild.me
            if bot_member:
                permissions = channel.permissions_for(bot_member)
                if not permissions.send_messages or not permissions.embed_links:
                    await interaction.response.send_message(
                        "❌ I need permission to send messages and embeds in that channel.",
                        ephemeral=True,
                    )
                    return

            submission_channel_overrides[str(guild.id)] = channel.id
            save_submission_channel_overrides()
            DB.set_guild_setting(guild.id, SUBMISSION_LOG_CHANNEL_KEY, channel.id)
            await interaction.response.send_message(
                f"✅ Username submissions for **{guild.name}** will be logged in {channel.mention}.",
                ephemeral=True,
            )
            return

        submission_channel_overrides.pop(str(guild.id), None)
        save_submission_channel_overrides()
        DB.set_guild_setting(guild.id, SUBMISSION_LOG_CHANNEL_KEY, None)
        if LOG_CHANNEL_ID:
            fallback_message = (
                f"Username submissions will use the legacy default channel <#{LOG_CHANNEL_ID}>."
            )
        else:
            fallback_message = (
                "No default log channel is configured, so submissions will remain "
                "unavailable until a channel is set."
            )
        await interaction.response.send_message(
            f"✅ The server-specific log channel was reset. {fallback_message}",
            ephemeral=True,
        )


def start_lookout_loops() -> None:
    loops = [chat_rules_loop, username_bonus_loop, daily_summary_loop]
    if SELF_PING_URL:
        loops.append(self_ping_loop)
    for loop in loops:
        if not loop.is_running():
            loop.start()


async def handle_lookout_ready(bot: "Bot") -> None:
    """Log LookOut readiness details and reconcile the saved bonus panel."""
    submission_channel = await resolve_submission_log_channel(ALLOWED_GUILD_ID)
    if submission_channel:
        LOGGER.info(
            "Username submissions will be sent to #%s (%s).",
            getattr(submission_channel, "name", "unknown"),
            submission_channel.id,
        )
    else:
        LOGGER.warning("Username submission log channel could not be resolved.")

    submission_guild = bot.get_guild(ALLOWED_GUILD_ID)
    if submission_guild is None:
        LOGGER.warning(
            "Configured LookOut guild %d is not currently available to the bot.",
            ALLOWED_GUILD_ID,
        )
        return

    submission_role = submission_guild.get_role(SUBMISSION_ROLE_ID)
    if submission_role is None:
        LOGGER.warning(
            "Submission role %d was not found in the configured server.",
            SUBMISSION_ROLE_ID,
        )
    elif (
        submission_guild.me is None
        or not submission_guild.me.guild_permissions.manage_roles
    ):
        LOGGER.warning(
            "Missing Manage Roles permission; automatic submission-role assignment will fail."
        )
    elif submission_role >= submission_guild.me.top_role:
        LOGGER.warning(
            "Submission role is at or above the bot role; automatic role assignment will fail."
        )
    else:
        LOGGER.info(
            "Automatic submission role assignment enabled: %s (%d).",
            submission_role.name,
            submission_role.id,
        )

    saved = load_bonus_msg()
    if not saved:
        LOGGER.info(
            "No saved bonus panel — use %sbonus in the configured server to post one.",
            LOOKOUT_PREFIX,
        )
        return

    channel = bot.get_channel(saved["channel_id"])
    if channel is None:
        try:
            channel = await bot.fetch_channel(saved["channel_id"])
        except discord.NotFound:
            clear_bonus_msg()
            return
        except discord.HTTPException as exc:
            LOGGER.warning("Bonus panel channel check failed: %s", exc)
            return

    try:
        if hasattr(channel, "fetch_message"):
            message = await channel.fetch_message(saved["message_id"])  # type: ignore[attr-defined]
            await message.edit(content=None, embed=None, view=UsernameView())
            LOGGER.info("Updated saved bonus panel message %s.", saved["message_id"])
    except discord.NotFound:
        if hasattr(channel, "send"):
            msg = await channel.send(view=UsernameView())  # type: ignore[union-attr]
            save_bonus_msg(channel.id, msg.id)
            LOGGER.info(
                "Submission menu reposted to #%s.",
                getattr(channel, "name", saved["channel_id"]),
            )
        else:
            clear_bonus_msg()
    except discord.HTTPException as exc:
        LOGGER.warning("Bonus panel check failed: %s", exc)
