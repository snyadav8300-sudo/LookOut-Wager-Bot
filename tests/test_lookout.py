import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from wager_bot import lookout
from wager_bot.bot import wager_prefix_check


class HelpAndAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_help_embed_lists_lookout_and_wager_commands(self):
        embed = lookout.build_help_embed()
        field_names = [field.name for field in embed.fields]
        self.assertIn("`,assist @user` / `/assist user`", field_names)
        self.assertIn("`/setsubmissionchannel [#channel]`", field_names)
        self.assertIn("`,help` / `/help`", field_names)
        self.assertIn("`!lb` / `/leaderboard` / `/top_wagers`", field_names)
        self.assertIn("`/wager_stats`", field_names)

    def test_lookout_prefix_check_scoped_to_comma_and_allowed_guild(self):
        allowed = SimpleNamespace(
            prefix=",", guild=SimpleNamespace(id=lookout.ALLOWED_GUILD_ID)
        )
        other_guild = SimpleNamespace(prefix=",", guild=SimpleNamespace(id=999))
        wrong_prefix = SimpleNamespace(
            prefix="!", guild=SimpleNamespace(id=lookout.ALLOWED_GUILD_ID)
        )
        dm = SimpleNamespace(prefix=",", guild=None)

        self.assertTrue(lookout.lookout_prefix_check(allowed))
        self.assertFalse(lookout.lookout_prefix_check(other_guild))
        self.assertFalse(lookout.lookout_prefix_check(wrong_prefix))
        self.assertFalse(lookout.lookout_prefix_check(dm))

    def test_wager_prefix_check_allows_bang_in_any_guild(self):
        self.assertTrue(
            wager_prefix_check(SimpleNamespace(prefix="!", guild=SimpleNamespace(id=1)))
        )
        self.assertTrue(wager_prefix_check(SimpleNamespace(prefix="!", guild=None)))
        self.assertFalse(
            wager_prefix_check(SimpleNamespace(prefix=",", guild=SimpleNamespace(id=1)))
        )

    async def test_ensure_allowed_guild_blocks_other_servers(self):
        allowed = SimpleNamespace(
            guild_id=lookout.ALLOWED_GUILD_ID,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        blocked = SimpleNamespace(
            guild_id=999,
            response=SimpleNamespace(send_message=AsyncMock()),
        )

        self.assertTrue(await lookout.ensure_allowed_guild(allowed))
        allowed.response.send_message.assert_not_awaited()

        self.assertFalse(await lookout.ensure_allowed_guild(blocked))
        blocked.response.send_message.assert_awaited_once()
        self.assertTrue(blocked.response.send_message.await_args.kwargs["ephemeral"])


class UsernameModalFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user_id = 123456
        self.guild_id = 654321
        lookout.cooldowns = {}
        lookout.daily_submissions = {"guilds": {}, "legacy": []}
        self.save_cooldowns_patch = patch.object(lookout, "save_cooldowns", Mock())
        self.save_daily_patch = patch.object(lookout, "save_daily_submissions", Mock())
        self.save_cooldowns_mock = self.save_cooldowns_patch.start()
        self.save_daily_mock = self.save_daily_patch.start()
        self.addCleanup(self.save_cooldowns_patch.stop)
        self.addCleanup(self.save_daily_patch.stop)

        self.channel = SimpleNamespace(send=AsyncMock())
        self.role = SimpleNamespace(id=lookout.SUBMISSION_ROLE_ID)
        self.guild = SimpleNamespace(
            id=self.guild_id,
            get_role=Mock(return_value=self.role),
        )
        self.resolve_channel = AsyncMock(return_value=self.channel)
        self.resolve_channel_patch = patch.object(
            lookout, "resolve_submission_log_channel", self.resolve_channel
        )
        self.resolve_channel_patch.start()
        self.addCleanup(self.resolve_channel_patch.stop)

    def make_interaction(self):
        response = SimpleNamespace(
            send_message=AsyncMock(),
            defer=AsyncMock(),
        )
        followup = SimpleNamespace(send=AsyncMock())
        user = SimpleNamespace(
            id=self.user_id,
            mention=f"<@{self.user_id}>",
            add_roles=AsyncMock(),
        )
        return SimpleNamespace(
            guild_id=self.guild_id,
            guild=self.guild,
            user=user,
            response=response,
            followup=followup,
        )

    async def submit(self, username="sample_username", interaction=None):
        modal = lookout.UsernameModal()
        modal.username._value = username
        interaction = interaction or self.make_interaction()
        await modal.on_submit(interaction)
        return interaction

    async def test_valid_submission_is_logged_once_before_success_response(self):
        events = []
        self.channel.send.side_effect = lambda **kwargs: events.append("log")
        interaction = self.make_interaction()
        interaction.followup.send.side_effect = lambda *args, **kwargs: events.append(
            "followup"
        )

        await self.submit(interaction=interaction)

        self.assertEqual(self.channel.send.await_count, 1)
        logged_embed = self.channel.send.await_args.kwargs["embed"]
        self.assertEqual(logged_embed.fields[0].name, "Username")
        self.assertIn("sample_username", logged_embed.fields[0].value)
        self.assertIn(interaction.user.mention, logged_embed.fields[1].value)
        view = self.channel.send.await_args.kwargs["view"]
        self.assertIsNone(view.timeout)
        self.assertEqual(view.children[0].custom_id, "submission:copy_username")
        self.assertEqual(events, ["log", "followup"])
        interaction.user.add_roles.assert_awaited_once_with(
            self.role,
            reason="Submitted a username",
        )
        self.assertIn(
            "submission role has been assigned",
            interaction.followup.send.await_args.args[0],
        )
        self.assertEqual(len(lookout.daily_submissions["guilds"][str(self.guild_id)]), 1)
        self.assertIn(str(self.user_id), lookout.cooldowns)
        self.save_cooldowns_mock.assert_called_once()
        self.save_daily_mock.assert_called_once()

    async def test_copy_button_returns_username_in_a_copyable_code_block(self):
        username = "name_with_``_backticks"
        view = lookout.CopySubmissionUsernameView()
        embed = discord.Embed()
        embed.add_field(name="Username", value=lookout.format_code_block(username))
        response = SimpleNamespace(send_message=AsyncMock())
        interaction = SimpleNamespace(
            message=SimpleNamespace(embeds=[embed]),
            response=response,
        )

        await view.copy_username.callback(interaction)

        response.send_message.assert_awaited_once_with(
            lookout.format_code_block(username),
            ephemeral=True,
        )

    async def test_submission_inside_seven_day_window_is_rejected(self):
        now = datetime.now(timezone.utc)
        lookout.cooldowns[str(self.user_id)] = (
            now - timedelta(days=lookout.RESUBMISSION_COOLDOWN_DAYS) + timedelta(seconds=1)
        ).isoformat()
        interaction = await self.submit()

        self.channel.send.assert_not_awaited()
        self.resolve_channel.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()
        self.assertIn(
            "only submit once every 7 days",
            interaction.response.send_message.await_args.args[0],
        )
        interaction.response.defer.assert_not_awaited()

    async def test_submission_is_accepted_after_seven_day_window_expires(self):
        now = datetime.now(timezone.utc)
        lookout.cooldowns[str(self.user_id)] = (
            now - timedelta(days=lookout.RESUBMISSION_COOLDOWN_DAYS) - timedelta(seconds=1)
        ).isoformat()

        await self.submit()

        self.channel.send.assert_awaited_once()
        self.assertEqual(len(lookout.daily_submissions["guilds"][str(self.guild_id)]), 1)
        self.save_cooldowns_mock.assert_called_once()

    async def test_failed_log_delivery_does_not_consume_retry_window(self):
        failure = discord.HTTPException(
            SimpleNamespace(status=500, reason="Internal Server Error"),
            "delivery failed",
        )
        self.channel.send.side_effect = [failure, None]

        failed_interaction = await self.submit()

        self.assertNotIn(str(self.user_id), lookout.cooldowns)
        self.assertEqual(lookout.daily_submissions["guilds"], {})
        self.save_cooldowns_mock.assert_not_called()
        self.save_daily_mock.assert_not_called()
        self.assertIn(
            "could not be delivered",
            failed_interaction.followup.send.await_args.args[0],
        )

        await self.submit()

        self.assertEqual(self.channel.send.await_count, 2)
        self.assertIn(str(self.user_id), lookout.cooldowns)
        self.assertEqual(len(lookout.daily_submissions["guilds"][str(self.guild_id)]), 1)
        self.save_cooldowns_mock.assert_called_once()

    async def test_missing_submission_role_is_reported_after_logging(self):
        self.guild.get_role.return_value = None
        interaction = await self.submit()

        self.channel.send.assert_awaited_once()
        interaction.user.add_roles.assert_not_awaited()
        self.assertIn(str(self.user_id), lookout.cooldowns)
        self.assertIn(
            "Configured submission role",
            interaction.followup.send.await_args.args[0],
        )


if __name__ == "__main__":
    unittest.main()
