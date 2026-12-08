"""Validate only the invented Lightyear fixture portfolio in disposable SQLite.

No arguments selects the synthetic CSVs and creates a synthetic cost PDF.
This is a regression tool, not an importer for personal financial reports.
There is deliberately no option for supplying a user's database path.
"""
from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from src.database import Database
from src.lightyear_reports import parse_report
from src.models import Position, Review
from test_investment_events import (
    LEGACY_REVIEW_DATE, PRIMARY_ISIN, SYNTHETIC_INSTRUMENTS, TEST_ACCOUNT,
)
from test_lightyear_events import ACCOUNT, INCOME, GAINS, minimal_cost_pdf


def require_synthetic(reports):
    """Prevent accidentally running this regression tool on personal exports."""
    identities = {data["isin"]: (ticker, data) for ticker, data in SYNTHETIC_INSTRUMENTS.items()}
    for report in reports:
        if report.account_key != TEST_ACCOUNT:
            raise ValueError("This checker accepts only the synthetic test account.")
        for period in (report.period_start, report.period_end):
            if period is not None and not period.startswith("2018-"):
                raise ValueError("This checker accepts only the synthetic fixture period.")
        for row in report.rows:
            if row.error:
                raise ValueError("The synthetic report contains an uninterpretable row.")
            if row.event:
                event = row.event
                if not event.occurred_at.startswith("2018-"):
                    raise ValueError("An event is outside the synthetic fixture period.")
                if event.isin:
                    if event.isin not in identities:
                        raise ValueError("An instrument is outside the synthetic fixture portfolio.")
                    ticker, instrument = identities[event.isin]
                    if event.metadata.get("ticker") != ticker or event.currency != instrument["currency"]:
                        raise ValueError("The synthetic instrument identity does not match its fixture.")
                    if event.metadata.get("name") not in (None, instrument["name"]):
                        raise ValueError("The report name does not match the synthetic issuer.")
            elif row.role == "GAINS_CONTROL":
                if row.data["isin"] not in identities or not row.data["occurred_at"].startswith("2018-"):
                    raise ValueError("The control is outside the synthetic fixture portfolio.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="*", type=Path,
                        help="Synthetic reports only; defaults to the three bundled CSV fixtures.")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--overlap", nargs="*", type=Path, default=[])
    parser.add_argument("--simulate-existing-holdings", action="store_true")
    parser.add_argument("--check-synthetic", action="store_true",
                        help="Check the invented primary investment's exact expected results.")
    args = parser.parse_args()
    reports = [parse_report(p, TEST_ACCOUNT) for p in (args.reports or [ACCOUNT, INCOME, GAINS])]
    require_synthetic(reports)
    output = dict(database="temporary SQLite only", dataset="wholly synthetic portfolio")
    with tempfile.TemporaryDirectory(prefix="lightyear-validation-") as folder:
        db = Database(Path(folder)/"validation.db")
        db.init()
        if not args.reports:
            cost_pdf = minimal_cost_pdf(Path(folder) / "synthetic-costs.pdf")
            reports.append(parse_report(cost_pdf, TEST_ACCOUNT))
            require_synthetic(reports)
        output["report_types"] = [r.report_type for r in reports]
        sentinel, primary_id = None, None
        if args.simulate_existing_holdings:
            for report in reports:
                if report.report_type != "ACCOUNT":
                    continue
                for row in report.rows:
                    e = row.event
                    if not e or e.kind != "BUY" or e.metadata.get("ticker") not in {"TAST","TLYR","TCIR","TQLL"}:
                        continue
                    pid = db.insert_position(Position(ticker=e.metadata["ticker"],isin=e.isin,name=None,currency=e.currency,
                        sector=None,thesis="Synthetic migration preservation sentinel",initial_buy_date=e.occurred_at[:10],
                        initial_buy_price=float(e.price),quantity=int(e.quantity),average_cost=float(e.price),
                        current_price=None,review_date=LEGACY_REVIEW_DATE))
                    if e.isin == PRIMARY_ISIN:
                        primary_id = pid
                        db.insert_review(Review(position_id=pid,review_date="2018-10-07",price_then=54.20,
                            return_pct=0.34,category="NEUTRALNY",instruction="Synthetic preservation review"))
            with db.connection() as conn:
                sentinel = [tuple(r) for r in conn.execute("SELECT * FROM reviews ORDER BY id")]
        preview = db.investments.preview(reports,adopt=True,complete_history=True)
        output["preview_errors"] = preview.errors
        output["preview_statuses"] = dict(Counter(l.status for l in preview.lines))
        output["position_impacts"] = [dict(isin=p["isin"],id=p["position_id"],before=p["old_quantity"],
                                               after=p["quantity"],status=p["status"],sync=p["sync"]) for p in preview.impacts]
        output["controls"] = [dict(role=c["role"],status=c["status"],message=c["message"],data=c["data"]) for c in preview.controls]
        if preview.errors:
            print(json.dumps(output,ensure_ascii=False,indent=2))
            return 1
        first = db.investments.commit(preview,confirmed=True)
        output["first_import_events"] = first["events"]
        second = db.investments.commit(db.investments.preview(reports),confirmed=True)
        output["second_import_events"] = second["events"]
        if args.overlap:
            overlap = [parse_report(p, TEST_ACCOUNT) for p in args.overlap]
            require_synthetic(overlap)
            pv = db.investments.preview(overlap)
            output["overlap_errors"] = pv.errors
            output["overlap_controls"] = [dict(role=c["role"],status=c["status"]) for c in pv.controls]
            output["overlap_import_events"] = db.investments.commit(pv,confirmed=True)["events"]
        output["event_counts"] = dict(Counter(r["event"].kind for r in db.investments.history()))
        if args.check_synthetic:
            account = next(r.account_key for r in reports if r.report_type == "ACCOUNT")
            s = db.investments.summary(account,PRIMARY_ISIN)
            output["primary_instrument"] = {k:str(s[k]) for k in ("quantity","realized_price","broker_fees","realized_net",
                                                        "dividends_net","reported_dividends_huf","total","market_value")}
            assert s["total"] == Decimal("191.73") and s["quantity"] == 0
            assert s["realized_net"] == Decimal("172.20")
            assert s["realized_price"] == Decimal("178.20")
            assert s["reported_dividends_huf"] == Decimal(9241)
            p = db.get_position_by_isin(PRIMARY_ISIN)
            assert p.status == "CLOSED"
            if primary_id:
                assert p.id == primary_id
                assert p.review_date == LEGACY_REVIEW_DATE
                output["legacy_primary_id_and_review_date_preserved"] = True
        if sentinel is not None:
            with db.connection() as conn:
                assert sentinel == [tuple(r) for r in conn.execute("SELECT * FROM reviews ORDER BY id")]
            output["synthetic_existing_reviews_preserved"] = True
        assert second["events"] == 0
        if args.overlap:
            assert output["overlap_import_events"] == 0
    text = json.dumps(output,ensure_ascii=False,indent=2)+"\n"
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(text,encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
