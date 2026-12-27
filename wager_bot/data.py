from __future__ import annotations

import csv
import io
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Iterable

LOGGER = logging.getLogger("wager_bot")


class SheetDataError(RuntimeError):
    """Raised when the public sheet cannot be fetched or parsed."""


class SheetNotPublishedError(SheetDataError):
    """Raised when Google returns a web page instead of published CSV data."""


@dataclass(frozen=True)
class UserWagerStats:
    username: str
    user_id: str
    total_wagered: Decimal
    wager_count: int

    @property
    def average_wager(self) -> Decimal:
        return self.total_wagered / self.wager_count if self.wager_count else Decimal("0")


@dataclass(frozen=True)
class WagerSnapshot:
    users: tuple[UserWagerStats, ...]
    wager_count: int
    fetched_at: float
    source_url: str


def parse_currency(value: str) -> Decimal:
    """Parse common currency spellings such as '$1,234.50' or '(25.00)'."""
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("value is empty")

    negative = raw.startswith("(") and raw.endswith(")")
    if negative:
        raw = raw[1:-1]

    cleaned = re.sub(r"(?i)\b(?:usd|dollars?)\b", "", raw)
    cleaned = cleaned.replace("$", "").replace(",", "").replace(" ", "")
    cleaned = cleaned.strip()
    if not cleaned:
        raise ValueError("value is empty")

    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"'{value}' is not a valid currency amount") from exc

    return -amount if negative else amount


def format_currency(amount: Decimal) -> str:
    rounded = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"${rounded:,.2f}"


def _normalized_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.strip().lower().lstrip("\ufeff"))


_HEADER_ALIASES = {
    "username": {"username", "user", "name", "displayname"},
    "userid": {"userid", "discordid", "discorduserid", "id"},
    "wageramount": {"wageramount", "wager", "amount", "wageredamount", "wagered"},
    "timestamp": {"timestamp", "time", "date", "datetime"},
    "game": {"game", "gamename"},
}
_OPTIONAL_COLUMNS = {"userid", "timestamp", "game"}


def _find_columns(fieldnames: Iterable[str]) -> dict[str, str]:
    normalized = {_normalized_header(name): name for name in fieldnames if name}
    columns: dict[str, str] = {}
    for required, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            if alias in normalized:
                columns[required] = normalized[alias]
                break

    missing = [
        name
        for name in _HEADER_ALIASES
        if name not in columns and name not in _OPTIONAL_COLUMNS
    ]
    if missing:
        expected = "Username, User ID, Wager Amount, Timestamp, Game"
        raise SheetDataError(
            "The sheet is missing required columns: "
            + ", ".join(missing)
            + f". Expected headers are: {expected}. "
            "User ID, Timestamp, and Game are optional for compatible public-sheet layouts."
        )
    return columns


def _user_key(username: str, user_id: str) -> str:
    # Prefer the stable Discord ID, so two people with the same username remain
    # separate users. Username is only a fallback for rows without an ID.
    return f"id:{user_id}" if user_id else f"name:{username.casefold()}"


