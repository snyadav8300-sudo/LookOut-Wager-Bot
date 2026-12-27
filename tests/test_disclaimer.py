import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from wager_bot.disclaimer import (
    DISCLAIMER_MARKER,
    DISCLAIMER_TITLE,
    DisclaimerConfig,
    disclaimer_embed,
    disclaimer_view,
    is_managed_disclaimer_message,
)
from wager_bot.storage import DisclaimerStateStore


class DisclaimerTests(unittest.TestCase):
    def test_default_embed_is_red_and_has_ticket_button(self):
        config = DisclaimerConfig()
        embed = disclaimer_embed(config)
        view = disclaimer_view(config, guild_id=987654321)

        self.assertEqual(embed.title, DISCLAIMER_TITLE)
        self.assertEqual(embed.colour.value, 0xFF0000)
        self.assertIn("**This is a community server.**", embed.description)
        self.assertIn("> Repeatedly pinging staff", embed.description)
        self.assertEqual(embed.footer.text, DISCLAIMER_MARKER)
        self.assertEqual(len(view.children), 1)
        button = view.children[0]
        self.assertEqual(button.label, "🎫 Open Support Ticket")
        self.assertEqual(button.url, "https://discord.com/channels/987654321/1410326670463995904")

    def test_custom_text_and_disabled_configuration_are_supported(self):
        with patch.dict(
            os.environ,
            {
                "DISCLAIMER_ENABLED": "false",
                "DISCLAIMER_TEXT": "Custom community notice.",
            },
            clear=False,
        ):
            config = DisclaimerConfig.from_environment()

        self.assertFalse(config.enabled)
        self.assertEqual(config.text, "Custom community notice.")

    def test_only_this_bot_owns_managed_disclaimer_messages(self):
        managed = SimpleNamespace(
            author=SimpleNamespace(id=42),
            embeds=[
                SimpleNamespace(
                    title=DISCLAIMER_TITLE,
                    footer=SimpleNamespace(text=DISCLAIMER_MARKER),
                )
            ],
        )
        other_bot = SimpleNamespace(
            author=SimpleNamespace(id=99),
            embeds=managed.embeds,
        )
        unrelated = SimpleNamespace(
            author=SimpleNamespace(id=42),
            embeds=[SimpleNamespace(title="Other notice", footer=None)],
        )

        self.assertTrue(is_managed_disclaimer_message(managed, 42))
        self.assertFalse(is_managed_disclaimer_message(other_bot, 42))
        self.assertFalse(is_managed_disclaimer_message(unrelated, 42))

    def test_disclaimer_state_store_persists_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "disclaimer.json")
            store = DisclaimerStateStore(path)
            state = {"active_message_id": 123, "sent_at": 100.5, "next_send_at": 7300.5}
            store.save(state)

            self.assertEqual(store.load(), state)


if __name__ == "__main__":
    unittest.main()