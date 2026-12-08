"""Strict readers for the Lightyear layouts verified with supplied reports.

Reading never opens a database. Unsupported rows remain visible and block saving.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, localcontext
import hashlib
import io
from pathlib import Path
import re

from src.fundamentals import valid_isin
from src.investment_events import InvestmentEvent, amount, currency, decimal_text, fingerprint

ACCOUNT = {"Date", "Reference", "Ticker", "ISIN", "Type", "Quantity", "CCY", "Price/share",
           "Gross Amount", "FX Rate", "Fee", "Net Amt.", "Tax Amt."}
GAINS = {"Date", "Ticker", "Name", "ISIN", "Country", "Asset Class", "Fees (HUF)",
         "Quantity", "Cost Basis (HUF)", "Proceeds (HUF)", "Capital Gains (HUF)"}
INCOME_BASE = {"Type", "Date", "Reference", "Ticker", "Name", "ISIN", "CCY", "FX Rate"}
COST_LABELS = {
    "Exchange traded funds (ETFs) execution": "ETF",
    "US stocks execution": "USD execution",
    "UK stocks execution": "GBP execution",
    "EU stocks, bonds, exchange traded notes (ETNs) and exchange traded commodities (ETCs) execution fees": "EUR execution",
    "Norwegian stocks execution": "NOK execution",
    "EUR conversion fees": "EUR conversion",
    "HUF conversion fees": "HUF conversion",
}


@dataclass
class ReportRow:
    number: int
    role: str
    data: dict
    event: InvestmentEvent | None = None
    error: str | None = None


@dataclass
class ParsedReport:
    file_name: str
    sha256: str
    report_type: str
    account_key: str
    period_start: str | None
    period_end: str | None
    rows: list[ReportRow] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def identity(self) -> str:
        return fingerprint(dict(sha256=self.sha256, account=self.account_key,
                                type=self.report_type, start=self.period_start,
                                end=self.period_end, metadata=self.metadata))


def _date(value: str) -> str:
    return datetime.strptime(value.strip(), "%d/%m/%Y %H:%M:%S").isoformat()


def _number(row: dict, key: str, optional=False):
    value = row.get(key)
    return amount(value.strip() if isinstance(value, str) else value, optional)


def _text(row: dict, key: str) -> str | None:
    return (row.get(key) or "").strip() or None


def event_group(event: InvestmentEvent) -> str:
    if event.reference:
        return fingerprint([event.kind, event.isin, event.reference])
    return fingerprint([event.kind, event.isin, event.occurred_at, event.currency])


def event_fingerprint(event: InvestmentEvent) -> str:
    data = event.to_data()
    # Display labels may change in later exports without changing economic facts.
    data["metadata"] = {k: v for k, v in data["metadata"].items() if k not in {"ticker", "name"}}
    return fingerprint(data)


def _account_row(row: dict) -> InvestmentEvent:
    kind = row["Type"].strip()
    when, ccy = _date(row["Date"]), currency(row["CCY"].strip())
    ref, isin = _text(row, "Reference"), _text(row, "ISIN")
    isin = valid_isin(isin) if isin else None
    meta = {"ticker": _text(row, "Ticker") or "", "name": None}
    gross, net = _number(row, "Gross Amount"), _number(row, "Net Amt.")
    fee, tax = _number(row, "Fee", True), _number(row, "Tax Amt.", True)
    rate = _number(row, "FX Rate", True)
    if kind in {"Buy", "Sell"}:
        if fee is None:
            raise ValueError("Brak jawnej prowizji transakcji; nie przyjęto zera.")
        if tax not in (None, Decimal(0)):
            raise ValueError("Nierozpoznany podatek przy transakcji akcji.")
        if (kind == "Buy" and gross != net + fee) or (kind == "Sell" and net != gross - fee):
            raise ValueError("Nieznana relacja Gross/Net/Fee; wymaga uzgodnienia.")
        result = InvestmentEvent(kind.upper(), when, ref, isin, ccy,
                                 _number(row, "Quantity"), _number(row, "Price/share"),
                                 net if kind == "Buy" else gross, fee, None,
                                 -gross if kind == "Buy" else net, fx_rate=rate, metadata=meta)
    elif kind in {"Dividend", "Interest"}:
        if fee not in (None, Decimal(0)):
            raise ValueError("Osobna opłata przy przychodzie wymaga uzgodnienia.")
        result = InvestmentEvent("DIVIDEND" if kind == "Dividend" else "INTEREST", when,
                                 ref, isin, ccy, gross=gross, tax=tax, cash=net, metadata=meta)
    elif kind in {"Deposit", "Withdrawal", "Fee"}:
        if gross != net or fee not in (None, Decimal(0)) or tax not in (None, Decimal(0)):
            raise ValueError("Niejednoznaczna kwota przepływu.")
        translated = {"Deposit": "DEPOSIT", "Withdrawal": "WITHDRAWAL", "Fee": "COST"}[kind]
        result = InvestmentEvent(translated, when, ref, isin, ccy, gross=abs(gross),
                                 cash=net, metadata=meta)
    else:
        raise ValueError(f"Nieobsługiwany typ Account statement: {kind!r}")
    result.validate()
    return result


def _income_row(row: dict) -> InvestmentEvent:
    kind = {"Dividend payment": "DIVIDEND", "Interest payment": "INTEREST"}.get(row["Type"].strip())
    if kind is None:
        raise ValueError(f"Nieobsługiwany typ Income statement: {row['Type']!r}")
    ccy = currency(row["CCY"].strip())
    huf = {key: decimal_text(_number(row, f"{label} Amount (HUF)"))
           for key, label in (("gross", "Gross"), ("tax", "Tax"), ("net", "Net"))}
    rate = _number(row, "FX Rate")
    if rate <= 0:
        raise ValueError("Kurs musi być dodatni.")
    values = {key: _number(row, f"{label} Amount ({ccy})")
              for key, label in (("gross", "Gross"), ("tax", "Tax"), ("net", "Net"))}
    # HUF is independently rounded per column by the broker. Retain every value.
    for key, value in values.items():
        if abs(amount(huf[key]) - value * rate) > 1:
            raise ValueError(f"Kwota HUF ({key}) nie zgadza się z kursem raportu.")
    result = InvestmentEvent(kind, _date(row["Date"]), _text(row, "Reference"),
                             valid_isin(row["ISIN"]) if _text(row, "ISIN") else None, ccy,
                             gross=values["gross"], tax=values["tax"], cash=values["net"],
                             reported_huf=huf, fx_rate=rate,
                             metadata={"ticker": _text(row, "Ticker") or "", "name": _text(row, "Name")})
    result.validate()
    return result


def parse_report(path: Path, account_key: str | None = None) -> ParsedReport:
    path = Path(path)
    raw = path.read_bytes()
    if len(raw) > 25_000_000:
        raise ValueError("Raport przekracza 25 MB.")
    match = re.search(r"(LY-[A-Z0-9]+)-(\d{4}-\d{2}-\d{2})[_ ,](\d{4}-\d{2}-\d{2})", path.name)
    suggested_account = match[1] if match else None
    if account_key and suggested_account and account_key.strip() != suggested_account:
        raise ValueError("Konto podane w imporcie jest inne niż w nazwie raportu.")
    account_key = (account_key or suggested_account or "").strip()
    if not account_key or len(account_key) > 100:
        raise ValueError("Podaj jednoznaczny identyfikator konta Lightyear.")
    start, end = (match[2], match[3]) if match else (None, None)
    result = ParsedReport(path.name, hashlib.sha256(raw).hexdigest(), "", account_key, start, end)
    if path.suffix.lower() == ".pdf":
        return _cost_pdf(raw, result)
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)):
        raise ValueError("Powtórzone nagłówki kolumn CSV.")
    fields = set(headers)
    if fields == ACCOUNT:
        result.report_type = "ACCOUNT"
    elif fields == GAINS:
        result.report_type = "GAINS"
        result.metadata["cost_method"] = "AVERAGE_COST" if "AVERAGE_COST" in path.name else "UNSPECIFIED"
    elif INCOME_BASE <= fields and all(any(k.startswith(prefix) for k in fields)
                                       for prefix in ("Gross Amount (", "Tax Amount (", "Net Amount (")):
        result.report_type = "INCOME"
    else:
        raise ValueError("Nieznany układ raportu. Obsługiwane: Account, Income, Capital gains CSV oraz Cost & Charges PDF.")
    fx = {}
    for number, row in enumerate(reader, 2):
        try:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("Nieprawidłowa liczba kolumn CSV.")
            when = _date(row["Date"])
            if start and not (start <= when[:10] <= end):
                raise ValueError("Data operacji poza zakresem raportu w nazwie pliku.")
            if result.report_type == "ACCOUNT" and row["Type"].strip() == "Conversion":
                ref = _text(row, "Reference")
                if not ref:
                    raise ValueError("Wymiana bez Reference wymaga ręcznego uzgodnienia.")
                fx.setdefault(ref, []).append((number, row))
                continue
            if result.report_type == "GAINS":
                data = {"isin": valid_isin(row["ISIN"]), "occurred_at": when,
                        "quantity": decimal_text(_number(row, "Quantity")),
                        "fees": decimal_text(_number(row, "Fees (HUF)")),
                        "cost_basis": decimal_text(_number(row, "Cost Basis (HUF)")),
                        "proceeds": decimal_text(_number(row, "Proceeds (HUF)")),
                        "capital_gains": decimal_text(_number(row, "Capital Gains (HUF)"))}
                if amount(data["quantity"]) <= 0 or any(amount(data[k]) < 0 for k in ("fees", "cost_basis", "proceeds")):
                    raise ValueError("Niepoprawne wartości Capital gains.")
                with localcontext() as ctx:
                    ctx.prec = 60
                    if abs(amount(data["proceeds"]) - amount(data["cost_basis"]) - amount(data["capital_gains"])) > Decimal("0.000001"):
                        raise ValueError("Capital Gains nie jest różnicą Proceeds i Cost Basis.")
                result.rows.append(ReportRow(number, "GAINS_CONTROL", data))
            else:
                event = _account_row(row) if result.report_type == "ACCOUNT" else _income_row(row)
                role = "INCOME_EVIDENCE" if result.report_type == "ACCOUNT" and event.kind in {"DIVIDEND", "INTEREST"} else "EVENT"
                if event.kind == "COST" and event.reference and event.reference.startswith(("OR-", "CN-")):
                    role = "FEE_EVIDENCE"
                result.rows.append(ReportRow(number, role, dict(raw=row), event))
        except (ValueError, KeyError, TypeError) as exc:
            result.rows.append(ReportRow(number, "UNKNOWN", dict(raw=row), error=str(exc)))
    for ref, legs in fx.items():
        number = min(n for n, _ in legs)
        raw_legs = [row for _, row in legs]
        try:
            if len(legs) != 2 or len({_date(r["Date"]) for r in raw_legs}) != 1:
                raise ValueError("Reference wymiany nie wskazuje dokładnie dwóch jednoczesnych stron.")
            normalized = []
            for row in raw_legs:
                if _text(row, "ISIN") or _text(row, "Quantity") or _number(row, "Tax Amt.", True) not in (None, Decimal(0)):
                    raise ValueError("Nieznane dodatkowe dane w operacji wymiany.")
                normalized.append(dict(currency=currency(row["CCY"]), cash=decimal_text(_number(row, "Gross Amount")),
                                       exchanged=decimal_text(_number(row, "Net Amt.")),
                                       fee=decimal_text(_number(row, "Fee", True)),
                                       fx_rate=decimal_text(_number(row, "FX Rate"))))
            normalized.sort(key=lambda item: item["currency"])
            event = InvestmentEvent("FX", _date(raw_legs[0]["Date"]), ref, legs=tuple(normalized))
            event.validate()
            result.rows.append(ReportRow(number, "EVENT", {"raw_legs": raw_legs}, event))
        except (ValueError, KeyError, TypeError) as exc:
            result.rows.append(ReportRow(number, "UNKNOWN", {"raw_legs": raw_legs}, error=str(exc)))
    if not result.rows:
        raise ValueError("Raport nie zawiera operacji.")
    result.rows.sort(key=lambda item: item.number)
    return result


def _cost_pdf(raw: bytes, result: ParsedReport) -> ParsedReport:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError("Odczyt Cost & Charges PDF wymaga pakietu pypdf z requirements.txt.") from exc
    reader = PdfReader(io.BytesIO(raw))
    pages = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(pages)
    if "Your Cost & Charges statement" not in text:
        raise ValueError("PDF nie jest rozpoznanym Cost & Charges statement.")
    account = re.search(r"Account reference:\s*(LY-[A-Z0-9]+)", text)
    if not account or account[1] != result.account_key:
        raise ValueError("Konto w PDF nie zgadza się z wybranym kontem.")
    period = re.search(r"For the period of (\d{1,2} \w+ \d{4}) - (\d{1,2} \w+ \d{4})", text)
    if not period:
        raise ValueError("Nie odczytano okresu kosztów.")
    months = {name: i for i, name in enumerate("January February March April May June July August September October November December".split(), 1)}
    def english_date(value):
        day, month, year = value.split()
        return datetime(int(year), months[month], int(day)).date().isoformat()
    dates = (english_date(period[1]), english_date(period[2]))
    if result.period_start and dates != (result.period_start, result.period_end):
        raise ValueError("Okres wewnątrz PDF jest inny niż w nazwie.")
    result.period_start, result.period_end = dates
    rates = {ccy: decimal_text(amount(value)) for ccy, value in re.findall(r"([A-Z]{3})/HUF\s*=\s*([\d.]+)", text)}
    if not rates or any(amount(value) <= 0 for value in rates.values()):
        raise ValueError("Brak rozpoznanych kursów kontrolnych PDF.")
    section = next((page.split("Service charges", 1)[1] for page in pages if "Service charges" in page), None)
    if section is None:
        raise ValueError("Brak szczegółów kosztów w rozpoznanym układzie.")
    lines = [line.strip() for line in section.splitlines() if line.strip()]
    charges = {}
    for line in lines:
        if line in {"All costs related to transactions", "Cost item % of portfolio value You paid"}:
            continue
        match = re.fullmatch(r"(.+?)\s+[<>]?[\d.]+%\s+Ft([\d,]+)", line)
        if not match or match[1] not in COST_LABELS:
            raise ValueError(f"Nierozpoznana pozycja kosztów PDF: {line}")
        charges[COST_LABELS[match[1]]] = str(int(match[2].replace(",", "")))
    if set(charges) != set(COST_LABELS.values()):
        raise ValueError("Niekompletny zestaw kategorii kosztów PDF.")
    total_match = re.search(r"Total charges[^\n]*?Ft([\d,]+)", text)
    if not total_match:
        raise ValueError("Nie odczytano łącznych kosztów PDF.")
    result.report_type = "COSTS"
    result.metadata = {"rates": rates, "valuation_date": dates[1], "layout": "LIGHTYEAR_HUF_EN_PDF_V1"}
    result.rows.append(ReportRow(1, "COST_CONTROL", dict(charges=charges, rates=rates,
                                                     total=str(int(total_match[1].replace(",", ""))),
                                                     period_start=dates[0], period_end=dates[1])))
    return result
