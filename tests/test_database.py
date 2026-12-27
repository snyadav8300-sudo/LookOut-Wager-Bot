import json
import os
import tempfile
import unittest
from unittest.mock import patch

from utils import database


class LocalDatabasePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_file_patch = patch.object(
            database,
            "DATA_FILE",
            os.path.join(self.temp_dir.name, "bot_data.json"),
        )
        self.data_file_patch.start()
        self.previous_data = database._data
        database._data = database._empty_data()

    def tearDown(self):
        database._data = self.previous_data
        self.data_file_patch.stop()
        self.temp_dir.cleanup()

    def reload_data(self):
        database._data = database._load_data()

    def test_guild_settings_persist_across_reload(self):
        database.DB.set_guild_setting(123, "prefix", "!")
        database.DB.set_guild_setting(123, "welcome_channel", 456)

        self.reload_data()

        self.assertEqual(database.DB.get_prefix(123), "!")
        self.assertEqual(database.DB.get_guild_settings(123)["welcome_channel"], 456)

    def test_ai_channel_and_context_data_persist_across_reload(self):
        self.assertTrue(database.DB.toggle_ai_channel(123, 456))
        database.DB.save_context(789, 123, [{"role": "user", "content": "hello"}])

        self.reload_data()

        self.assertEqual(database.DB.get_ai_channels(123), [456])
        self.assertEqual(
            database.DB.get_context(789, 123),
            [{"role": "user", "content": "hello"}],
        )

    def test_warning_timestamps_round_trip_and_clear_persists(self):
        database.DB.add_warning(123, 789, 321, "Test reason")
        warning = database.DB.get_warnings(123, 789)[0]
        self.assertEqual(warning["reason"], "Test reason")
        self.assertIsNotNone(warning["timestamp"].tzinfo)

        self.reload_data()
        self.assertEqual(database.DB.get_warnings(123, 789)[0]["reason"], "Test reason")

        database.DB.clear_warnings(123, 789)
        self.reload_data()
        self.assertEqual(database.DB.get_warnings(123, 789), [])

    def test_corrupt_storage_fails_with_a_clear_error(self):
        with open(database.DATA_FILE, "w", encoding="utf-8") as data_file:
            data_file.write("{broken json")

        with self.assertRaisesRegex(RuntimeError, "Could not read bot data file"):
            database._load_data()

    def test_saved_data_is_plain_json(self):
        database.DB.set_guild_setting(123, "prefix", "!")

        with open(database.DATA_FILE, encoding="utf-8") as data_file:
            saved = json.load(data_file)

        self.assertEqual(saved["guild_settings"]["123"]["prefix"], "!")


if __name__ == "__main__":
    unittest.main()
