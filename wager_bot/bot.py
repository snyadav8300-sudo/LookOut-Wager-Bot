from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .data import (
    SheetDataError,
    WagerDataService,
    WagerSnapshot,
    format_currency,
)
from .disclaimer import (
    DisclaimerConfig,
    disclaimer_embed,
    disclaimer_view,
    is_managed_disclaimer_message,
)
from .lookout import (
    LOOKOUT_PREFIX,
    handle_lookout_ready,
    register_lookout,
    start_lookout_loops,
)
from .storage import DisclaimerStateStore, ServerSetupStore

if TYPE_CHECKING:
    from discord.types.interactions import Interaction

LOGGER = logging.getLogger("wager_bot")
WAGER_PREFIX = "!"
PAGE_SIZE = 25
MAX_LEADERBOARD_SIZE = 100


def wager_prefix_check(ctx: commands.Context) -> bool:
    """Restrict wager prefix commands to '!' (available in any server)."""
    return ctx.prefix == WAGER_PREFIX


def leaderboard_embed(
    snapshot: WagerSnapshot, page: int = 0, limit: int = 100
) -> discord.Embed:
    users = snapshot.users[: min(limit, MAX_LEADERBOARD_SIZE)]
    total_pages = max((len(users) + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    visible = users[start : start + PAGE_SIZE]

    lines = [
        f"**#{start + index} {user.username}** - Wager {format_currency(user.total_wagered)}"
        for index, user in enumerate(visible, start=1)
    ]
    if not lines:
        lines = ["No wagers have been recorded yet."]

    embed = discord.Embed(
        title="Wager Leaderboard",
        description="\n".join(lines),
        colour=discord.Colour.blurple(),
    )
    embed.set_footer(
        text=(
            f"Page {page + 1}/{total_pages} • Top {len(users)} users • "
            f"{snapshot.wager_count} wagers • refreshes every 3 hours"
        )
    )
    return embed


class LeaderboardView(discord.ui.View):
    def __init__(
        self,
        bot: "WagerLeaderboardBot",
        snapshot: WagerSnapshot,
        owner_id: int,
        page: int = 0,
        limit: int = 100,
    ):
        super().__init__(timeout=900)
        self.bot = bot
        self.snapshot = snapshot
        self.owner_id = owner_id
        self.page = page
        self.limit = min(limit, MAX_LEADERBOARD_SIZE)
        self._sync_buttons()

    def _page_count(self) -> int:
        return max(
            (min(len(self.snapshot.users), self.limit) + PAGE_SIZE - 1) // PAGE_SIZE,
            1,
        )

    def _sync_buttons(self) -> None:
        self.previous.disabled = self.page <= 0
        self.next.disabled = self.page >= self._page_count() - 1

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the person who opened this leaderboard can use its buttons.",
                ephemeral=True,
            )
            return False
        return True

    async def _redraw(self, interaction: Interaction) -> None:
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=leaderboard_embed(self.snapshot, self.page, self.limit),
            view=self,
        )

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: Interaction, _: discord.ui.Button) -> None:
        self.page -= 1
        await self._redraw(interaction)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.primary)
    async def next(self, interaction: Interaction, _: discord.ui.Button) -> None:
        self.page += 1
        await self._redraw(interaction)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.success)
    async def refresh(self, interaction: Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        try:
            self.snapshot = await asyncio.to_thread(self.bot.data.get_snapshot, True)
            self.page = min(self.page, self._page_count() - 1)
            self._sync_buttons()
            await interaction.edit_original_response(
                embed=leaderboard_embed(self.snapshot, self.page, self.limit),
                view=self,
            )
        except SheetDataError as exc:
            await interaction.followup.send(
                f"Could not refresh wagers: {exc}", ephemeral=True
            )


def _make_prefix_leaderboard_command(bot: "WagerLeaderboardBot") -> commands.Command:
    async def prefix_leaderboard(ctx: commands.Context) -> None:
        try:
            snapshot = await bot._load_snapshot()
            await ctx.send(
                embed=leaderboard_embed(snapshot),
                view=LeaderboardView(bot, snapshot, ctx.author.id),
            )
        except SheetDataError as exc:
            await ctx.send(f"Unable to load the wager leaderboard: {exc}")

    return commands.Command(
        prefix_leaderboard,
        name="lb",
        help="Display the top 100 wager leaderboard.",
        checks=[wager_prefix_check],
    )


class WagerLeaderboardBot(commands.Bot):
    """Unified Discord bot combining LookOut and Sheet-Wager-Board."""

    def __init__(
        self,
        data: WagerDataService,
        setups: ServerSetupStore,
        disclaimer_state: DisclaimerStateStore | None = None,
        disclaimer_config: DisclaimerConfig | None = None,
    ):
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True
        intents.message_content = True
        super().__init__(
            command_prefix=[LOOKOUT_PREFIX, WAGER_PREFIX],
            intents=intents,
            help_command=None,
        )
        self.data = data
        self.setups = setups
        self.disclaimer_state = disclaimer_state or DisclaimerStateStore()
        self.disclaimer_config = (
            disclaimer_config or DisclaimerConfig.from_environment()
        )
        self._disclaimer_reconciled = False
        self._disclaimer_channel_error_logged = False
        self._disclaimer_lock = asyncio.Lock()
        self.add_command(_make_prefix_leaderboard_command(self))
        self._lookout_registered = False

    async def setup_hook(self) -> None:
        for command in (
            self.leaderboard,
            self.setup_leaderboard,
            self.wager_stats,
            self.refresh_wagers,
            self.top_wagers,
        ):
            command.binding = self
            self.tree.add_command(command)

        if not self._lookout_registered:
            register_lookout(self)
            self._lookout_registered = True

        synced = await self.tree.sync()
        LOGGER.info("Synced %d slash commands.", len(synced))

        if not self.update_scheduled_messages.is_running():
            self.update_scheduled_messages.start()
        if self.disclaimer_config.enabled and not self.process_disclaimer.is_running():
            self.process_disclaimer.start()
            LOGGER.info(
                "Server disclaimer scheduler enabled for channel %d.",
                self.disclaimer_config.channel_id,
            )
        elif not self.disclaimer_config.enabled:
            LOGGER.info("Server disclaimer scheduler is disabled.")

        start_lookout_loops()

    async def on_ready(self) -> None:
        if self.user:
            LOGGER.info("Logged in as %s (%s)", self.user, self.user.id)
        await handle_lookout_ready(self)

    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ) -> None:
        if isinstance(error, (commands.CommandNotFound, commands.CheckFailure)):
            return
        if isinstance(error, commands.MissingPermissions):
            await ctx.send(
                embed=discord.Embed(
                    description="❌ You need **Administrator** permission to use this command.",
                    color=0xE74C3C,
                )
            )
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(
                embed=discord.Embed(
                    description=f"❌ Missing argument: `{error.param.name}`",
                    color=0xE74C3C,
                )
            )
        elif isinstance(error, commands.BadArgument):
            await ctx.send(
                embed=discord.Embed(
                    description="❌ Invalid argument provided.",
                    color=0xE74C3C,
                )
            )
        else:
            LOGGER.exception("Command %r failed: %s", ctx.command, error)
            await ctx.send(
                embed=discord.Embed(
                    description=f"❌ Something went wrong: `{error}`",
                    color=0xE74C3C,
                )
            )

    async def _get_disclaimer_channel(self) -> discord.abc.Messageable:
        channel = self.get_channel(self.disclaimer_config.channel_id)
        if channel is None:
            channel = await self.fetch_channel(self.disclaimer_config.channel_id)
        if not isinstance(channel, discord.abc.Messageable):
            raise TypeError("Configured disclaimer channel cannot receive messages.")
        return channel

    async def _recover_disclaimer_state(
        self, channel: discord.abc.Messageable, state: dict[str, int | float]
    ) -> dict[str, int | float]:
        if self.user is None or not hasattr(channel, "history"):
            return state

        cutoff = discord.utils.utcnow() - timedelta(
            seconds=self.disclaimer_config.delete_after_seconds
        )
        matches: list[discord.Message] = []
        async for message in channel.history(limit=100, after=cutoff):  # type: ignore[attr-defined]
            if is_managed_disclaimer_message(message, self.user.id):
                matches.append(message)

        if not matches:
            return state

        matches.sort(key=lambda message: message.created_at, reverse=True)
        latest = matches[0]
        for duplicate in matches[1:]:
            try:
                await duplicate.delete()
                LOGGER.warning("Deleted duplicate disclaimer message %d.", duplicate.id)
            except (discord.NotFound, discord.Forbidden):
                LOGGER.warning(
                    "Could not delete duplicate disclaimer message %d.", duplicate.id
                )

        sent_at = latest.created_at.timestamp()
        state["active_message_id"] = latest.id
        state["sent_at"] = sent_at
        state.setdefault(
            "next_send_at", sent_at + self.disclaimer_config.interval_seconds
        )
        self.disclaimer_state.save(state)
        return state

    async def _process_disclaimer(self) -> None:
        if self.user is None:
            return

        try:
            channel = await self._get_disclaimer_channel()
        except (discord.NotFound, discord.Forbidden, TypeError) as exc:
            if not self._disclaimer_channel_error_logged:
                LOGGER.warning(
                    "Could not access configured disclaimer channel %d (%s). "
                    "Set a valid DISCLAIMER_CHANNEL_ID or set DISCLAIMER_ENABLED=false. "
                    "Suppressing repeat logs until access recovers.",
                    self.disclaimer_config.channel_id,
                    exc,
                )
                self._disclaimer_channel_error_logged = True
            return
        except discord.HTTPException:
            LOGGER.exception(
                "Temporary HTTP error accessing configured disclaimer channel %d.",
                self.disclaimer_config.channel_id,
            )
            return

        if self._disclaimer_channel_error_logged:
            LOGGER.info(
                "Recovered access to disclaimer channel %d.",
                self.disclaimer_config.channel_id,
            )
            self._disclaimer_channel_error_logged = False

        state = self.disclaimer_state.load()
        if not self._disclaimer_reconciled:
            state = await self._recover_disclaimer_state(channel, state)
            self._disclaimer_reconciled = True

        now = time.time()
        active_message_id = state.get("active_message_id")
        if active_message_id is not None:
            try:
                active_message = await channel.fetch_message(int(active_message_id))  # type: ignore[attr-defined]
            except discord.NotFound:
                state.pop("active_message_id", None)
                state.pop("sent_at", None)
                self.disclaimer_state.save(state)
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Could not inspect disclaimer message %s.", active_message_id
                )
                return
            else:
                if not is_managed_disclaimer_message(active_message, self.user.id):
                    LOGGER.warning(
                        "Stored disclaimer message %s is not owned by this bot; leaving it untouched.",
                        active_message_id,
                    )
                    state.pop("active_message_id", None)
                    state.pop("sent_at", None)
                    self.disclaimer_state.save(state)
                else:
                    sent_at = float(
                        state.get("sent_at", active_message.created_at.timestamp())
                    )
                    if now < sent_at + self.disclaimer_config.delete_after_seconds:
                        current_embed = next(
                            (
                                embed
                                for embed in active_message.embeds
                                if embed.title == "🚨 SERVER DISCLAIMER"
                            ),
                            None,
                        )
                        if (
                            current_embed is not None
                            and current_embed.description != self.disclaimer_config.text
                        ):
                            try:
                                await active_message.edit(
                                    embed=disclaimer_embed(self.disclaimer_config),
                                    view=disclaimer_view(
                                        self.disclaimer_config,
                                        channel.guild.id,  # type: ignore[attr-defined]
                                    ),
                                )
                                LOGGER.info(
                                    "Updated active server disclaimer message %s.",
                                    active_message_id,
                                )
                            except (discord.Forbidden, discord.HTTPException):
                                LOGGER.exception(
                                    "Could not update active disclaimer message %s.",
                                    active_message_id,
                                )
                        return
                    try:
                        await active_message.delete()
                    except discord.NotFound:
                        pass
                    except (discord.Forbidden, discord.HTTPException):
                        LOGGER.exception(
                            "Could not delete expired disclaimer message %s.",
                            active_message_id,
                        )
                        return
                    state.pop("active_message_id", None)
                    state.pop("sent_at", None)
                    self.disclaimer_state.save(state)

        next_send_at = float(state.get("next_send_at", now))
        if now < next_send_at:
            return

        guild = getattr(channel, "guild", None)
        if guild is None:
            LOGGER.error(
                "Configured disclaimer channel is not attached to a server."
            )
            return

        try:
            message = await channel.send(
                embed=disclaimer_embed(self.disclaimer_config),
                view=disclaimer_view(self.disclaimer_config, guild.id),
            )
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Could not send disclaimer message.")
            return

        state["active_message_id"] = message.id
        state["sent_at"] = now
        state["next_send_at"] = now + self.disclaimer_config.interval_seconds
        self.disclaimer_state.save(state)
        LOGGER.info("Sent server disclaimer message %d.", message.id)

    @tasks.loop(seconds=30)
    async def process_disclaimer(self) -> None:
        async with self._disclaimer_lock:
            await self._process_disclaimer()

    @process_disclaimer.before_loop
    async def before_disclaimer_processing(self) -> None:
        await self.wait_until_ready()

    @staticmethod
    async def _is_admin(interaction: Interaction) -> bool:
        if not interaction.guild:
            await interaction.response.send_message(
                "This command can only be used in a server.", ephemeral=True
            )
            return False
        if (
            not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Administrator permission is required for this command.", ephemeral=True
            )
            return False
        return True

    async def _load_snapshot(self, force_refresh: bool = False) -> WagerSnapshot:
        return await asyncio.to_thread(self.data.get_snapshot, force_refresh)

    @app_commands.command(
        name="leaderboard", description="Display the top 100 wager leaderboard."
    )
    async def leaderboard(self, interaction: Interaction) -> None:
        await interaction.response.defer()
        try:
            snapshot = await self._load_snapshot()
            view = LeaderboardView(self, snapshot, interaction.user.id)
            await interaction.edit_original_response(
                embed=leaderboard_embed(snapshot), view=view
            )
        except SheetDataError as exc:
            await interaction.edit_original_response(
                content=f"Unable to load the wager leaderboard: {exc}"
            )

    @app_commands.command(
        name="setup_leaderboard",
        description="Post and automatically update the leaderboard in this channel.",
    )
    @app_commands.default_permissions(administrator=True)
    async def setup_leaderboard(self, interaction: Interaction) -> None:
        if not await self._is_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            snapshot = await self._load_snapshot()
            channel = interaction.channel
            if not isinstance(channel, discord.abc.Messageable):
                await interaction.edit_original_response(
                    content="This channel cannot receive messages."
                )
                return
            message = await channel.send(
                embed=leaderboard_embed(snapshot),
                view=LeaderboardView(self, snapshot, interaction.user.id),
            )
            self.setups.set(
                interaction.guild.id,  # type: ignore[union-attr]
                channel.id,  # type: ignore[union-attr]
                message.id,
                interaction.user.id,
            )
            await interaction.edit_original_response(
                content=(
                    "Automatic leaderboard updates are set up in this channel. "
                    "The message refreshes every 3 hours."
                )
            )
        except SheetDataError as exc:
            await interaction.edit_original_response(
                content=f"Unable to set up the leaderboard: {exc}"
            )
        except discord.Forbidden:
            await interaction.edit_original_response(
                content="I need permission to send messages and use embeds in this channel."
            )

    @app_commands.command(
        name="wager_stats", description="Show your personal wager statistics."
    )
    async def wager_stats(self, interaction: Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            snapshot = await self._load_snapshot()
            user_id = str(interaction.user.id)
            stats = next(
                (user for user in snapshot.users if user.user_id == user_id), None
            )
            if stats is None:
                stats = next(
                    (
                        user
                        for user in snapshot.users
                        if user.username.casefold() == interaction.user.name.casefold()
                    ),
                    None,
                )
            if stats is None:
                await interaction.edit_original_response(
                    content="No wagers were found for your Discord ID or username."
                )
                return
            embed = discord.Embed(
                title=f"Wager stats for {stats.username}",
                colour=discord.Colour.green(),
            )
            embed.add_field(
                name="Total wagered", value=format_currency(stats.total_wagered)
            )
            embed.add_field(name="Number of wagers", value=str(stats.wager_count))
            embed.add_field(
                name="Average wager", value=format_currency(stats.average_wager)
            )
            await interaction.edit_original_response(embed=embed)
        except SheetDataError as exc:
            await interaction.edit_original_response(
                content=f"Unable to load wager stats: {exc}"
            )

    @app_commands.command(
        name="refresh_wagers", description="Refresh wager data from Google Sheets."
    )
    @app_commands.default_permissions(administrator=True)
    async def refresh_wagers(self, interaction: Interaction) -> None:
        if not await self._is_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            snapshot = await self._load_snapshot(True)
            await interaction.edit_original_response(
                content=(
                    f"Refreshed {len(snapshot.users)} users and "
                    f"{snapshot.wager_count} wagers from the sheet."
                )
            )
        except SheetDataError as exc:
            await interaction.edit_original_response(
                content=f"Unable to refresh wagers: {exc}"
            )

    @app_commands.command(
        name="top_wagers", description="Show a custom number of top wagers."
    )
    @app_commands.describe(count="Number of users to show, from 1 to 100.")
    async def top_wagers(
        self, interaction: Interaction, count: app_commands.Range[int, 1, 100] = 10
    ) -> None:
        await interaction.response.defer()
        try:
            snapshot = await self._load_snapshot()
            view = LeaderboardView(self, snapshot, interaction.user.id, limit=count)
            await interaction.edit_original_response(
                embed=leaderboard_embed(snapshot, limit=count), view=view
            )
        except SheetDataError as exc:
            await interaction.edit_original_response(
                content=f"Unable to load top wagers: {exc}"
            )

    @tasks.loop(hours=3)
    async def update_scheduled_messages(self) -> None:
        setups = self.setups.all()
        if not setups:
            return
        try:
            snapshot = await self._load_snapshot()
        except SheetDataError:
            LOGGER.exception("Scheduled wager refresh failed.")
            return

        for guild_id, setup in setups.items():
            try:
                channel = self.get_channel(setup["channel_id"]) or await self.fetch_channel(
                    setup["channel_id"]
                )
                message = await channel.fetch_message(setup["message_id"])  # type: ignore[attr-defined]
                await message.edit(
                    embed=leaderboard_embed(snapshot),
                    view=LeaderboardView(self, snapshot, setup["owner_id"]),
                )
            except (discord.NotFound, discord.Forbidden):
                LOGGER.warning(
                    "Could not update scheduled leaderboard for guild %s.", guild_id
                )
            except Exception:
                LOGGER.exception(
                    "Unexpected scheduled update failure for guild %s.", guild_id
                )

    @update_scheduled_messages.before_loop
    async def before_scheduled_updates(self) -> None:
        await self.wait_until_ready()
