"""Financial history and explicit, cancellable Lightyear import preview."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import uuid

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from src.investment_events import InvestmentEvent, amount, decimal_text
from src.lightyear_reports import parse_report

STATUS = {"new": "Nowe", "already_imported": "Już zapisane", "duplicate": "Powtórzenie",
          "correction": "Korekta", "conflict": "Konflikt", "uninterpretable": "Nierozpoznane",
          "verified": "Uzgodnione", "pending": "Oczekujące"}


def _table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    return table


def _fill(table, rows):
    table.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, value in enumerate(values):
            table.setItem(i, j, QTableWidgetItem("—" if value is None else str(value)))
    table.resizeColumnsToContents()


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _event_values(record):
    e = record["event"]
    ccy,gross,fee,cash = e.currency,decimal_text(e.gross),decimal_text(e.fee),decimal_text(e.cash)
    if e.kind == "FX":
        ccy = " / ".join(leg["currency"] for leg in e.legs)
        gross = " / ".join(f"{leg['exchanged']} {leg['currency']}" for leg in e.legs)
        cash = " / ".join(f"{leg['cash']} {leg['currency']}" for leg in e.legs)
        fee = " / ".join(f"{leg['fee']} {leg['currency']}" for leg in e.legs if leg.get("fee") is not None)
    return (record["id"],record["account_key"],e.occurred_at,e.kind,e.isin,decimal_text(e.quantity),ccy,
            gross,fee,decimal_text(e.tax),cash,
            "wycofana" if e.voided else "aktywna" if record["active"] else "zastąpiona")


class ImportPreviewDialog(QDialog):
    def __init__(self, store, reports=None, parent=None, *, prepared=None):
        super().__init__(parent)
        self.store, self.reports = store, reports
        self.prepared = prepared
        self.choices = dict(prepared.choices) if prepared else {}
        self.setWindowTitle("Lightyear — podgląd przed zapisem")
        self.resize(1120, 760)
        layout = QVBoxLayout(self)
        label = QLabel("Sprawdź konto, operacje, wpływ na pozycje oraz kontrole. Anulowanie niczego nie zapisuje.")
        label.setWordWrap(True)
        layout.addWidget(label)
        self.complete_box = QCheckBox("Potwierdzam, że Account statement obejmuje pełną historię od otwarcia konta")
        self.adopt_box = QCheckBox("Uzgodnij pozycje z tą historią (zastąp ich ilości wartościami pokazanymi w podglądzie)")
        layout.addWidget(self.complete_box)
        layout.addWidget(self.adopt_box)
        if prepared:
            self.complete_box.hide()
            self.adopt_box.hide()
        self.tabs = QTabWidget()
        self.lines = _table(("Klucz", "Konto", "Raport / wiersz", "Stan", "Operacja"))
        self.impacts = _table(("Konto", "ISIN", "ID pozycji", "Ilość przed", "Ilość po", "Status przed", "Status po", "Zapis do pozycji", "Uwaga"))
        self.controls = _table(("Konto", "Rodzaj kontroli", "Stan", "Wyjaśnienie"))
        self.tabs.addTab(self.lines, "Operacje")
        self.tabs.addTab(self.impacts, "Wpływ na pozycje")
        self.tabs.addTab(self.controls, "Uzgodnienie raportów")
        layout.addWidget(self.tabs, 2)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(190)
        layout.addWidget(self.details)
        row = QHBoxLayout()
        correction = QPushButton("Rozstrzygnij wybraną korektę…")
        distinct = QPushButton("Potwierdź odrębne wykonanie…")
        row.addWidget(correction)
        row.addWidget(distinct)
        row.addStretch()
        layout.addLayout(row)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.confirm_box = QCheckBox("Sprawdziłem podgląd i zatwierdzam zapis całej paczki")
        layout.addWidget(self.confirm_box)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("Zapisz paczkę")
        layout.addWidget(self.buttons)
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self.save)
        self.complete_box.toggled.connect(self.refresh_preview)
        self.adopt_box.toggled.connect(self.refresh_preview)
        self.confirm_box.toggled.connect(self.update_save)
        correction.clicked.connect(self.resolve_correction)
        distinct.clicked.connect(self.resolve_distinct)
        self.lines.itemSelectionChanged.connect(self.line_details)
        self.controls.itemSelectionChanged.connect(self.control_details)
        self.refresh_preview()

    def refresh_preview(self):
        self.confirm_box.setChecked(False)
        try:
            if self.prepared:
                self.preview = self.store.preview(self.prepared.reports, adopt=self.prepared.adopt,
                    complete_history=self.prepared.complete_history, choices=self.choices)
            else:
                self.preview = self.store.preview(self.reports, adopt=self.adopt_box.isChecked(),
                    complete_history=self.complete_box.isChecked(), choices=self.choices)
            pv = self.preview
            _fill(self.lines, [(l.key, l.report.account_key, f"{l.report.file_name} / {l.row.number}",
                               STATUS.get(l.status,l.status), l.description) for l in pv.lines])
            _fill(self.impacts, [(p["account"],p["isin"],p["position_id"],p["old_quantity"],p["quantity"],
                    p["old_status"],p["status"],"TAK" if p["sync"] else "NIE — historia nieuzgodniona",p["issue"]) for p in pv.impacts])
            _fill(self.controls, [(c["account"],c["role"],STATUS.get(c["status"],c["status"]),c["message"]) for c in pv.controls])
            counts = Counter(STATUS.get(l.status,l.status) for l in pv.lines)
            text = ", ".join(f"{key}: {n}" for key,n in counts.items())
            if pv.errors:
                text += "\nZapis zablokowany:\n" + "\n".join(pv.errors[:8])
            self.message.setText(text)
            self.message.setStyleSheet("color: #FF6B6B" if pv.errors else "")
        except Exception as exc:
            self.preview = None
            self.message.setText(str(exc))
        self.update_save()

    def update_save(self):
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(
            bool(getattr(self,"preview",None) and self.preview.can_commit and self.confirm_box.isChecked()))

    def selected_line(self):
        row = self.lines.currentRow()
        return self.preview.lines[row] if self.preview and 0 <= row < len(self.preview.lines) else None

    def line_details(self):
        line = self.selected_line()
        if line:
            self.details.setPlainText(_json(dict(status=line.status, explanation=line.description,
                event_id=line.event_id, normalized=line.row.event.to_data() if line.row.event else None,
                source=line.row.data)))

    def control_details(self):
        row = self.controls.currentRow()
        if self.preview and 0 <= row < len(self.preview.controls):
            self.details.setPlainText(_json(self.preview.controls[row]))

    def resolve_correction(self):
        line = self.selected_line()
        if not line or line.status != "conflict":
            QMessageBox.information(self, "Korekta", "Wybierz wiersz oznaczony jako konflikt.")
            return
        target, ok = QInputDialog.getInt(self, "Korekta", "ID aktywnego zdarzenia lub źródła wskazane w opisie:", 1, 1)
        if not ok:
            return
        reason, ok = QInputDialog.getText(self, "Korekta", "Uzasadnienie korekty (poprzednia wersja zostanie zachowana):")
        if ok and reason.strip():
            key = "replace" if line.row.role == "EVENT" else "replace_control"
            self.choices[line.key] = {key:target,"reason":reason.strip()}
            self.refresh_preview()

    def resolve_distinct(self):
        line = self.selected_line()
        if not line or line.status != "conflict" or line.row.role != "EVENT" or line.row.event.kind not in {"BUY","SELL"}:
            QMessageBox.information(self, "Wykonanie", "Wybierz konflikt BUY/SELL i sprawdź, czy jest to odrębne wykonanie zlecenia.")
            return
        reason, ok = QInputDialog.getText(self, "Odrębne wykonanie", "Na jakiej podstawie potwierdzasz dodatkową transakcję?")
        if ok and reason.strip():
            self.choices[line.key] = {"new":True,"reason":reason.strip()}
            self.refresh_preview()

    def save(self):
        try:
            if not self.confirm_box.isChecked():
                return
            self.store.commit(self.preview, confirmed=True)
        except Exception as exc:
            QMessageBox.critical(self, "Import nie został zapisany", str(exc))
            self.refresh_preview()
            return
        self.accept()


class ManualEventDialog(QDialog):
    def __init__(self, accounts, parent=None, *, event=None, isin=None, ccy="EUR", kind=None, quantity=None):
        super().__init__(parent)
        self.original = event
        self.setWindowTitle("Korekta zdarzenia" if event else "Dodaj zdarzenie finansowe")
        layout = QVBoxLayout(self)
        note = QLabel("Wpisuj kwoty w walucie źródłowej. Pusta prowizja oznacza brak danych, nie zero.\nDywidenda: brutto i potrącony podatek. Nie dodawaj ponownie kosztów ujętych w transakcji.")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.account = QComboBox()
        self.account.setEditable(True)
        self.account.addItems(accounts)
        self.kind = QComboBox()
        self.kind.addItems(["BUY","SELL","DIVIDEND","INTEREST","COST","DEPOSIT","WITHDRAWAL"])
        self.fields = {}
        form.addRow("Konto",self.account)
        form.addRow("Rodzaj",self.kind)
        defaults = dict(occurred_at=datetime.now().replace(microsecond=0).isoformat(), isin=isin or "", currency=ccy,
                        quantity=str(quantity) if quantity is not None else "", price="", gross="",fee="",tax="",
                        reference="MANUAL-"+uuid.uuid4().hex)
        if event:
            defaults.update({k:(v or "") for k,v in event.to_data().items() if k in defaults})
        for key,label in (("occurred_at","Data i czas (RRRR-MM-DDTgg:mm:ss)"),("isin","ISIN (wymagany dla akcji)"),
                          ("currency","Waluta ISO"),("quantity","Ilość — tylko BUY/SELL"),
                          ("price","Cena — tylko BUY/SELL"),("gross","Brutto przychodu / kwota kosztu lub przepływu"),
                          ("fee","Prowizja BUY/SELL (pusta = nieznana)"),("tax","Podatek DIVIDEND/INTEREST"),("reference","Identyfikator")):
            edit = QLineEdit(str(defaults[key]))
            self.fields[key] = edit
            form.addRow(label,edit)
        self.reason = QLineEdit()
        if event:
            self.kind.setCurrentText(event.kind)
            self.kind.setEnabled(False)
            for key in ("isin","currency","reference"):
                self.fields[key].setReadOnly(True)
            form.addRow("Powód korekty",self.reason)
            layout.addWidget(QLabel("Ręczna korekta nie potwierdza starych przeliczeń HUF. Poprzednia wersja i jej źródła zostaną zachowane.\nAby zachować nowe przeliczenia brokera, wczytaj poprawiony raport."))
        elif kind:
            self.kind.setCurrentText(kind)
        layout.addLayout(form)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Przejdź do podglądu")
        layout.addWidget(self.buttons)
        self.buttons.accepted.connect(self.validate_input)
        self.buttons.rejected.connect(self.reject)

    def get_event(self):
        values = {key:widget.text().strip() for key,widget in self.fields.items()}
        kind = self.kind.currentText()
        shared = dict(kind=kind, occurred_at=values["occurred_at"], reference=values["reference"] or None,
                      isin=values["isin"].upper() or None, currency=values["currency"].upper())
        if self.original:
            shared.update(metadata=self.original.metadata)
        if kind in {"BUY","SELL"}:
            q,price,fee = amount(values["quantity"]),amount(values["price"]),amount(values["fee"],True)
            gross = q*price
            cash = None if fee is None else -(gross+fee) if kind == "BUY" else gross-fee
            shared.update(quantity=q,price=price,gross=gross,fee=fee,cash=cash)
        elif kind in {"DIVIDEND","INTEREST"}:
            gross,tax = amount(values["gross"]),amount(values["tax"])
            shared.update(gross=gross,tax=tax,cash=gross-tax)
        else:
            gross = amount(values["gross"])
            if gross <= 0:
                raise ValueError("Podaj dodatnią kwotę. Znak przepływu wynika z rodzaju zdarzenia.")
            shared.update(gross=gross,cash=gross if kind == "DEPOSIT" else -gross)
        result = InvestmentEvent(**shared)
        result.validate()
        return result

    def validate_input(self):
        try:
            if not self.account.currentText().strip():
                raise ValueError("Podaj konto.")
            if self.original and not self.reason.text().strip():
                raise ValueError("Podaj powód korekty.")
            self.get_event()
        except ValueError as exc:
            QMessageBox.warning(self,"Walidacja zdarzenia",str(exc))
            return
        self.accept()


class FinancialHistoryDialog(QDialog):
    def __init__(self, database, isin=None, parent=None):
        super().__init__(parent)
        self.database, self.store, self.isin = database, database.investments, isin
        self.setWindowTitle("Historia finansowa inwestycji")
        self.resize(1240, 800)
        layout = QVBoxLayout(self)
        label = QLabel("Historia finansowa jest niezależna od rewizji inwestycyjnych. Kwoty w różnych walutach nie są sumowane.\nDawne pozycje pozostają nieuzgodnione do czasu potwierdzenia pełnej historii zakupów i sprzedaży.")
        label.setWordWrap(True)
        layout.addWidget(label)
        bar = QHBoxLayout()
        self.filter = QLineEdit(isin or "")
        self.filter.setPlaceholderText("Filtr ISIN — puste pole pokazuje również wymiany walut i przepływy konta")
        bar.addWidget(self.filter,1)
        self.versions = QCheckBox("Pokaż także poprzednie wersje")
        bar.addWidget(self.versions)
        layout.addLayout(bar)
        actions = QHBoxLayout()
        for label,method in (("Importuj raporty…",self.import_reports),("Dodaj zdarzenie…",self.add_event),
                             ("Skoryguj zdarzenie…",self.correct_event),("Cofnij / przywróć omyłkowy wpis…",self.void_event),
                             ("Powiąż FX z zakupem…",self.link_fx)):
            button = QPushButton(label)
            button.clicked.connect(method)
            actions.addWidget(button)
        layout.addLayout(actions)
        tabs = QTabWidget()
        self.events = _table(("ID","Konto","Data","Rodzaj","ISIN","Ilość","Waluta","Wartość akcji / brutto / wymiana","Prowizja","Podatek","Przepływ netto","Wersja"))
        self.summary_table = _table(("Konto","ISIN","Ilość","Waluta","Zrealizowany cenowy","Prowizje kupna/sprzedaży","Zrealizowany netto","Dywidendy netto","Niezrealizowany netto","Łącznie przed FX","Stan"))
        self.control_table = _table(("Konto","Rodzaj","Stan","Wyjaśnienie"))
        tabs.addTab(self.events,"Zdarzenia")
        tabs.addTab(self.summary_table,"Wyniki instrumentów")
        tabs.addTab(self.control_table,"Kontrole HUF i źródła")
        layout.addWidget(tabs,2)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details,1)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.filter.textChanged.connect(self.refresh)
        self.versions.toggled.connect(self.refresh)
        self.events.itemSelectionChanged.connect(self.show_event)
        self.summary_table.itemSelectionChanged.connect(self.show_summary)
        self.control_table.itemSelectionChanged.connect(self.show_control)
        self.refresh()

    def refresh(self):
        try:
            self.records = self.store.history(self.filter.text().strip().upper() or None,include_versions=self.versions.isChecked())
            _fill(self.events,[_event_values(r) for r in self.records])
            self.summaries = []
            rows = []
            for account,isin in sorted({(r["account_key"],r["event"].isin) for r in self.records if r["event"].isin}):
                try:
                    s = self.store.summary(account,isin)
                    self.summaries.append(dict(account=account,isin=isin,result=s))
                    # An incomplete history must not display an apparently final return.
                    keys = ("quantity","currency","realized_price","broker_fees","realized_net","dividends_net","unrealized_net","total")
                    vals = [s[k] if s["complete"] or k in {"quantity","currency","dividends_net"} else None for k in keys]
                    vals = [f"{value:.2f}" if value is not None and i >= 2 else value for i,value in enumerate(vals)]
                    rows.append((account,isin,*vals,"Uzgodniona" if s["complete"] else "Niepełna — wymaga uzgodnienia"))
                except ValueError as exc:
                    self.summaries.append(dict(account=account,isin=isin,issue=str(exc)))
                    rows.append((account,isin,None,None,None,None,None,None,None,None,str(exc)))
            _fill(self.summary_table,rows)
            self.control_records = self.store.controls()
            _fill(self.control_table,[(c["account"],c["role"],STATUS.get(c["status"],c["status"]),c["message"]) for c in self.control_records])
        except Exception as exc:
            QMessageBox.critical(self,"Historia finansowa",str(exc))

    def selected_record(self):
        row = self.events.currentRow()
        return self.records[row] if 0 <= row < len(self.records) else None

    def show_event(self):
        record = self.selected_record()
        if record:
            with self.database.connection() as conn:
                sources = [dict(r) for r in conn.execute("SELECT s.*,r.file_name,r.account_key FROM investment_sources s JOIN investment_reports r ON r.id=s.report_id WHERE s.event_id=?",(record["id"],))]
                links = [dict(r) for r in conn.execute("SELECT * FROM investment_event_links WHERE first_event_id=? OR second_event_id=?",(record["id"],record["id"]))]
            self.details.setPlainText(_json(dict(id=record["id"],event=record["event"].to_data(),reason=record["reason"],sources=sources,informational_links=links)))

    def show_summary(self):
        row = self.summary_table.currentRow()
        if 0 <= row < len(self.summaries):
            value = dict(self.summaries[row])
            result = dict(value.get("result",{}))
            result.pop("first_buy",None)
            value["result"] = result
            value["uwaga"] = "Zrealizowany: średni ważony koszt pieniężny. Dywidendy netto. Niezrealizowany: ręczna cena rynkowa. FX pozostaje osobnym przepływem. HUF to wartości raportowane, bez dzisiejszego kursu; skład brokerowego Cost Basis nie został potwierdzony."
            self.details.setPlainText(_json(value))

    def show_control(self):
        row = self.control_table.currentRow()
        if 0 <= row < len(self.control_records):
            self.details.setPlainText(_json(self.control_records[row]))

    def import_reports(self):
        paths,_ = QFileDialog.getOpenFileNames(self,"Wybierz raporty Lightyear",str(Path.home()),"Raporty Lightyear (*.csv *.pdf)")
        if not paths:
            return
        try:
            reports = []
            for value in paths:
                try:
                    report = parse_report(Path(value))
                except ValueError as exc:
                    if "identyfikator konta" not in str(exc):
                        raise
                    account,ok = QInputDialog.getText(self,"Konto raportu",f"Podaj identyfikator konta dla {Path(value).name}:")
                    if not ok:
                        return
                    report = parse_report(Path(value),account.strip())
                reports.append(report)
            if ImportPreviewDialog(self.store,reports,self).exec() == QDialog.DialogCode.Accepted:
                self.refresh()
        except Exception as exc:
            QMessageBox.critical(self,"Nie odczytano raportów",str(exc))

    def accounts(self):
        with self.database.connection() as conn:
            return [r[0] for r in conn.execute("SELECT DISTINCT account_key FROM investment_reports ORDER BY account_key")]

    def add_event(self):
        position = self.database.get_position_by_isin(self.filter.text().strip().upper()) if self.filter.text().strip() else None
        dialog = ManualEventDialog(self.accounts(),self,isin=self.filter.text().strip().upper(),
                                   ccy=position.currency if position else "EUR")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.preview_manual(dialog)

    def correct_event(self):
        record = self.selected_record()
        if not record or not record["active"] or record["event"].voided:
            QMessageBox.information(self,"Korekta","Wybierz aktywne, niewycofane zdarzenie.")
            return
        if record["event"].kind == "FX":
            QMessageBox.information(self,"Korekta FX","Wczytaj poprawiony raport Account; obie strony FX muszą zostać zweryfikowane razem.")
            return
        dialog = ManualEventDialog([record["account_key"]],self,event=record["event"])
        dialog.account.setEnabled(False)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.preview_manual(dialog,record["id"])

    def preview_manual(self,dialog,replace_id=None):
        try:
            preview = self.store.manual_preview(dialog.account.currentText().strip(),dialog.get_event(),
                                                replace_id=replace_id,reason=dialog.reason.text().strip())
            if ImportPreviewDialog(self.store,parent=self,prepared=preview).exec() == QDialog.DialogCode.Accepted:
                self.refresh()
        except Exception as exc:
            QMessageBox.critical(self,"Zdarzenie",str(exc))

    def void_event(self):
        record = self.selected_record()
        if not record or not record["active"]:
            return
        prompt = "Dlaczego przywracasz ten omyłkowo wycofany wpis?" if record["event"].voided else "Dlaczego zapis jest błędny? Rzeczywisty ponowny zakup dodaj jako nowy BUY."
        reason,ok = QInputDialog.getText(self,"Cofnięcie / przywrócenie omyłki",prompt)
        if not ok:
            return
        try:
            pv = self.store.void_preview(record["id"],reason)
            if ImportPreviewDialog(self.store,parent=self,prepared=pv).exec() == QDialog.DialogCode.Accepted:
                self.refresh()
        except Exception as exc:
            QMessageBox.warning(self,"Cofnięcie omyłki",str(exc))

    def link_fx(self):
        fx_id,ok = QInputDialog.getInt(self,"Powiązanie informacyjne","ID zdarzenia FX:",1,1)
        if not ok:
            return
        buy_id,ok = QInputDialog.getInt(self,"Powiązanie informacyjne","ID zakupu BUY:",1,1)
        if not ok:
            return
        reason,ok = QInputDialog.getText(self,"Powiązanie informacyjne","Uzasadnienie (bez automatycznego przypisania kosztu):")
        if ok:
            try:
                self.store.link_fx_to_purchase(fx_id,buy_id,reason)
                self.refresh()
            except Exception as exc:
                QMessageBox.warning(self,"Powiązanie",str(exc))
