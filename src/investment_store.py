"""Preview, reconcile and atomically save financial facts without changing reviews."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
import sqlite3
import uuid

from src.config import REVIEW_INTERVAL_DAYS, STATUS_CLOSED, STATUS_OPEN
from src.investment_events import InvestmentEvent, amount, canonical, decimal_text, fingerprint, project_instrument
from src.investment_migration import register_legacy_positions
from src.lightyear_reports import ParsedReport, ReportRow, event_fingerprint, event_group
from src.models import Position


@dataclass
class PreviewLine:
    key: str
    status: str
    description: str
    row: ReportRow
    report: ParsedReport
    event_id: int | None = None
    replacement: int | None = None
    reason: str | None = None
    event_key: str | None = None
    control_replacement: int | None = None
    version: int = 1
    source_version: int = 1


@dataclass
class ImportPreview:
    reports: list[ParsedReport]
    adopt: bool
    complete_history: bool
    choices: dict
    lines: list[PreviewLine] = field(default_factory=list)
    impacts: list[dict] = field(default_factory=list)
    controls: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    token: str = ""

    @property
    def can_commit(self):
        return not self.errors


class InvestmentStore:
    def __init__(self, database):
        self.database = database

    @staticmethod
    def _active(conn):
        return [dict(row) for row in conn.execute("""SELECT e.* FROM investment_events e
            WHERE NOT EXISTS (SELECT 1 FROM investment_events n WHERE n.supersedes_id=e.id)
            ORDER BY e.occurred_at,e.id""")]

    def preview(self, reports: list[ParsedReport], *, adopt=False, complete_history=False,
                choices: dict | None = None, _connection=None) -> ImportPreview:
        if not reports:
            raise ValueError("Wybierz co najmniej jeden raport.")
        with self.database.connection(_connection) as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN")
            return self._preview(conn, reports, adopt, complete_history, choices or {})

    def _preview(self, conn, reports, adopt, complete_history, choices):
        preview = ImportPreview(reports, adopt, complete_history, choices)
        active = self._active(conn)
        history = [dict(row) for row in conn.execute("SELECT * FROM investment_events")]
        sources = [dict(row) for row in conn.execute("SELECT s.*,r.account_key,r.period_start,r.period_end FROM investment_sources s JOIN investment_reports r ON r.id=s.report_id ORDER BY s.id")]
        saved_reports = [dict(row) for row in conn.execute("SELECT * FROM investment_reports")]
        source_keys = {(s["account_key"], s["role"], s["payload_json"]) for s in sources}
        report_ids = {r["identity_hash"] for r in saved_reports}
        seen_reports = set()
        initial_groups = {(r["account_key"], r["group_key"]) for r in history}
        group_origins = {}
        virtual_id = -1
        for report_index, report in enumerate(reports):
            if not report.account_key or report.period_start and report.period_end and report.period_start > report.period_end:
                preview.errors.append("Niepoprawne konto lub okres raportu.")
            report_is_old = report.identity() in report_ids or report.identity() in seen_reports
            seen_reports.add(report.identity())
            if complete_history and report.report_type == "ACCOUNT" and not report.period_start:
                preview.errors.append("Pełna historia wymaga zakresu dat raportu (z nazwy pliku).")
            for row in report.rows:
                key = f"{report_index}:{row.number}"
                line = PreviewLine(key, "new", row.role, row, report)
                preview.lines.append(line)
                if row.error:
                    line.status, line.description = "uninterpretable", row.error
                    preview.errors.append(f"{report.file_name}, wiersz {row.number}: {row.error}")
                    continue
                if row.event:
                    try:
                        row.event.validate()
                    except ValueError as exc:
                        preview.errors.append(f"{key}: {exc}")
                        line.status, line.description = "uninterpretable", str(exc)
                        continue
                if row.role != "EVENT":
                    data = self._source_data(row)
                    source_key = (report.account_key, row.role, canonical(data))
                    control_choice = choices.get(key, {})
                    if (source_key in source_keys or report_is_old) and not control_choice.get("replace_control"):
                        line.status = "already_imported"
                    else:
                        peers = [s for s in self._active_sources(sources) if s["account_key"] == report.account_key
                                 and s["role"] == row.role and self._control_group(row.role, json.loads(s["payload_json"])) == self._control_group(row.role, data)]
                        choice = choices.get(key, {})
                        if peers:
                            target = choice.get("replace_control")
                            reason = str(choice.get("reason", "")).strip()
                            if not any(s.get("id") == target and target is not None and target > 0 for s in peers) or not reason:
                                line.status = "conflict"
                                line.description = "Zmienione dane kontrolne wymagają korekty źródła z uzasadnieniem. ID źródła: " + ", ".join(str(s.get("id")) for s in peers)
                                preview.errors.append(f"{key}: {line.description}")
                                continue
                            line.control_replacement, line.reason = target, reason
                            line.status = "correction"
                            report_id = next((r["id"] for r in saved_reports if r["identity_hash"] == report.identity()), None)
                            line.source_version = 1 + max((s["version"] for s in sources if s.get("report_id") == report_id
                                and s.get("row_number") == row.number and s["role"] == row.role), default=0)
                        source_keys.add(source_key)
                        sources.append(dict(account_key=report.account_key, role=row.role, payload_json=canonical(data),
                                            id=virtual_id, supersedes_id=line.control_replacement,
                                            period_start=report.period_start, period_end=report.period_end))
                        virtual_id -= 1
                    continue
                event = row.event
                group, fp = event_group(event), event_fingerprint(event)
                line.description = f"{event.kind} {event.isin or ''} {event.occurred_at} {decimal_text(event.cash) or ''} {event.currency or ''}"
                same = next((old for old in history if old["account_key"] == report.account_key
                             and old["fingerprint"] == fp and old["group_key"] == group), None)
                explicit_replacement = choices.get(key, {}).get("replace")
                active_same = any(old["account_key"] == report.account_key and old["fingerprint"] == fp and old["group_key"] == group for old in active)
                if same and (not explicit_replacement or active_same):
                    line.status = "already_imported" if same["id"] > 0 else "duplicate"
                    line.event_id = same["id"]
                    if same["id"] < 0 and group_origins.get((report.account_key, group)) == report_index:
                        preview.errors.append(f"{key}: nierozróżnialne powtórzone wiersze w jednym raporcie. Nie można ustalić, czy to dwa wykonania; wymagany raport z jednoznacznymi szczegółami.")
                    continue
                peers = [old for old in active if old["account_key"] == report.account_key and old["group_key"] == group]
                choice = choices.get(key, {})
                replacement = choice.get("replace")
                if replacement is not None:
                    old = next((p for p in peers if p["id"] == replacement and replacement > 0), None)
                    reason = str(choice.get("reason", "")).strip()
                    if old is None or not reason:
                        line.status, line.description = "conflict", "Korekta wymaga aktywnego zdarzenia z tej grupy i uzasadnienia."
                        preview.errors.append(f"{key}: {line.description}")
                        continue
                    line.replacement, line.reason = replacement, reason
                    line.event_key = old["event_key"]
                    line.version = old["version"] + 1
                    line.status = "correction"
                    active.remove(old)
                elif peers and not ((event.kind in {"BUY", "SELL"} and
                        (report.account_key, group) not in initial_groups and
                        group_origins.get((report.account_key, group)) == report_index) or
                        (choice.get("new") and event.kind in {"BUY", "SELL"} and choice.get("reason", "").strip())):
                    line.status = "conflict"
                    line.description = "Zmienione dane dla znanej operacji. Wybierz korektę lub potwierdź odrębne wykonanie zlecenia. ID: " + ", ".join(str(p["id"]) for p in peers)
                    preview.errors.append(f"{key}: {line.description}")
                    continue
                else:
                    line.event_key = fingerprint([group, fp])
                    line.reason = choice.get("reason")
                entry = dict(id=virtual_id, account_key=report.account_key, group_key=group,
                             fingerprint=fp, event_key=line.event_key, version=line.version, payload_json=canonical(event.to_data()))
                line.event_id = virtual_id
                virtual_id -= 1
                active.append(entry)
                history.append(entry)
                group_origins.setdefault((report.account_key, group), report_index)
        # A file receipt never substitutes for validating every recognized row.
        coverage = self._coverage(saved_reports, reports, complete_history)
        preview.controls = self._controls(active, sources, coverage)
        preview.errors.extend(c["message"] for c in preview.controls if c["status"] == "conflict")
        self._impacts(conn, preview, active, coverage)
        state = {table: [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                 for table in ("investment_events", "investment_sources", "investment_reports", "investment_position_links", "positions")}
        preview.token = fingerprint(dict(state=state, reports=[self._report_data(r) for r in reports],
                                         adopt=adopt, complete_history=complete_history, choices=choices,
                                         impacts=preview.impacts, errors=preview.errors))
        return preview

    @staticmethod
    def _source_data(row):
        return row.event.to_data() if row.role in {"INCOME_EVIDENCE", "FEE_EVIDENCE"} else row.data

    @staticmethod
    def _control_group(role, data):
        if role in {"INCOME_EVIDENCE", "FEE_EVIDENCE"}:
            return event_group(InvestmentEvent.from_data(data))
        if role == "GAINS_CONTROL":
            return fingerprint([data["isin"], data["occurred_at"]])
        return fingerprint([data.get("period_start"), data.get("period_end")])

    @staticmethod
    def _active_sources(sources):
        # Multiple reports can attest the same old value. The most recent
        # explicit correction governs the group; re-reading old evidence does not.
        roles = {"INCOME_EVIDENCE", "FEE_EVIDENCE", "GAINS_CONTROL", "COST_CONTROL"}
        def group(s):
            return (s["account_key"],s["role"],InvestmentStore._control_group(s["role"],json.loads(s["payload_json"])))
        latest = {group(s):s for s in sources if s["role"] in roles and s.get("supersedes_id")}
        return [s for s in sources if s["role"] not in roles or group(s) not in latest or latest[group(s)] is s]

    @staticmethod
    def _report_data(report):
        return dict(identity=report.identity(), rows=[dict(number=r.number, role=r.role, data=r.data,
                    event=r.event.to_data() if r.event else None, error=r.error) for r in report.rows])

    @staticmethod
    def _coverage(saved, reports, complete):
        intervals = {}
        for report in saved:
            if report["report_type"] == "ACCOUNT" and report["period_start"]:
                intervals.setdefault(report["account_key"], []).append((report["period_start"], report["period_end"],
                       bool(json.loads(report["metadata_json"]).get("from_inception"))))
        for report in reports:
            if report.report_type == "ACCOUNT" and report.period_start and not any(r.error for r in report.rows):
                intervals.setdefault(report.account_key, []).append((report.period_start, report.period_end, complete))
        result = {}
        for account, spans in intervals.items():
            full = [(start, end) for start, end, inception in spans if inception]
            if not full:
                continue
            start, end = min(s[0] for s in full), max(s[1] for s in full)
            for _ in spans:
                for a, b, _inception in spans:
                    if a <= (date.fromisoformat(end) + timedelta(days=1)).isoformat() and b >= start:
                        end = max(end, b)
            result[account] = (start, end)
        return result

    @staticmethod
    def _controls(active, sources, coverage):
        parsed = [(r["account_key"], InvestmentEvent.from_data(json.loads(r["payload_json"]))) for r in active]
        parsed = [(account, e) for account, e in parsed if not e.voided]
        result, seen = [], set()
        with localcontext() as ctx:
            ctx.prec = 60
            for source in InvestmentStore._active_sources(sources):
                account, role = source["account_key"], source["role"]
                identity = (account, role, source["payload_json"])
                if identity in seen or role not in {"GAINS_CONTROL", "COST_CONTROL", "INCOME_EVIDENCE", "FEE_EVIDENCE"}:
                    continue
                seen.add(identity)
                data = json.loads(source["payload_json"])
                events = [e for a, e in parsed if a == account]
                status, message = "pending", "Brak zdarzenia źródłowego; kontrola oczekuje na odpowiedni raport."
                details = dict(data)
                if role == "FEE_EVIDENCE":
                    evidence = InvestmentEvent.from_data(data)
                    matching = [e for e in events if e.reference == evidence.reference and e.kind in {"BUY", "SELL", "FX"}]
                    if matching:
                        fees = []
                        for e in matching:
                            if e.kind == "FX":
                                fees.extend(amount(leg["fee"]) for leg in e.legs if leg["currency"] == evidence.currency and leg.get("fee") is not None)
                            elif e.currency == evidence.currency and e.fee is not None:
                                fees.append(e.fee)
                        okay = bool(fees) and sum(fees,Decimal(0)) == -evidence.cash
                        status = "verified" if okay else "conflict"
                        message = "Wiersz Fee potwierdza koszt już zawarty w transakcji; nie dodano drugiej opłaty." if okay else "Wiersz Fee nie zgadza się z prowizją powiązanej operacji."
                elif role == "INCOME_EVIDENCE":
                    evidence = InvestmentEvent.from_data(data)
                    matching = [e for e in events if event_group(e) == event_group(evidence)]
                    if matching:
                        keys = ("kind", "occurred_at", "isin", "currency", "gross", "tax", "cash")
                        okay = len(matching) == 1 and all(getattr(matching[0], k) == getattr(evidence, k) for k in keys)
                        status = "verified" if okay else "conflict"
                        message = "Account/Income: zgodne kwoty." if okay else "Konflikt przychodu pomiędzy Account i Income statement."
                elif role == "GAINS_CONTROL":
                    matching = [e for e in events if e.kind == "SELL" and e.isin == data["isin"] and e.occurred_at == data["occurred_at"]]
                    if matching:
                        quantity = sum((e.quantity for e in matching), Decimal(0))
                        gross = sum((e.gross for e in matching), Decimal(0))
                        fees = sum((e.fee for e in matching), Decimal(0)) if all(e.fee is not None for e in matching) else None
                        implied_fx = amount(data["proceeds"]) / gross
                        fee_huf = None if fees is None else fees * implied_fx
                        okay = quantity == amount(data["quantity"]) and fee_huf is not None and abs(fee_huf - amount(data["fees"])) < Decimal("0.01")
                        status = "verified" if okay else "conflict"
                        message = "Sprzedaż uzgodniona; Proceeds brutto, Fees osobno. Cost Basis pozostaje daną kontrolną o niepotwierdzonym składzie." if okay else "Capital gains: ilość lub prowizja nie zgadza się ze sprzedażą Account."
                        details.update(implied_fx=decimal_text(implied_fx), sell_gross=decimal_text(gross),
                                       sell_net_huf=decimal_text(amount(data["proceeds"]) - amount(data["fees"])))
                    elif account in coverage and coverage[account][0] <= data["occurred_at"][:10] <= coverage[account][1]:
                        status, message = "conflict", "Capital gains zawiera sprzedaż nieobecną w potwierdzonej pełnej historii Account. Sprawdź ISIN i dokładny czas."
                elif role == "COST_CONTROL":
                    start, end = source["period_start"], source["period_end"]
                    complete = account in coverage and start and end and coverage[account][0] <= start and end <= coverage[account][1]
                    totals = {k: Decimal(0) for k in data["charges"]}
                    unknown = False
                    for e in events:
                        if not start or not end or not start <= e.occurred_at[:10] <= end:
                            continue
                        if e.kind in {"BUY", "SELL"}:
                            key = f"{e.currency} execution"
                            if key not in totals or e.fee is None:
                                unknown = True
                            else:
                                totals[key] += e.fee
                        elif e.kind == "FX":
                            for leg in e.legs:
                                if amount(leg["cash"]) < 0:
                                    key = f"{leg['currency']} conversion"
                                    if key not in totals or leg.get("fee") is None:
                                        unknown = True
                                    else:
                                        totals[key] += amount(leg["fee"])
                        elif e.kind == "COST":
                            unknown = True
                    converted = {k: v * (Decimal(1) if k.startswith("HUF ") else amount(data["rates"].get(k[:3]), True) or Decimal(0)) for k, v in totals.items()}
                    okay = not unknown and all(converted[k].quantize(Decimal(1), rounding=ROUND_HALF_UP) == amount(v) for k, v in data["charges"].items())
                    okay = okay and sum(converted.values()).quantize(Decimal(1), rounding=ROUND_HALF_UP) == amount(data["total"])
                    details["calculated_huf"] = {k: decimal_text(v) for k, v in converted.items()}
                    if complete:
                        status = "verified" if okay else "conflict"
                        message = "Koszty zgodne z Account; kategorie i suma zaokrąglane niezależnie. Nie dodano opłat." if okay else "Cost & Charges: koszty nie zgadzają się z kompletną historią Account."
                    else:
                        message = "Koszty oczekują na pełny zakres Account; nie utworzono dodatkowych opłat."
                result.append(dict(account=account, role=role, status=status, message=message, data=details,
                                   source_id=source.get("id")))
        return result

    def _impacts(self, conn, preview, active, coverage):
        positions = [dict(p) for p in conn.execute("SELECT * FROM positions")]
        links = {p["position_id"]: dict(p) for p in conn.execute("SELECT * FROM investment_position_links")}
        managed_accounts = {p["account_key"] for p in links.values() if p["status"] == "managed"}
        grouped = {}
        for item in active:
            event = InvestmentEvent.from_data(json.loads(item["payload_json"]))
            if event.isin:
                grouped.setdefault((item["account_key"], event.isin), []).append(event)
        # Also revisit managed positions when their last purchase has been voided.
        for p in positions:
            link = links.get(p["id"])
            if link and link["status"] == "managed":
                grouped.setdefault((link["account_key"], p["isin"].upper()), [])
        for (account, isin), events in sorted(grouped.items()):
            matches = [p for p in positions if p["isin"].upper() == isin]
            if len(matches) > 1:
                preview.errors.append(f"Niejednoznaczne pozycje o ISIN {isin}; uzgodnij ręcznie.")
                continue
            stored = matches[0] if matches else None
            link = links.get(stored["id"]) if stored else None
            managed = bool(link and link["status"] == "managed")
            has_trades = any(e.kind in {"BUY", "SELL"} for e in events)
            if not has_trades and not managed:
                continue
            should_sync = managed or (account in coverage and (preview.adopt or account in managed_accounts))
            if managed and link["account_key"] != account:
                preview.errors.append(f"{isin}: jedna pozycja nie może być automatycznie uzgodniona z dwoma kontami.")
                continue
            if preview.adopt and account not in coverage:
                preview.errors.append(f"{isin}: brak potwierdzenia historii od otwarcia konta {account}.")
            ccy = {e.currency for e in events if e.currency and not e.voided}
            if stored and ccy and ccy != {stored["currency"]}:
                preview.errors.append(f"{isin}: waluta instrumentu jest inna niż w pozycji.")
                continue
            try:
                projected = project_instrument(events)
                if stored and projected["first_buy"] and date.fromisoformat(projected["first_buy"].occurred_at[:10]) > date.fromisoformat(stored["initial_buy_date"]):
                    raise ValueError("Historia nie obejmuje zapisanego wcześniejszego nabycia. Zachowaj pozycję nieuzgodnioną i uzupełnij brakujące operacje.")
                if projected["quantity"] != projected["quantity"].to_integral_value():
                    raise ValueError("Dotychczasowy Position obsługuje całe akcje. Ułamkowe ilości zachowano w podglądzie, bez zaokrąglania.")
                if projected["quantity"] > 2147483647:
                    raise ValueError("Ilość przekracza zakres interfejsu Position.")
                if should_sync and projected["first_buy"] is None:
                    raise ValueError("Anulowanie pozycji po wycofaniu jedynego nabycia wymaga osobnej obsługi. Nie twórz zastępczego fikcyjnego zakupu; rzeczywisty błędny wpis można skorygować z powodem.")
                impact = dict(account=account, isin=isin, position_id=stored["id"] if stored else None,
                              old_quantity=stored["quantity"] if stored else None,
                              old_status=stored["status"] if stored else None,
                              quantity=decimal_text(projected["quantity"]),
                              average_price=decimal_text(projected["average_price"]),
                              status=STATUS_OPEN if projected["quantity"] else STATUS_CLOSED,
                              sync=should_sync, issue=None)
            except ValueError as exc:
                impact = dict(account=account, isin=isin, position_id=stored["id"] if stored else None,
                              old_quantity=stored["quantity"] if stored else None,
                              old_status=stored["status"] if stored else None,
                              quantity=None, average_price=None, status="unreconciled", sync=False, issue=str(exc))
                if should_sync:
                    preview.errors.append(f"{isin}: {exc}")
            preview.impacts.append(impact)
        targets = [(p["position_id"] if p["position_id"] else p["isin"]) for p in preview.impacts if p["sync"]]
        if len(targets) != len(set(targets)):
            preview.errors.append("Ten sam instrument występuje na wielu kontach. Nie można scalić pozycji automatycznie.")

    def commit(self, preview: ImportPreview, *, confirmed=False):
        if confirmed is not True:
            raise ValueError("Import wymaga potwierdzenia podglądu.")
        with self.database.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = self._preview(conn, preview.reports, preview.adopt, preview.complete_history, preview.choices)
            if current.token != preview.token:
                raise ValueError("Dane lub podgląd zmieniły się. Otwórz i zatwierdź nowy podgląd.")
            if current.errors:
                raise ValueError("Import zawiera nierozstrzygnięte błędy: " + "; ".join(current.errors))
            register_legacy_positions(conn)
            report_ids, event_ids = {}, {}
            for report in current.reports:
                identity = report.identity()
                metadata = dict(report.metadata)
                if current.complete_history and report.report_type == "ACCOUNT":
                    metadata["from_inception"] = True
                conn.execute("""INSERT OR IGNORE INTO investment_reports
                    (account_key,report_type,content_sha256,identity_hash,file_name,period_start,period_end,metadata_json)
                    VALUES(?,?,?,?,?,?,?,?)""", (report.account_key, report.report_type, report.sha256, identity,
                    report.file_name, report.period_start, report.period_end, canonical(metadata)))
                rid = conn.execute("SELECT id FROM investment_reports WHERE identity_hash=?", (identity,)).fetchone()[0]
                # An explicit later attestation may upgrade coverage, never financial facts.
                if current.complete_history and report.report_type == "ACCOUNT":
                    conn.execute("UPDATE investment_reports SET metadata_json=? WHERE id=?", (canonical(metadata), rid))
                report_ids[identity] = rid
            for line in current.lines:
                row, report = line.row, line.report
                event_id = line.event_id
                if row.role == "EVENT" and line.status in {"new", "correction"}:
                    event = row.event
                    instrument_id = self._instrument(conn, event)
                    cursor = conn.execute("""INSERT INTO investment_events
                        (account_key,instrument_id,event_key,group_key,kind,occurred_at,fingerprint,payload_json,supersedes_id,reason,version)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (report.account_key, instrument_id, line.event_key,
                        event_group(event), event.kind, event.occurred_at, event_fingerprint(event),
                        canonical(event.to_data()), line.replacement, line.reason, line.version))
                    event_ids[line.event_id] = event_id = int(cursor.lastrowid)
                elif event_id is not None and event_id < 0:
                    event_id = event_ids[event_id]
                data = self._source_data(row)
                if row.role == "EVENT":
                    data = dict(normalized=row.event.to_data(), source=row.data)
                conn.execute("""INSERT OR IGNORE INTO investment_sources
                    (report_id,row_number,role,group_key,payload_json,event_id,supersedes_id,reason,version) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (report_ids[report.identity()], row.number, row.role,
                     event_group(row.event) if row.event else None, canonical(data), event_id,
                     line.control_replacement, line.reason, line.source_version))
            active = self._active(conn)
            for impact in current.impacts:
                if impact["sync"]:
                    self._sync_position(conn, impact, active)
            return dict(events=len(event_ids), reports=len(set(report_ids.values())),
                        synced=sum(p["sync"] for p in current.impacts), controls=current.controls)

    @staticmethod
    def _instrument(conn, event):
        if not event.isin:
            return None
        conn.execute("INSERT OR IGNORE INTO instruments(isin,ticker,name,currency) VALUES(?,?,?,?)",
                     (event.isin, event.metadata.get("ticker") or event.isin, event.metadata.get("name"), event.currency))
        stored = conn.execute("SELECT * FROM instruments WHERE isin=?", (event.isin,)).fetchone()
        if event.currency and stored["currency"] != event.currency:
            raise ValueError(f"{event.isin}: zmieniona waluta instrumentu wymaga uzgodnienia.")
        return stored["id"]

    def _sync_position(self, conn, impact, active):
        events = [InvestmentEvent.from_data(json.loads(r["payload_json"])) for r in active
                  if r["account_key"] == impact["account"]]
        events = [e for e in events if e.isin == impact["isin"]]
        projected = project_instrument(events)
        first = projected["first_buy"]
        position_id = impact["position_id"]
        last = projected["last_close"] if not projected["quantity"] else None
        if position_id is None:
            position = Position(ticker=first.metadata.get("ticker") or first.isin, isin=first.isin,
                                name=first.metadata.get("name"), currency=first.currency, sector=None, thesis=None,
                                initial_buy_price=float(first.price), initial_buy_date=first.occurred_at[:10],
                                quantity=int(projected["quantity"]), average_cost=float(projected["average_price"]),
                                current_price=None, review_date=(date.fromisoformat(first.occurred_at[:10]) + timedelta(days=REVIEW_INTERVAL_DAYS)).isoformat(),
                                status=impact["status"], sell_date=last["date"] if last else None,
                                sell_price=float(last["price"]) if last else None,
                                realized_gain=float(last["price_return"]) if last else None)
            position_id = self.database.insert_position(position, _connection=conn)
            register_legacy_positions(conn)
        else:
            conn.execute("""UPDATE positions SET quantity=?,average_cost=?,status=?,sell_date=?,sell_price=?,realized_gain=? WHERE id=?""",
                         (int(projected["quantity"]), float(projected["average_price"]), impact["status"],
                          last["date"] if last else None, float(last["price"]) if last else None,
                          float(last["price_return"]) if last else None, position_id))
        conn.execute("""UPDATE investment_position_links SET account_key=?,status='managed',updated_at=CURRENT_TIMESTAMP
                        WHERE position_id=?""", (impact["account"], position_id))

    def history(self, isin=None, account=None, *, include_versions=False):
        with self.database.connection() as conn:
            rows = [dict(r) for r in conn.execute("SELECT e.*,i.isin FROM investment_events e LEFT JOIN instruments i ON i.id=e.instrument_id ORDER BY e.occurred_at,e.id")]
            superseded = {r["supersedes_id"] for r in rows if r["supersedes_id"]}
            return [dict(r, event=InvestmentEvent.from_data(json.loads(r["payload_json"])), active=r["id"] not in superseded)
                    for r in rows if (isin is None or r["isin"] == isin) and (account is None or r["account_key"] == account)
                    and (include_versions or r["id"] not in superseded)]

    def summary(self, account, isin):
        history = self.history(isin, account)
        with self.database.connection() as conn:
            position = conn.execute("SELECT p.*,l.status AS ledger_status FROM positions p LEFT JOIN investment_position_links l ON l.position_id=p.id AND l.account_key=? WHERE UPPER(p.isin)=?", (account, isin)).fetchone()
        price = amount(str(position["current_price"]), True) if position and position["current_price"] is not None else None
        result = project_instrument([r["event"] for r in history], price)
        result["quantity_reconciled"] = bool(position and position["ledger_status"] == "managed")
        pending_income = [c for c in self.controls() if c["account"] == account and c["role"] == "INCOME_EVIDENCE"
                          and c["status"] != "verified" and c["data"].get("isin") == isin]
        result["pending_income"] = [c["message"] for c in pending_income]
        result["complete"] = result["quantity_reconciled"] and not pending_income
        if not result["complete"]:
            result["total"] = None
        dividends = [r["event"] for r in history if not r["event"].voided and r["event"].kind == "DIVIDEND"]
        result["reported_dividends_huf"] = (sum((amount(e.reported_huf["net"]) for e in dividends), Decimal(0))
                                           if all(e.reported_huf.get("net") is not None for e in dividends) else None)
        return result

    def controls(self):
        with self.database.connection() as conn:
            sources = [dict(r) for r in conn.execute("SELECT s.*,r.account_key,r.period_start,r.period_end FROM investment_sources s JOIN investment_reports r ON r.id=s.report_id ORDER BY s.id")]
            saved = [dict(r) for r in conn.execute("SELECT * FROM investment_reports")]
            return self._controls(self._active(conn), sources, self._coverage(saved, [], False))

    def is_managed(self, position_id):
        with self.database.connection() as conn:
            return conn.execute("SELECT account_key FROM investment_position_links WHERE position_id=? AND status='managed'", (position_id,)).fetchone() is not None

    def manual_preview(self, account, event, *, replace_id=None, reason=None):
        identifier = uuid.uuid4().hex
        report = ParsedReport("Wpis ręczny", identifier, "MANUAL", account, None, None,
                              [ReportRow(1, "EVENT", {"manual": True}, event)])
        choices = {"0:1": {"replace": replace_id, "reason": reason}} if replace_id else {}
        return self.preview([report], choices=choices)

    def void_preview(self, event_id, reason):
        record = next((r for r in self.history(include_versions=False) if r["id"] == event_id), None)
        if record is None or not reason.strip():
            raise ValueError("Wycofanie wymaga aktywnego zdarzenia i uzasadnienia.")
        return self.manual_preview(record["account_key"], replace(record["event"], voided=not record["event"].voided), replace_id=event_id, reason=reason)

    def link_fx_to_purchase(self, fx_id, buy_id, reason):
        if not reason.strip():
            raise ValueError("Powiązanie wymaga uzasadnienia; nie przypisuje automatycznie kosztu.")
        with self.database.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            records = {r["id"]: r for r in self._active(conn) if r["id"] in {fx_id, buy_id}}
            if len(records) != 2 or records[fx_id]["account_key"] != records[buy_id]["account_key"]:
                raise ValueError("Wymagane dwa aktywne zdarzenia tego samego konta.")
            kinds = [InvestmentEvent.from_data(json.loads(records[i]["payload_json"])).kind for i in (fx_id, buy_id)]
            if kinds != ["FX", "BUY"]:
                raise ValueError("Powiązanie wymaga wymiany FX i zakupu.")
            conn.execute("INSERT INTO investment_event_links(first_event_id,second_event_id,reason) VALUES(?,?,?)", (fx_id, buy_id, reason.strip()))
