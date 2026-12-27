import unittest
from decimal import Decimal

from wager_bot.data import PublicGoogleSheet, WagerDataService, format_currency, parse_currency


class FakeSheet(PublicGoogleSheet):
    def __init__(self, rows):
        self.rows = rows

    def fetch_rows(self):
        return self.rows, "https://example.test/wagers.csv"


class WagerDataTests(unittest.TestCase):
    def test_parse_currency(self):
        self.assertEqual(parse_currency("$1,234.50"), Decimal("1234.50"))
        self.assertEqual(parse_currency("(25.00)"), Decimal("-25.00"))
        self.assertEqual(format_currency(Decimal("1234.5")), "$1,234.50")

    def test_aggregates_by_user_id_not_username(self):
        rows = [
            {
                "Username": "SameName",
                "User ID": "100",
                "Wager Amount": "$1,000",
                "Timestamp": "2026-01-01",
                "Game": "A",
            },
            {
                "Username": "SameName",
                "User ID": "200",
                "Wager Amount": "250.50",
                "Timestamp": "2026-01-02",
                "Game": "B",
            },
            {
                "Username": "ChangedName",
                "User ID": "100",
                "Wager Amount": "$50.50",
                "Timestamp": "2026-01-03",
                "Game": "C",
            },
        ]
        snapshot = WagerDataService(FakeSheet(rows)).get_snapshot()
        self.assertEqual(len(snapshot.users), 2)
        self.assertEqual(snapshot.users[0].user_id, "100")
        self.assertEqual(snapshot.users[0].total_wagered, Decimal("1050.50"))
        self.assertEqual(snapshot.users[0].wager_count, 2)
        self.assertEqual(snapshot.users[0].average_wager, Decimal("525.25"))
        self.assertEqual(snapshot.users[1].user_id, "200")

    def test_direct_public_url_becomes_csv_export_url(self):
        candidates = PublicGoogleSheet._csv_candidates(
            "https://docs.google.com/spreadsheets/d/abc123/edit?gid=42&usp=sharing"
        )
        self.assertEqual(candidates, ["https://docs.google.com/spreadsheets/d/abc123/export?format=csv&gid=42"])

    def test_accepts_compatible_public_sheet_layout_without_user_id(self):
        rows = [
            {
                "user_name": "Gurkaranbirs",
                "wagered": "$72,810.03",
                "start_date_utc": "01-Aug-26",
            },
            {
                "user_name": "Gurkaranbirs",
                "wagered": "$189.97",
                "start_date_utc": "02-Aug-26",
            },
        ]
        snapshot = WagerDataService(FakeSheet(rows)).get_snapshot()
        self.assertEqual(snapshot.users[0].username, "Gurkaranbirs")
        self.assertEqual(snapshot.users[0].total_wagered, Decimal("73000.00"))
        self.assertEqual(snapshot.users[0].wager_count, 2)


if __name__ == "__main__":
    unittest.main()