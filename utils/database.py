import datetime
import json
import os
import tempfile


DATA_FILE = os.getenv("BOT_DATA_FILE", "data/bot_data.json")


def _empty_data() -> dict:
    return {
        "guild_settings": {},
        "ai_contexts": {},
        "warnings": {},
    }


def _load_data() -> dict:
    if not os.path.exists(DATA_FILE):
        return _empty_data()

    try:
        with open(DATA_FILE, "r", encoding="utf-8") as data_file:
            data = json.load(data_file)
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Could not read bot data file {DATA_FILE}: {error}") from error

    if not isinstance(data, dict):
        raise RuntimeError(f"Bot data file {DATA_FILE} must contain a JSON object.")

    defaults = _empty_data()
    for section in defaults:
        data.setdefault(section, {})
        if not isinstance(data[section], dict):
            raise RuntimeError(f"Bot data section {section!r} in {DATA_FILE} must be an object.")
    return data


def _json_default(value):
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _save_data() -> None:
    directory = os.path.dirname(os.path.abspath(DATA_FILE))
    os.makedirs(directory, exist_ok=True)
    file_descriptor, temporary_path = tempfile.mkstemp(
        prefix=".bot_data_",
        suffix=".tmp",
        dir=directory,
        text=True,
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as data_file:
            json.dump(_data, data_file, ensure_ascii=False, indent=2, default=_json_default)
            data_file.write("\n")
        os.replace(temporary_path, DATA_FILE)
    except Exception:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
        raise


_data = _load_data()


class DB:
    """Persistent local JSON storage for server settings, AI context, and warnings."""

    @staticmethod
    def get_guild_settings(guild_id: int) -> dict:
        return _data["guild_settings"].get(str(guild_id), {})

    @staticmethod
    def set_guild_setting(guild_id: int, key: str, value) -> bool:
        settings = _data["guild_settings"].setdefault(str(guild_id), {})
        settings[key] = value
        _save_data()
        return True

    @staticmethod
    def get_prefix(guild_id: int, default: str = ",") -> str:
        return DB.get_guild_settings(guild_id).get("prefix", default)

    @staticmethod
    def get_personality(guild_id: int, default: str = "friendly") -> str:
        return DB.get_guild_settings(guild_id).get("personality", default)

    @staticmethod
    def get_ai_channels(guild_id: int) -> list:
        return DB.get_guild_settings(guild_id).get("ai_channels", [])

    @staticmethod
    def toggle_ai_channel(guild_id: int, channel_id: int) -> bool:
        """Returns True if AI was enabled, False if disabled."""
        channels = list(DB.get_ai_channels(guild_id))
        if channel_id in channels:
            channels.remove(channel_id)
            enabled = False
        else:
            channels.append(channel_id)
            enabled = True
        DB.set_guild_setting(guild_id, "ai_channels", channels)
        return enabled

    @staticmethod
    def _ctx_key(user_id: int, guild_id: int) -> str:
        return f"{guild_id}:{user_id}"

    @staticmethod
    def get_context(user_id: int, guild_id: int) -> list:
        return _data["ai_contexts"].get(DB._ctx_key(user_id, guild_id), [])

    @staticmethod
    def save_context(user_id: int, guild_id: int, messages: list):
        _data["ai_contexts"][DB._ctx_key(user_id, guild_id)] = messages
        _save_data()

    @staticmethod
    def clear_context(user_id: int, guild_id: int):
        _data["ai_contexts"].pop(DB._ctx_key(user_id, guild_id), None)
        _save_data()

    @staticmethod
    def _warn_key(guild_id: int, user_id: int) -> str:
        return f"{guild_id}:{user_id}"

    @staticmethod
    def add_warning(guild_id: int, user_id: int, moderator_id: int, reason: str):
        key = DB._warn_key(guild_id, user_id)
        entry = {
            "guild_id": guild_id,
            "user_id": user_id,
            "moderator_id": moderator_id,
            "reason": reason,
            "timestamp": datetime.datetime.now(datetime.timezone.utc),
        }
        _data["warnings"].setdefault(key, []).append(entry)
        _save_data()

    @staticmethod
    def get_warnings(guild_id: int, user_id: int) -> list:
        key = DB._warn_key(guild_id, user_id)
        entries = _data["warnings"].get(key, [])
        warnings = []
        for entry in entries:
            warning = dict(entry)
            timestamp = warning.get("timestamp")
            if isinstance(timestamp, str):
                warning["timestamp"] = datetime.datetime.fromisoformat(timestamp)
            warnings.append(warning)
        return warnings

    @staticmethod
    def clear_warnings(guild_id: int, user_id: int):
        _data["warnings"].pop(DB._warn_key(guild_id, user_id), None)
        _save_data()
