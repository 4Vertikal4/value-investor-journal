from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
import sqlite3
import tempfile
import unittest

from src.database import Database
from src.fundamentals import valid_isin
from src.investment_events import InvestmentEvent, amount, project_instrument
from src.investment_migration import migrate_investments
from src.models import Position


# Invented instruments. ZZ is deliberately not a real issuer country; the
# identifiers have valid check digits for the application's ISIN validator.
TEST_ACCOUNT = "LY-TEST"
SYNTHETIC_INSTRUMENTS = {
    "TCIR": {"isin": "ZZTEST000012", "name": "Cirrus Test Laboratories", "currency": "EUR"},
    "TLYR": {"isin": "ZZTEST000020", "name": "Lyra Test Devices", "currency": "EUR"},
    "TAST": {"isin": "ZZTEST000038", "name": "Aster Synthetic Materials", "currency": "EUR"},
    "TQLL": {"isin": "ZZTEST000046", "name": "Quill Fictional Storage", "currency": "EUR"},
    "TBRL": {"isin": "ZZTEST000053", "name": "Boreal Simulation Works", "currency": "NOK"},
    "TNVS": {"isin": "ZZTEST000061", "name": "Novus Test Analytics", "currency": "CHF"},
}
PRIMARY_ISIN = SYNTHETIC_INSTRUMENTS["TCIR"]["isin"]
SECONDARY_ISIN = SYNTHETIC_INSTRUMENTS["TLYR"]["isin"]
EXTRA_ISIN = SYNTHETIC_INSTRUMENTS["TNVS"]["isin"]
LEGACY_REVIEW_DATE = "2019-06-12"


def synthetic_events():
    return [
        InvestmentEvent("BUY", "2018-02-16T10:23:41", isin=PRIMARY_ISIN, currency="EUR",
                        quantity=D(12), price=D("34.75"), gross=D("417.00"), fee=D("2.40"), cash=D("-419.40")),
        InvestmentEvent("SELL", "2018-10-19T15:26:32", isin=PRIMARY_ISIN, currency="EUR",
                        quantity=D(12), price=D("49.60"), gross=D("595.20"), fee=D("3.60"), cash=D("591.60")),
        InvestmentEvent("DIVIDEND", "2018-03-27T09:42:18", isin=PRIMARY_ISIN, currency="EUR",
                        gross=D("25.20"), tax=D("5.67"), cash=D("19.53")),
    ]


def legacy_position():
    return Position(ticker="TCIR", isin=PRIMARY_ISIN, name=SYNTHETIC_INSTRUMENTS["TCIR"]["name"], currency="EUR",
                    sector="Synthetic sector", thesis="Synthetic purchase hypothesis", initial_buy_price=34.75,
                    initial_buy_date="2018-02-16", quantity=12, average_cost=34.75,
                    current_price=None, review_date=LEGACY_REVIEW_DATE)


class InvestmentModelTests(unittest.TestCase):
    def test_synthetic_exact_cash_result_closed_without_quote(self):
        for instrument in SYNTHETIC_INSTRUMENTS.values():
            self.assertEqual(valid_isin(instrument["isin"]), instrument["isin"])
            self.assertTrue(instrument["isin"].startswith("ZZTEST"))
        events = synthetic_events()
        for event in events:
            event.validate()
            self.assertEqual(InvestmentEvent.from_data(event.to_data()), event)
        result = project_instrument(events)
        self.assertEqual(result["quantity"], 0)
        self.assertEqual(result["market_value"], 0)
        self.assertEqual(result["realized_price"], D("178.20"))
        self.assertEqual(result["realized_net"], D("172.20"))
        self.assertEqual(result["dividends_net"], D("19.53"))
        self.assertEqual(result["total"], D("191.73"))

    def test_partial_sales_and_buy_after_close_keep_previous_result(self):
        buy, sell, dividend = synthetic_events()
        partial = replace(sell, quantity=D(3), gross=D("148.80"), cash=D("145.20"))
        result = project_instrument([buy, partial], D("57.25"))
        self.assertEqual(result["quantity"], 9)
        self.assertEqual(result["realized_net"], D("40.35"))
        self.assertEqual(result["remaining_cash_cost"], D("314.55"))
        again = replace(buy, occurred_at="2018-10-26T11:35:04", quantity=D(7),
                        gross=D("243.25"), cash=D("-245.65"))
        reopened = project_instrument([buy, sell, dividend, again], D("57.25"))
        self.assertEqual(reopened["quantity"], 7)
        self.assertEqual(reopened["realized_net"], D("172.20"))
        self.assertEqual(reopened["total"], D("346.83"))

    def test_missing_fee_does_not_become_zero(self):
        buy, sell, _ = synthetic_events()
        result = project_instrument([replace(buy, cash=None, fee=None), sell])
        self.assertIsNone(result["total"])
        self.assertIsNone(result["broker_fees"])
        self.assertEqual(result["realized_price"], D("178.20"))

    def test_invalid_float_currency_or_oversale(self):
        with self.assertRaises(ValueError):
            amount(0.17)
        buy, sell, _ = synthetic_events()
        with self.assertRaises(ValueError):
            project_instrument([sell])
        with self.assertRaises(ValueError):
            project_instrument([buy, replace(sell, currency="CHF")])

    def test_migration_backup_preserves_legacy_values_and_no_fake_events(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "temporary.sqlite"
            db = Database(path)
            db.init()
            position = legacy_position()
            db.insert_position(position)
            with db.connection() as conn:
                before = dict(conn.execute("SELECT * FROM positions").fetchone())
                # Simulate the supplied schema, before the new extension existed.
                for name in ("investment_event_links", "investment_sources", "investment_events",
                             "investment_position_links", "investment_reports", "instruments", "investment_schema"):
                    conn.execute(f"DROP TABLE {name}")
            db.init()
            copies = list((path.parent / "backups").glob("*.sqlite3"))
            self.assertEqual(len(copies), 1)
            with db.connection() as conn:
                self.assertEqual(dict(conn.execute("SELECT * FROM positions").fetchone()), before)
                self.assertEqual(conn.execute("SELECT count(*) FROM investment_events").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT status FROM investment_position_links").fetchone()[0], "unreconciled")
            db.init()
            self.assertEqual(len(list((path.parent / "backups").glob("*.sqlite3"))), 1)
            with sqlite3.connect(copies[0]) as conn:
                self.assertEqual(conn.execute("SELECT quantity FROM positions").fetchone()[0], 12)
                self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='investment_events'").fetchone())

    def test_failed_additive_migration_rolls_back_new_tables(self):
        with sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("CREATE TABLE positions(id INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO positions VALUES(1)")
            conn.commit()
            try:
                with conn:
                    migrate_investments(conn)
            except (KeyError, IndexError):
                pass
            else:
                self.fail("Expected an incompatible legacy schema to abort migration")
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='investment_events'").fetchone())


if __name__ == "__main__":
    unittest.main()
