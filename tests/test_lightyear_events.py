"""Wholly invented portfolio in Lightyear layouts; only temporary databases."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
import csv
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from src.database import Database
from src.investment_events import InvestmentEvent
from src.investment_store import InvestmentStore
from src.lightyear_reports import ParsedReport, ReportRow, parse_report
from src.models import Review
from test_investment_events import (
    EXTRA_ISIN, LEGACY_REVIEW_DATE, PRIMARY_ISIN, SECONDARY_ISIN,
    SYNTHETIC_INSTRUMENTS, legacy_position,
)

FIXTURES = Path(__file__).parent / "fixtures" / "lightyear"
ACCOUNT = FIXTURES / "AccountStatement-LY-TEST-2018-01-01_2018-10-24_en.csv"
INCOME = FIXTURES / "LightyearIncomeStatement-LY-TEST-2018-01-01_2018-10-22_en.csv"
GAINS = FIXTURES / "LightyearCapitalGainsStatement-LY-TEST-2018-01-01,2018-10-22,en,AVERAGE_COST.csv"


def write_csv(path, original, mutate):
    with original.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields, rows = reader.fieldnames, list(reader)
    rows = mutate(rows)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return path


def minimal_cost_pdf(path, total="9,047", eur_fee="5,124", extra=""):
    # A tiny synthetic PDF using only stdlib; no personal address or report copy.
    lines = ["Your Cost & Charges statement", "For the period of 1 January 2018 - 24 October 2018",
             "Account reference: LY-TEST", "GBP/HUF = 512.34627, USD/HUF = 389.41753, EUR/HUF = 418.29357, NOK/HUF = 27.84367",
             f"Total charges 0.34% Ft{total}", "Service charges", "All costs related to transactions",
             "Cost item % of portfolio value You paid", "Exchange traded funds (ETFs) execution 0.00% Ft0",
             "US stocks execution 0.00% Ft0", "UK stocks execution 0.00% Ft0",
             f"EU stocks, bonds, exchange traded notes (ETNs) and exchange traded commodities (ETCs) execution fees 0.16% Ft{eur_fee}",
             "Norwegian stocks execution 0.07% Ft480", "EUR conversion fees 0.03% Ft765", "HUF conversion fees 0.08% Ft2,677"]
    if extra:
        lines.append(extra)
    escaped = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines]
    stream = ("BT /F1 7 Tf 10 790 Td 11 TL " + " ".join(f"({line}) Tj T*" for line in escaped) + " ET").encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1200 840] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"]
    data = b"%PDF-1.4\n"
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets[1:])
    data += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(data)
    return path


class LightyearEventTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.db = Database(self.root / "temporary.db")
        self.db.init()
        self.store = self.db.investments

    def all_reports(self):
        return [parse_report(p) for p in (ACCOUNT, INCOME, GAINS)]

    def import_all(self, legacy=False):
        if legacy:
            self.db.insert_position(legacy_position())
        pv = self.store.preview(self.all_reports(), adopt=True, complete_history=True)
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        return pv

    def count(self, table):
        with self.db.connection() as conn:
            return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def test_synthetic_reports_full_import_and_independent_fx(self):
        self.assertEqual(set(FIXTURES.glob("*.csv")), {ACCOUNT, INCOME, GAINS})
        expected = {data["isin"]: ticker for ticker, data in SYNTHETIC_INSTRUMENTS.items()}
        for report in self.all_reports():
            self.assertEqual(report.account_key, "LY-TEST")
            self.assertTrue(report.period_start.startswith("2018-"))
            for row in report.rows:
                if row.event and row.event.isin:
                    self.assertEqual(row.event.metadata["ticker"], expected[row.event.isin])
                elif row.role == "GAINS_CONTROL":
                    self.assertIn(row.data["isin"], expected)
        self.import_all(legacy=True)
        result = self.store.summary("LY-TEST", PRIMARY_ISIN)
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"], D("191.73"))
        self.assertEqual(result["realized_price"], D("178.20"))
        self.assertEqual(result["realized_net"], D("172.20"))
        self.assertEqual(result["reported_dividends_huf"], D(9241))
        self.assertEqual(self.db.get_position_by_isin(PRIMARY_ISIN).quantity, 0)
        kinds = [r["event"].kind for r in self.store.history()]
        self.assertEqual(kinds.count("SELL"), 1)
        self.assertEqual(kinds.count("DIVIDEND"), 4)
        self.assertEqual(kinds.count("FX"), 6)
        self.assertEqual(kinds.count("BUY"), 5)
        self.assertEqual(kinds.count("DEPOSIT"), 4)
        self.assertEqual(self.count("investment_events"), 20)
        fees_huf = [leg["fee"] for r in self.store.history() if r["event"].kind == "FX" for leg in r["event"].legs if leg["currency"] == "HUF"]
        self.assertIn("495", fees_huf)

    def test_exact_and_renamed_reimport_no_quantity_change(self):
        self.import_all()
        before = [(p.id, p.quantity, p.status) for p in self.db.get_all_positions(True)]
        for reports in (self.all_reports(), [parse_report(write_csv(self.root / "renamed.csv", ACCOUNT, lambda r: r), "LY-TEST")]):
            pv = self.store.preview(reports)
            self.assertEqual(pv.errors, [])
            self.assertTrue(all(l.status == "already_imported" for l in pv.lines))
            self.assertEqual(self.store.commit(pv, confirmed=True)["events"], 0)
        self.assertEqual(self.count("investment_events"), 20)
        self.assertEqual([(p.id, p.quantity, p.status) for p in self.db.get_all_positions(True)], before)

    def test_overlapping_monthly_reports_do_not_duplicate(self):
        self.import_all()
        month = write_csv(self.root / "AccountStatement-LY-TEST-2018-10-01_2018-10-24_en.csv", ACCOUNT,
                          lambda rows: [r for r in rows if r["Date"].startswith(("19/10/", "20/10/"))])
        income = write_csv(self.root / "income-overlap.csv", INCOME, lambda rows: rows[:2])
        pv = self.store.preview([parse_report(month), parse_report(income, "LY-TEST")])
        self.assertEqual(pv.errors, [])
        self.assertEqual(self.store.commit(pv, confirmed=True)["events"], 0)
        self.assertEqual(self.count("investment_events"), 20)

    def test_same_filename_changed_new_operation_is_imported(self):
        self.import_all()
        def add(rows):
            row = next(dict(r) for r in rows if r["Type"] == "Buy" and r["Ticker"] == "TCIR")
            row.update(Reference="OR-SYN-RETURN", Date="21/10/2018 12:41:07", Quantity="7", **{"Gross Amount": "245.65", "Net Amt.": "243.25"})
            return rows + [row]
        changed = write_csv(self.root / ACCOUNT.name, ACCOUNT, add)
        pv = self.store.preview([parse_report(changed)])
        self.assertEqual(pv.errors, [])
        self.assertEqual(self.store.commit(pv, confirmed=True)["events"], 1)
        p = self.db.get_position_by_isin(PRIMARY_ISIN)
        self.assertEqual((p.quantity, p.status), (7, "OPEN"))
        self.assertEqual(self.store.summary("LY-TEST", p.isin)["realized_net"], D("172.20"))

    def test_sources_can_arrive_before_account_without_invented_trades(self):
        self.db.insert_position(legacy_position())
        pv = self.store.preview([parse_report(GAINS), parse_report(INCOME)])
        self.assertEqual(pv.errors, [])
        self.assertIn("pending", {c["status"] for c in pv.controls})
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.db.get_position_by_isin(PRIMARY_ISIN).quantity, 12)
        self.assertEqual(self.count("investment_events"), 4)
        pv = self.store.preview([parse_report(ACCOUNT)], adopt=True, complete_history=True)
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        self.assertTrue(all(c["status"] == "verified" for c in self.store.controls()))

    def test_income_after_sale_does_not_reopen_position(self):
        self.import_all()
        def change(rows):
            row = next(r for r in rows if r["Ticker"] == "TCIR")
            row.update(Date="26/10/2018 11:35:04", Reference="DD-LATE")
            return [row]
        income = write_csv(self.root / "late.csv", INCOME, change)
        pv = self.store.preview([parse_report(income, "LY-TEST")])
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        p = self.db.get_position_by_isin(PRIMARY_ISIN)
        self.assertEqual((p.quantity, p.status), (0, "CLOSED"))
        self.assertEqual(self.store.summary("LY-TEST", p.isin)["total"], D("211.26"))

    def test_legacy_position_id_reviews_and_fundamental_snapshots_are_preserved(self):
        pid = self.db.insert_position(legacy_position())
        review = Review(position_id=pid, review_date="2018-10-07", price_then=54.20, return_pct=0.34,
                        category="NEUTRALNY", instruction="Keep", notes="Synthetic review")
        self.db.insert_review(review)
        with self.db.connection() as conn:
            # Opaque previously frozen material; import must not rewrite or parse it.
            conn.execute("UPDATE reviews SET fundamental_evidence_json=?", ('{"preserve":"exact bytes"}',))
            before = {name: [tuple(r) for r in conn.execute(f"SELECT * FROM {name}")]
                      for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND (name LIKE 'fundamental%' OR name='reviews')")}
        self.import_all()
        position = self.db.get_position_by_isin(PRIMARY_ISIN)
        self.assertEqual(position.id, pid)
        self.assertEqual((position.thesis, position.review_date), ("Synthetic purchase hypothesis", LEGACY_REVIEW_DATE))
        with self.db.connection() as conn:
            for name, rows in before.items():
                self.assertEqual([tuple(r) for r in conn.execute(f"SELECT * FROM {name}")], rows)

    def test_incomplete_sell_is_stored_without_adopting_position(self):
        pid = self.db.insert_position(legacy_position())
        only_sell = write_csv(self.root / "sell.csv", ACCOUNT, lambda rows: [r for r in rows if r["Type"] == "Sell"])
        pv = self.store.preview([parse_report(only_sell, "LY-TEST")])
        self.assertEqual(pv.errors, [])
        self.assertIsNotNone(pv.impacts[0]["issue"])
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.db.get_position_by_id(pid).quantity, 12)
        adoption = self.store.preview([parse_report(only_sell, "LY-TEST")], adopt=True)
        self.assertFalse(adoption.can_commit)

    def test_partial_sale_weighted_cost_and_no_full_close(self):
        full = parse_report(ACCOUNT)
        buy = next(r.event for r in full.rows if r.event and r.event.kind == "BUY" and r.event.isin == PRIMARY_ISIN)
        sell = next(r.event for r in full.rows if r.event and r.event.kind == "SELL")
        full.rows = [ReportRow(2,"EVENT",{},buy), ReportRow(3,"EVENT",{},replace(sell, quantity=D(3), gross=D("148.80"), cash=D("145.20")))]
        pv = self.store.preview([full], adopt=True, complete_history=True)
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.db.get_position_by_isin(PRIMARY_ISIN).quantity, 9)
        self.assertEqual(self.store.summary("LY-TEST", PRIMARY_ISIN)["realized_net"], D("40.35"))

    def test_unknown_rows_block_whole_batch_and_show_reason(self):
        path = write_csv(self.root / "unknown.csv", ACCOUNT, lambda rows: rows + [dict(rows[0], Type="Corporate action")])
        pv = self.store.preview([parse_report(path, "LY-TEST")])
        self.assertFalse(pv.can_commit)
        self.assertIn("uninterpretable", [l.status for l in pv.lines])
        with self.assertRaises(ValueError):
            self.store.commit(pv, confirmed=True)
        self.assertEqual(self.count("investment_events"), 0)

    def test_invalid_isin_missing_fee_and_wrong_cash_are_visible(self):
        for mutate in (lambda r: dict(r, ISIN="ZZTEST000013"), lambda r: dict(r, Fee=""),
                       lambda r: dict(r, **{"Gross Amount":"891.37"})):
            path = write_csv(self.root / "invalid.csv", ACCOUNT, lambda rows: [mutate(next(r for r in rows if r["Type"] == "Buy"))])
            pv = self.store.preview([parse_report(path, "LY-TEST")])
            self.assertFalse(pv.can_commit)

    def test_account_identity_cannot_be_silently_changed(self):
        with self.assertRaises(ValueError):
            parse_report(ACCOUNT, "LY-OTHER")
        renamed = self.root / "unknown-account.csv"
        renamed.write_bytes(ACCOUNT.read_bytes())
        with self.assertRaises(ValueError):
            parse_report(renamed)

    def test_stale_preview_and_unconfirmed_import_cannot_write(self):
        pv = self.store.preview(self.all_reports())
        with self.assertRaises(ValueError):
            self.store.commit(pv)
        self.db.insert_position(legacy_position())
        with self.assertRaises(ValueError):
            self.store.commit(pv, confirmed=True)
        self.assertEqual(self.count("investment_events"), 0)

    def test_atomic_rollback_when_sync_fails_after_inserting_events(self):
        pv = self.store.preview(self.all_reports(), adopt=True, complete_history=True)
        with patch.object(self.store, "_sync_position", side_effect=RuntimeError("injected failure")):
            with self.assertRaises(RuntimeError):
                self.store.commit(pv, confirmed=True)
        for table in ("investment_events", "investment_reports", "investment_sources", "instruments", "positions"):
            self.assertEqual(self.count(table), 0, table)

    def test_changed_trade_needs_explicit_append_only_correction(self):
        self.import_all()
        # A buy correction does not conflict with the broker's sale control.
        report = parse_report(ACCOUNT)
        row = next(r for r in report.rows if r.event and r.event.kind == "BUY" and r.event.isin == PRIMARY_ISIN)
        old = next(r for r in self.store.history(PRIMARY_ISIN) if r["event"].kind == "BUY")
        corrected = replace(row.event, fee=D("3.95"), cash=D("-420.95"))
        report.rows = [replace(row, event=corrected)]
        report.sha256 = "changed-content"
        pv = self.store.preview([report])
        self.assertFalse(pv.can_commit)
        pv = self.store.preview([report], choices={f"0:{row.number}": {"replace": old["id"], "reason": "Broker correction"}})
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.store.summary("LY-TEST", PRIMARY_ISIN)["total"], D("190.18"))
        self.assertEqual(len(self.store.history(PRIMARY_ISIN, include_versions=True)), 4)
        pv = self.store.preview([parse_report(ACCOUNT)])
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.store.summary("LY-TEST", PRIMARY_ISIN)["total"], D("190.18"))

    def test_order_reference_can_have_multiple_distinct_fills(self):
        report = parse_report(ACCOUNT)
        row = next(r for r in report.rows if r.event and r.event.kind == "BUY" and r.event.isin == PRIMARY_ISIN)
        other = replace(row.event, quantity=D(7), gross=D("243.25"), fee=D("2.40"), cash=D("-245.65"))
        report.rows = [row, ReportRow(100, "EVENT", {}, other)]
        pv = self.store.preview([report], adopt=True, complete_history=True)
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.db.get_position_by_isin(row.event.isin).quantity, 19)

    def test_indistinguishable_duplicate_rows_are_not_silently_counted(self):
        report = parse_report(ACCOUNT)
        row = next(r for r in report.rows if r.event and r.event.kind == "BUY")
        report.rows = [row, replace(row, number=100)]
        pv = self.store.preview([report])
        self.assertFalse(pv.can_commit)
        self.assertEqual(pv.lines[-1].status, "duplicate")

    def test_managed_position_cannot_diverge_through_legacy_operations(self):
        self.import_all()
        p = self.db.get_position_by_isin(SECONDARY_ISIN)
        for operation in (lambda: self.db.close_position(p.id, 46.25, "2018-10-26"),
                          lambda: self.db.reopen_position(p.id, 17),
                          lambda: self.db.delete_position(p.id),
                          lambda: self.db.update_position(replace(p, average_cost=17.65))):
            with self.assertRaises(ValueError):
                operation()
        self.db.update_position(replace(p, thesis="New thesis"))
        self.db.update_position_current_price(p.id, 46.25)
        self.assertEqual(self.db.get_position_by_id(p.id).thesis, "New thesis")
        from src.importer_lightyear import import_lightyear_csv
        with self.assertRaises(ValueError):
            import_lightyear_csv(ACCOUNT, self.db)

    def test_manual_sale_undo_and_rebuy_keep_prior_versions(self):
        self.import_all()
        buy = InvestmentEvent("BUY", "2018-10-26T11:35:04", reference="MANUAL-SYN-CIR-RETURN",
                              isin=PRIMARY_ISIN, currency="EUR", quantity=D(7), price=D("41.85"),
                              gross=D("292.95"), fee=D("2.65"), cash=D("-295.60"))
        pv = self.store.manual_preview("LY-TEST", buy)
        self.store.commit(pv, confirmed=True)
        p = self.db.get_position_by_isin(buy.isin)
        self.assertEqual((p.quantity,p.status), (7,"OPEN"))
        rec = next(r for r in self.store.history(buy.isin) if r["event"].reference == buy.reference)
        pv = self.store.void_preview(rec["id"], "Accidental entry")
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.db.get_position_by_id(p.id).status, "CLOSED")
        self.assertEqual(len(self.store.history(buy.isin, include_versions=True)), 5)
        voided = next(r for r in self.store.history(buy.isin) if r["event"].reference == buy.reference)
        restore = self.store.void_preview(voided["id"], "The withdrawal was also a mistake")
        self.assertEqual(restore.errors, [])
        self.store.commit(restore, confirmed=True)
        self.assertEqual(self.db.get_position_by_id(p.id).quantity,7)
        versions = [r["version"] for r in self.store.history(buy.isin,include_versions=True) if r["event"].reference == buy.reference]
        self.assertEqual(versions,[1,2,3])

    def test_fx_link_is_explicit_and_does_not_change_instrument_return(self):
        self.import_all()
        buy = next(r for r in self.store.history(PRIMARY_ISIN) if r["event"].kind == "BUY")
        fx = next(r for r in self.store.history() if r["event"].kind == "FX")
        with self.assertRaises(ValueError):
            self.store.link_fx_to_purchase(fx["id"], buy["id"], "")
        self.store.link_fx_to_purchase(fx["id"], buy["id"], "User confirmed relation only")
        self.assertEqual(self.store.summary("LY-TEST", buy["event"].isin)["total"], D("191.73"))

    @unittest.skipUnless(__import__('importlib').util.find_spec('pypdf'), 'pypdf unavailable')
    def test_cost_control_matches_synthetic_fee_totals_without_adding_any_cost(self):
        pdf = minimal_cost_pdf(self.root / "costs.pdf")
        reports = self.all_reports() + [parse_report(pdf, "LY-TEST")]
        pv = self.store.preview(reports, adopt=True, complete_history=True)
        self.assertEqual(pv.errors, [])
        cost = next(c for c in pv.controls if c["role"] == "COST_CONTROL")
        self.assertEqual(cost["status"], "verified")
        self.assertEqual(sum(D(v) for v in cost["data"]["charges"].values()), D(9046))
        self.store.commit(pv, confirmed=True)
        self.assertEqual(self.count("investment_events"), 20)
        self.assertFalse(any(r["event"].kind == "COST" for r in self.store.history()))

    @unittest.skipUnless(__import__('importlib').util.find_spec('pypdf'), 'pypdf unavailable')
    def test_cost_mismatch_is_conflict_and_partial_history_is_pending(self):
        report = parse_report(minimal_cost_pdf(self.root / "bad-cost.pdf", total="8,765"), "LY-TEST")
        pv = self.store.preview([report])
        self.assertEqual(pv.controls[0]["status"], "pending")
        self.assertEqual(pv.errors, [])
        pv = self.store.preview(self.all_reports()+[report], adopt=True, complete_history=True)
        self.assertFalse(pv.can_commit)

    def test_capital_gains_precision_is_kept_and_not_used_as_cash_cost(self):
        self.import_all()
        control = next(c for c in self.store.controls() if c["role"] == "GAINS_CONTROL")
        self.assertEqual(control["status"], "verified")
        self.assertEqual(D(control["data"]["cost_basis"]), D("158743.928417536"))
        self.assertEqual(D(control["data"]["sell_net_huf"]), D("235033.578393732"))
        self.assertEqual(D(control["data"]["implied_fx"]), D("397.28461527"))

    def test_control_corrections_are_explicit_and_preserve_old_source(self):
        self.import_all()
        report = parse_report(GAINS)
        report.sha256 = "corrected-control"
        report.rows[0].data["cost_basis"] = "158746.298417536"
        report.rows[0].data["capital_gains"] = "77717.504591168"
        pv = self.store.preview([report])
        self.assertFalse(pv.can_commit)
        old = next(c for c in self.store.controls() if c["role"] == "GAINS_CONTROL")
        pv = self.store.preview([report], choices={"0:2": {"replace_control": old["source_id"], "reason":"Corrected broker basis"}})
        self.assertEqual(pv.errors, [])
        self.store.commit(pv, confirmed=True)
        current = next(c for c in self.store.controls() if c["role"] == "GAINS_CONTROL")
        self.assertEqual(current["data"]["cost_basis"], "158746.298417536")
        self.assertEqual(self.store.summary("LY-TEST", PRIMARY_ISIN)["total"], D("191.73"))
        # A deliberately confirmed return to a previous value is another version.
        pv = self.store.preview([parse_report(GAINS)], choices={"0:2": {"replace_control":current["source_id"],"reason":"Broker reverted correction"}})
        self.assertEqual(pv.errors, [])
        self.store.commit(pv,confirmed=True)
        current = next(c for c in self.store.controls() if c["role"] == "GAINS_CONTROL")
        self.assertEqual(D(current["data"]["cost_basis"]),D("158743.928417536"))

    def test_account_dividend_is_only_evidence_until_income_arrives(self):
        pv = self.store.preview([parse_report(ACCOUNT)],adopt=True,complete_history=True)
        self.store.commit(pv,confirmed=True)
        self.assertEqual(self.store.summary("LY-TEST",PRIMARY_ISIN)["dividends_net"],0)
        self.assertEqual([r["event"].kind for r in self.store.history()].count("DIVIDEND"),0)
        self.assertTrue(any(c["status"] == "pending" for c in self.store.controls()))
        summary=self.store.summary("LY-TEST",PRIMARY_ISIN)
        self.assertTrue(summary["quantity_reconciled"])
        self.assertFalse(summary["complete"])
        self.assertIsNone(summary["total"])

    def test_fee_reference_already_in_trade_is_control_not_another_cost(self):
        report = parse_report(ACCOUNT)
        row = next(r for r in report.rows if r.event and r.event.kind == "BUY" and r.event.isin == PRIMARY_ISIN)
        def add_fee(rows):
            original = next(dict(r) for r in rows if r["Reference"] == row.event.reference)
            original.update(Type="Fee",Quantity="",**{"Price/share":"","Gross Amount":"-2.40","Fee":"","Net Amt.":"-2.40"})
            return rows+[original]
        path = write_csv(self.root/"fee.csv",ACCOUNT,add_fee)
        pv = self.store.preview([parse_report(path,"LY-TEST"),parse_report(INCOME)],adopt=False)
        self.assertEqual(pv.errors,[])
        self.assertEqual(next(c["status"] for c in pv.controls if c["role"] == "FEE_EVIDENCE"),"verified")
        self.store.commit(pv,confirmed=True)
        self.assertFalse(any(r["event"].kind == "COST" for r in self.store.history()))

    def test_fx_pair_missing_leg_or_shared_reference_wrong_currency_is_blocked(self):
        for mutate in (lambda rows: [next(r for r in rows if r["Type"] == "Conversion")],
                       lambda rows: [dict(r,CCY="EUR") for r in rows if r["Type"] == "Conversion"]):
            path = write_csv(self.root/"fx.csv",ACCOUNT,mutate)
            pv = self.store.preview([parse_report(path,"LY-TEST")])
            self.assertFalse(pv.can_commit)

    def test_fractional_quantity_is_never_rounded_into_position(self):
        report = parse_report(ACCOUNT)
        row = next(r for r in report.rows if r.event and r.event.kind == "BUY")
        q = D("2.75")
        partial = replace(row.event,quantity=q,gross=q*row.event.price,cash=-(q*row.event.price+row.event.fee))
        report.rows = [replace(row,event=partial)]
        pv = self.store.preview([report],adopt=True,complete_history=True)
        self.assertFalse(pv.can_commit)
        pv = self.store.preview([report])
        self.assertEqual(pv.errors,[])
        self.store.commit(pv,confirmed=True)
        self.assertEqual(self.store.history()[0]["event"].quantity,q)
        self.assertEqual(self.db.count_positions(),0)

    def test_income_conflict_is_not_ignored(self):
        self.import_all()
        report = parse_report(INCOME)
        row = next(r for r in report.rows if r.event.isin == PRIMARY_ISIN)
        # Correct only one side: Income no longer agrees with Account evidence.
        report.rows = [replace(row,event=replace(row.event,tax=D("5.63"),cash=D("19.57")))]
        report.sha256="changed-income"
        old = next(r for r in self.store.history(row.event.isin) if r["event"].kind == "DIVIDEND")
        pv = self.store.preview([report],choices={f"0:{row.number}":{"replace":old["id"],"reason":"Unverified correction"}})
        self.assertFalse(pv.can_commit)

    def test_huf_independent_rounding_is_not_replaced_by_gross_minus_tax(self):
        report = parse_report(INCOME)
        income = next(r.event for r in report.rows if r.event.isin == PRIMARY_ISIN)
        self.assertEqual(income.reported_huf,{"gross":"11925","tax":"2683","net":"9241"})
        self.assertNotEqual(D(income.reported_huf["gross"])-D(income.reported_huf["tax"]),D(income.reported_huf["net"]))

    def test_actual_market_quote_is_required_for_open_total(self):
        self.import_all()
        isin=SECONDARY_ISIN
        self.assertIsNone(self.store.summary("LY-TEST",isin)["total"])
        position=self.db.get_position_by_isin(isin)
        self.db.update_position_current_price(position.id,46.25)
        summary=self.store.summary("LY-TEST",isin)
        self.assertEqual(summary["unrealized_net"],D("373.05"))
        self.assertEqual(summary["total"],D("399.42"))

    def test_deleting_unmanaged_position_keeps_independent_history(self):
        pid=self.db.insert_position(legacy_position())
        pv=self.store.preview([parse_report(INCOME)])
        self.store.commit(pv,confirmed=True)
        self.db.delete_position(pid)
        self.assertEqual(self.db.count_positions(),0)
        self.assertEqual(len(self.store.history(PRIMARY_ISIN)),1)
        self.assertEqual(self.store.history(PRIMARY_ISIN)[0]["event"].cash,D("19.53"))

    def test_new_instrument_uses_existing_account_projection_and_separate_currency(self):
        self.import_all()
        buy=InvestmentEvent("BUY","2018-10-26T11:35:04",reference="OR-NEW-INSTRUMENT",isin=EXTRA_ISIN,
                            currency="CHF",quantity=D(11),price=D("86.40"),gross=D("950.40"),fee=D("4.65"),cash=D("-955.05"),metadata={"ticker":"TNVS"})
        pv=self.store.manual_preview("LY-TEST",buy)
        self.assertEqual(pv.errors,[])
        self.store.commit(pv,confirmed=True)
        self.assertEqual(self.db.get_position_by_isin(buy.isin).quantity,11)
        self.assertEqual(self.store.summary("LY-TEST",buy.isin)["currency"],"CHF")
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(),[])
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_unmatched_gains_in_complete_account_are_conflict_not_silent_pending(self):
        reports=self.all_reports()
        gains=next(r for r in reports if r.report_type=="GAINS")
        gains.rows[0].data["occurred_at"]="2018-10-19T15:26:33"
        pv=self.store.preview(reports,adopt=True,complete_history=True)
        self.assertFalse(pv.can_commit)
        self.assertEqual(next(c["status"] for c in pv.controls if c["role"]=="GAINS_CONTROL"),"conflict")

    def test_known_earlier_legacy_purchase_cannot_be_replaced_by_partial_history(self):
        p=legacy_position()
        p.initial_buy_date="2017-02-16"
        pid=self.db.insert_position(p)
        pv=self.store.preview(self.all_reports(),adopt=True,complete_history=True)
        self.assertFalse(pv.can_commit)
        self.assertTrue(any("wcześniejszego" in e for e in pv.errors))
        pv=self.store.preview(self.all_reports())
        self.assertEqual(pv.errors,[])
        self.assertTrue(any(i["issue"] for i in pv.impacts if i["isin"]==p.isin))
        self.store.commit(pv,confirmed=True)
        self.assertEqual(self.db.get_position_by_id(pid).quantity,12)


if __name__ == "__main__":
    unittest.main()