class PublicGoogleSheet:
    """Fetch and parse a public Google Sheet without using the Sheets API."""

    def __init__(
        self,
        source_url: str,
        published_url: str | None = None,
        timeout: int = 20,
        fallback_csv_path: str | Path | None = None,
    ):
        if not source_url and not published_url:
            raise ValueError("A Google Sheets URL is required.")
        self.source_url = source_url
        self.published_url = published_url
        self.timeout = timeout
        self.fallback_csv_path = Path(fallback_csv_path) if fallback_csv_path else None

    @staticmethod
    def _csv_candidates(url: str) -> list[str]:
        if not url:
            return []
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        fragment = urllib.parse.parse_qs(parsed.fragment)
        path = parsed.path

        # Published CSV URLs are already usable as-is.
        if "/pub" in path and query.get("output") == ["csv"]:
            return [url]

        match = re.search(r"/spreadsheets/d/([^/]+)", path)
        if not match:
            return [url]

        sheet_id = match.group(1)
        gid = (query.get("gid") or fragment.get("gid") or [None])[0]
        export_query = {"format": "csv"}
        if gid:
            export_query["gid"] = gid
        export_url = (
            f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?"
            + urllib.parse.urlencode(export_query)
        )
        return [export_url]

    def candidate_urls(self) -> list[str]:
        candidates: list[str] = []
        for url in (self.published_url, self.source_url):
            for candidate in self._csv_candidates(url or ""):
                if candidate not in candidates:
                    candidates.append(candidate)
        return candidates

    def fetch_rows(self) -> tuple[list[dict[str, str]], str]:
        failures: list[str] = []
        for url in self.candidate_urls():
            try:
                body = self._download(url)
                rows = self._parse_csv(body)
                return rows, url
            except SheetDataError as exc:
                failures.append(str(exc))

        details = " | ".join(failures)
        if self.fallback_csv_path and self.fallback_csv_path.is_file():
            LOGGER.warning(
                "Falling back to bundled CSV %s because Google Sheets could not be read: %s",
                self.fallback_csv_path,
                details,
            )
            text = self.fallback_csv_path.read_text(encoding="utf-8-sig")
            rows = self._parse_csv(text)
            return rows, f"fallback:{self.fallback_csv_path.name}"

        raise SheetDataError(
            "Could not read the Google Sheet. Publish the sheet to the web "
            "and make sure its visibility is set to anyone with the link."
            + (f" Details: {details}" if details else "")
        )

    def _download(self, url: str) -> str:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "WagerLeaderboardBot/1.0 (+public-csv-reader)",
                "Accept": "text/csv,text/plain,text/html;q=0.8",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise SheetNotPublishedError(
                    f"Google rejected {url} with HTTP {exc.code}; the sheet may not be public."
                ) from exc
            raise SheetDataError(f"Google returned HTTP {exc.code} for {url}.") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise SheetDataError(f"Could not connect to Google Sheets: {exc}") from exc

        text = body.decode("utf-8-sig", errors="replace")
        if text.lstrip().startswith("<") or "<html" in text[:1000].lower():
            raise SheetNotPublishedError(
                "Google returned an HTML page instead of CSV data. "
                "Publish the sheet with File → Share → Publish to web, "
                "then use the published CSV URL."
            )
        return text

    @staticmethod
    def _parse_csv(text: str) -> list[dict[str, str]]:
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise SheetDataError("The Google Sheet CSV is empty or has no header row.")
        _find_columns(reader.fieldnames)
        return [dict(row) for row in reader if any((value or "").strip() for value in row.values())]


class WagerDataService:
    """Aggregates sheet rows and keeps a short-lived in-memory cache."""

    def __init__(self, sheet: PublicGoogleSheet, cache_ttl_seconds: int = 300):
        self.sheet = sheet
        self.cache_ttl_seconds = max(cache_ttl_seconds, 0)
        self._cached: WagerSnapshot | None = None
        self._lock = threading.Lock()

    def get_snapshot(self, force_refresh: bool = False) -> WagerSnapshot:
        with self._lock:
            if (
                not force_refresh
                and self._cached is not None
                and time.monotonic() - self._cached.fetched_at < self.cache_ttl_seconds
            ):
                return self._cached

            rows, source_url = self.sheet.fetch_rows()
            snapshot = self._aggregate(rows, source_url)
            self._cached = snapshot
            return snapshot

    @staticmethod
    def _aggregate(rows: list[dict[str, str]], source_url: str) -> WagerSnapshot:
        if rows:
            columns = _find_columns(rows[0].keys())
        else:
            raise SheetDataError("The Google Sheet has headers but no wager rows.")

        grouped: dict[str, dict[str, object]] = {}
        for row_number, row in enumerate(rows, start=2):
            username = (row.get(columns["username"]) or "").strip() or "Unknown user"
            user_id_column = columns.get("userid")
            user_id = (row.get(user_id_column) or "").strip() if user_id_column else ""
            if user_id.endswith(".0") and user_id[:-2].isdigit():
                user_id = user_id[:-2]
            amount_text = row.get(columns["wageramount"]) or ""
            try:
                amount = parse_currency(amount_text)
            except ValueError as exc:
                raise SheetDataError(
                    f"Row {row_number} has an invalid Wager Amount ({amount_text!r})."
                ) from exc

            key = _user_key(username, user_id)
            if key not in grouped:
                grouped[key] = {
                    "username": username,
                    "user_id": user_id,
                    "total": Decimal("0"),
                    "count": 0,
                }
            entry = grouped[key]
            # Keep the most recent non-empty display name while grouping by ID.
            if username != "Unknown user":
                entry["username"] = username
            entry["total"] = entry["total"] + amount  # type: ignore[operator]
            entry["count"] = entry["count"] + 1  # type: ignore[operator]

        users = tuple(
            sorted(
                (
                    UserWagerStats(
                        username=str(entry["username"]),
                        user_id=str(entry["user_id"]),
                        total_wagered=entry["total"],  # type: ignore[arg-type]
                        wager_count=int(entry["count"]),
                    )
                    for entry in grouped.values()
                ),
                key=lambda item: (-item.total_wagered, item.username.casefold(), item.user_id),
            )
        )
        return WagerSnapshot(
            users=users,
            wager_count=len(rows),
            fetched_at=time.monotonic(),
            source_url=source_url,
        )