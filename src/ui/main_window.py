

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from src.config import (
    APP_NAME,
    CATEGORY_STYLES,
    METRIC_FIELDS,
    METRIC_LABELS,
    METRIC_UNITS,
    STATUS_CLOSED,
    UI,
)
from src.database import Database
from src.exporter import (
    backup_database,
    export_positions_csv,
    export_reviews_csv,
    export_xlsx,
)
from src.importer_lightyear import import_lightyear_csv
from src.metrics_engine import MetricTrend, compare_metric, describe_metric_change, get_trend_color, review_metric_source, sources_comparable
from src.ui.fundamentals_dialog import FundamentalsDialog, show_review_evidence
from src.models import Position, PositionValuation, Review
from src.rule_engine import categorize_with_thresholds, format_return
from src.ui.asset_allocation_widget import AssetAllocationWidget
from src.ui.close_position_dialog import ClosePositionDialog
from src.ui.dashboard_table import DashboardTable
from src.ui.position_dialog import PositionDialog
from src.ui.review_dialog import ReviewDialog
from src.ui.financial_history_dialog import FinancialHistoryDialog, ImportPreviewDialog, ManualEventDialog


class MainWindow(QMainWindow):
    def __init__(self, database: Database, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.database = database
        self.positions: list[Position] = []
        self.show_closed = False
        self.setWindowTitle(APP_NAME)
        self.resize(1200, 760)
        self.build_actions()
        self.build_ui()
        self.build_menu()
        self.build_toolbar()
        self.connect_signals()
        self.refresh_data()

    def build_actions(self) -> None:
        self.financial_history_action = QAction("Historia finansowa", self)
        self.legacy_import_action = QAction("Import CSV pozycji (dotychczasowy)", self)
        self.add_action = QAction(UI["add_position"], self)
        self.add_action.setShortcut(QKeySequence("Ctrl+N"))
        self.review_action = QAction(UI["add_review"], self)
        self.review_action.setShortcut(QKeySequence("Ctrl+R"))
        self.import_action = QAction(UI["import_csv"], self)
        self.import_action.setShortcut(QKeySequence("Ctrl+I"))
        self.fundamentals_action = QAction("Historia fundamentalna / import JSON", self)
        self.export_xlsx_action = QAction("Eksport XLSX", self)
        self.export_xlsx_action.setShortcut(QKeySequence("Ctrl+E"))
        self.export_csv_action = QAction("Eksport CSV", self)
        self.backup_action = QAction("Backup bazy", self)
        self.allocation_action = QAction(UI["allocation"], self)
        self.allocation_action.setShortcut(QKeySequence("Ctrl+A"))
        self.refresh_action = QAction(UI["refresh"], self)
        self.refresh_action.setShortcut(QKeySequence("F5"))
        self.show_closed_action = QAction("Pokaż zamknięte", self)
        self.show_closed_action.setCheckable(True)
        self.refresh_metrics_action = QAction("Odśwież metryki", self)
        self.notifications_action = QAction("Powiadomienia", self)
        self.notifications_action.setCheckable(True)
        self.notifications_action.setChecked(True)
        self.exit_action = QAction("Wyjdź", self)
        self.about_action = QAction(UI["about"], self)
        self.import_action.setText("Import raportów Lightyear…")

    def build_ui(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table = DashboardTable()
        splitter.addWidget(self.table)
        splitter.addWidget(self.build_detail_pane())
        splitter.setSizes([760, 520])
        self.setCentralWidget(splitter)
        self.statusBar().showMessage("Gotowe")

    def build_detail_pane(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)

        header_row = QHBoxLayout()
        self.detail_ticker_label = QLabel("Wybierz pozycję")
        self.detail_ticker_label.setStyleSheet(
            "font-size: 18pt; font-weight: bold; color: #FFFFFF;"
        )
        self.detail_sector_badge = QLabel("")
        self.detail_sector_badge.setStyleSheet(
            "background-color: #3A3A3A; border-radius: 8px; padding: 4px 10px; color: #CCCCCC;"
        )
        header_row.addWidget(self.detail_ticker_label)
        header_row.addStretch()
        header_row.addWidget(self.detail_sector_badge)
        layout.addLayout(header_row)

        numbers_frame = QFrame()
        numbers_frame.setObjectName("DetailCard")
        numbers_layout = QFormLayout(numbers_frame)
        self.detail_labels = {}
        for key, label in [
            ("key_price", "Średni koszt"),
            ("current_price", "Aktualna"),
            ("return", "Zwrot"),
            ("category", "Kategoria"),
            ("instruction", "Instrukcja"),
            ("next_review", "Następna rewizja"),
        ]:
            value_label = QLabel("—")
            value_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            if key in ("category", "instruction"):
                value_label.setStyleSheet("font-weight: bold;")
            self.detail_labels[key] = value_label
            numbers_layout.addRow(label, value_label)
        layout.addWidget(numbers_frame)

        layout.addSpacing(15)
        self.thesis_text = QTextEdit()
        self.thesis_text.setReadOnly(True)
        self.thesis_text.setMaximumHeight(100)
        layout.addWidget(self.thesis_text)

        metrics_group = QGroupBox("Metryki zapisane przy rzeczywistych rewizjach")
        self.metrics_grid = QGridLayout(metrics_group)
        layout.addWidget(metrics_group)

        self.review_history_group = QGroupBox("Historia rewizji")
        self.review_history_group.setCheckable(True)
        self.review_history_group.setChecked(True)
        history_layout = QVBoxLayout(self.review_history_group)
        self.review_history_table = QTableWidget(0, 3)
        self.review_history_table.setHorizontalHeaderLabels(
            ("Data", "Cena", "Kategoria")
        )
        self.review_history_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.review_history_table.setToolTip("Dwuklik otwiera ocenę inwestora i zachowaną kopię danych źródłowych.")
        history_layout.addWidget(self.review_history_table)
        history_layout.addStretch()
        layout.addWidget(self.review_history_group)
        self.review_history_group.toggled.connect(self.review_history_table.setVisible)

        return panel

    def build_menu(self) -> None:
        file_menu = self.menuBar().addMenu(UI["file"])
        file_menu.addAction(self.import_action)
        file_menu.addAction(self.financial_history_action)
        file_menu.addAction(self.legacy_import_action)
        file_menu.addAction(self.fundamentals_action)
        file_menu.addSeparator()
        file_menu.addAction(self.backup_action)
        file_menu.addAction(self.export_xlsx_action)
        file_menu.addAction(self.export_csv_action)
        file_menu.addSeparator()
        file_menu.addAction(self.exit_action)

        view_menu = self.menuBar().addMenu(UI["view"])
        view_menu.addAction(self.refresh_action)
        view_menu.addAction(self.show_closed_action)
        view_menu.addAction(self.refresh_metrics_action)
        view_menu.addAction(self.notifications_action)

        help_menu = self.menuBar().addMenu(UI["help"])
        help_menu.addAction(self.about_action)

    def build_toolbar(self) -> None:
        toolbar = QToolBar("Główne akcje")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        for action in (
            self.add_action,
            self.review_action,
            self.import_action,
            self.financial_history_action,
            self.fundamentals_action,
            self.export_xlsx_action,
            self.allocation_action,
            self.refresh_action,
        ):
            toolbar.addAction(action)

    def connect_signals(self) -> None:
        self.add_action.triggered.connect(self.add_position)
        self.review_action.triggered.connect(self.add_review_for_selected)
        self.import_action.triggered.connect(self.import_financial_reports)
        self.financial_history_action.triggered.connect(self.open_financial_history)
        self.legacy_import_action.triggered.connect(self.import_csv)
        self.fundamentals_action.triggered.connect(self.open_fundamentals)
        self.review_history_table.cellDoubleClicked.connect(self.open_review_evidence)
        self.export_xlsx_action.triggered.connect(self.export_xlsx_file)
        self.export_csv_action.triggered.connect(self.export_csv_file)
        self.backup_action.triggered.connect(self.export_backup_file)
        self.allocation_action.triggered.connect(self.open_asset_allocation)
        self.refresh_action.triggered.connect(self.refresh_data)
        self.show_closed_action.toggled.connect(self.toggle_closed)
        self.refresh_metrics_action.triggered.connect(self.update_metrics)
        # self.notifications_action.toggled.connect(self.show_notifications)
        self.exit_action.triggered.connect(self.close)
        self.about_action.triggered.connect(self.show_about)
        self.table.positionDoubleClicked.connect(self.update_details)
        self.table.selectionChangedForPosition.connect(self.update_details)
        self.table.contextMenuRequestedForPosition.connect(self.open_context_menu)

    def refresh_data(self) -> None:
        try:
            self.positions = self.database.get_all_positions(
                include_closed=self.show_closed
            )
        except Exception as exc:
            QMessageBox.critical(self, "Błąd bazy", str(exc))
            return

        self.table.set_positions(self.positions)

        selected = self.table.selected_position()
        self.update_details(selected)
        total = self.database.sum_portfolio_value(include_closed=self.show_closed)
        self.statusBar().showMessage(
            f"Liczba pozycji: {len(self.positions)} | Suma portfela: {total:.2f} | Ostatnia aktualizacja: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def update_details(self, position: Position | None = None) -> None:
        if position is None:
            self.detail_ticker_label.setText("Wybierz pozycję")
            self.detail_sector_badge.setText("")
            for label in self.detail_labels:
                self.detail_labels[label].setText("—")
            self.thesis_text.clear()
            self.clear_metrics_grid()
            self.review_history_table.setRowCount(0)
            return
        try:
            position = self.database.get_position_by_id(position.id or 0) or position
            reviews = self.database.get_reviews_for_position(position.id or 0)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd bazy", str(exc))
            return
        snapshot = PositionValuation.snapshot(position)
        return_pct = (
            position.realized_gain
            if position.status == STATUS_CLOSED
            else snapshot.unrealized_return
        )
        if return_pct is None:
            category = None
            instruction = None
        else:
            category, instruction = categorize_with_thresholds(
                return_pct,
                position.sell_threshold_gain,
                position.sell_threshold_profit,
                position.sell_threshold_loss,
            )
        style = CATEGORY_STYLES.get(
            category or "NEUTRALNY", CATEGORY_STYLES["NEUTRALNY"]
        )
        title = position.ticker
        if position.name:
            title += f" — {position.name}"
        self.detail_ticker_label.setText(title)
        self.detail_sector_badge.setText(position.sector or "Brak sektora")
        self.detail_sector_badge.setStyleSheet(
            f"background-color: {style['bg']}; color: white; padding: 4px 8px; border-radius: 4px; font-weight: bold;"
        )
        self.detail_labels["key_price"].setText(
            f"{position.average_cost:.2f} {position.currency}"
        )
        self.detail_labels["current_price"].setText(
            (
                f"{position.current_price:.2f} {position.currency}"
                if position.current_price is not None
                else "Brak ceny"
            )
        )
        self.detail_labels["return"].setText(
            format_return(return_pct) if return_pct is not None else "—"
        )
        self.detail_labels["return"].setStyleSheet(
            f"color: {style['fg']}; font-weight: bold;"
        )
        self.detail_labels["category"].setText(category or "Brak ceny")
        self.detail_labels["category"].setStyleSheet(f"color: {style['fg']};")
        self.detail_labels["instruction"].setText(instruction or "Brak ceny")
        self.detail_labels["instruction"].setStyleSheet(f"color: {style['fg']};")
        self.detail_labels["next_review"].setText(position.review_date or "Brak")
        self.thesis_text.setText(
            position.thesis or "Brak zapisanej tezy inwestycyjnej."
        )
        self.update_metrics_grid(reviews)
        self.update_reviews_history(reviews, position.currency)
        self.review_history_group.setEnabled(True)

    def get_review_date_label(self, review_date: str) -> QLabel:
        label = QLabel()
        label.setText("Nieznana data")
        try:
            parsed = date.fromisoformat(review_date)
        except ValueError:
            return label
        if parsed == date.today():
            label.setText("Dzisiaj")
            label.setStyleSheet("color: #FFA500; font-weight: bold;")
        elif parsed == date.today() - timedelta(days=1):
            label.setText("Wczoraj")
            label.setStyleSheet("color: #FFA500; font-weight: bold;")
        else:
            label.setText(review_date)
        return label

    def update_metrics_grid(self, reviews: list[Review]) -> None:
        self.clear_metrics_grid()
        # Database returns reviews newest first.
        last = reviews[0] if reviews else None
        previous = reviews[1] if len(reviews) > 1 else None
        row = 0
        for col, title in enumerate(
            ("Wskaźnik", "Wartość", "Poprzednio", "Trend")
        ):
            label = QLabel(title)
            label.setStyleSheet("font-weight: bold; color: #FFFFFF;")
            self.metrics_grid.addWidget(label, row, col)
        row += 1
        for row, metric_name in enumerate(METRIC_FIELDS, start=1):
            current_value = last.metric_value(metric_name) if last is not None else None
            previous_value = (
                previous.metric_value(metric_name) if previous is not None else None
            )
            change = compare_metric(metric_name, current_value, previous_value)
            if not sources_comparable(review_metric_source(last, metric_name), review_metric_source(previous, metric_name)):
                change = MetricTrend.NO_DATA
            color, emoji = get_trend_color(change)
            description = describe_metric_change(
                metric_name, current_value, previous_value
            )
            if change == MetricTrend.NO_DATA:
                description = "brak porównania"
            label = QLabel(METRIC_LABELS.get(metric_name, metric_name))
            unit = METRIC_UNITS.get(metric_name, "")
            current_text = (
                f"{current_value:.2f}{unit}" if current_value is not None else "—"
            )
            previous_text = (
                f"{previous_value:.2f}{unit}" if previous_value is not None else "—"
            )
            self.metrics_grid.addWidget(label, row, 0)
            for col, value in enumerate(
                (current_text, previous_text, f"{emoji} {description}")
            ):
                if col == 0:
                    label = QLabel(value)
                    label.setStyleSheet(f"color: {color}; font-weight: bold;")
                elif col == 2:
                    label = QLabel(value)
                    label.setStyleSheet(f"color: {color};")
                else:
                    label = QLabel(value)
                self.metrics_grid.addWidget(label, row, col + 1)

    def update_reviews_history(self, reviews: list[Review], currency: str) -> None:
        self.review_history_table.setRowCount(len(reviews))
        for row, review in enumerate(reviews):
            values = [
                review.review_date,
                f"{review.price_then:.4f} {currency}",
                review.category,
            ]
            style = CATEGORY_STYLES.get(
                review.category,
                CATEGORY_STYLES["NEUTRALNY"],
            )
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, review)
                if col in (1, 2):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                if col in (1, 2):
                    item.setForeground(QColor(style["fg"]))
                font = QFont()
                font.setBold(True)
                item.setFont(font)
                self.review_history_table.setItem(row, col, item)
        self.review_history_table.resizeColumnsToContents()

    def clear_layout(self, layout: QGridLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def open_fundamentals(self) -> None:
        position = self.table.selected_position()
        FundamentalsDialog(self.database, position.isin if position else None, parent=self).exec()

    def open_financial_history(self) -> None:
        position = self.table.selected_position()
        FinancialHistoryDialog(self.database, position.isin if position else None, self).exec()
        self.refresh_data()

    def import_financial_reports(self) -> None:
        dialog = FinancialHistoryDialog(self.database, parent=self)
        dialog.import_reports()
        dialog.exec()
        self.refresh_data()

    def open_review_evidence(self, row: int, _column: int) -> None:
        item = self.review_history_table.item(row, 0)
        if item is not None:
            show_review_evidence(item.data(Qt.ItemDataRole.UserRole), self)

    def clear_metrics_grid(self) -> None:
        self.clear_layout(self.metrics_grid)

    def add_position(self) -> None:
        dialog = PositionDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        position = dialog.get_position()
        try:
            self.database.insert_position(position)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd dodawania", str(exc))
            return
        self.refresh_data()

    def edit_position(self, position: Position) -> None:
        current = self.database.get_position_by_id(position.id or 0)
        if current is None:
            QMessageBox.warning(self, "Pozycja", "Nie znaleziono pozycji w bazie.")
            return
        dialog = PositionDialog(current, self)
        if self.database.investments.is_managed(current.id):
            dialog.average_cost_spin.setEnabled(False)
            dialog.average_cost_spin.setToolTip("Średni koszt jest obliczany z historii finansowej.")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dialog.get_position()
        if self.database.investments.is_managed(current.id):
            # Disabled spin boxes still round to their display precision.
            updated.average_cost = current.average_cost
            updated.initial_buy_price = current.initial_buy_price
        try:
            self.database.update_position(updated)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd edycji", str(exc))
            return
        self.refresh_data()

    def add_review_for_selected(self) -> None:
        position = self.table.selected_position()
        self.add_review(position)

    def add_review(self, position: Position | None = None) -> None:
        if position is not None and position.status == STATUS_CLOSED:
            QMessageBox.information(
                self,
                "Rewizja",
                "Nie można dodać rewizji do zamkniętej pozycji.",
            )
            return
        selected_id = position.id if position is not None else None
        dialog = ReviewDialog(self.database, selected_id, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh_data()

    def open_context_menu(self, position: Position, global_pos: Any) -> None:
        menu = QMenu(self)
        managed = self.database.investments.is_managed(position.id)
        history_action = menu.addAction("Historia finansowa")
        review_action = menu.addAction("Dodaj rewizję")
        review_action.setEnabled(position.status != STATUS_CLOSED)
        edit_action = menu.addAction("Edytuj")
        price_action = menu.addAction("Ustaw cenę rynkową")
        price_action.setEnabled(position.status != STATUS_CLOSED)
        close_text = (
            "Otwórz ponownie" if position.status == STATUS_CLOSED else "Zamknij pozycję"
        )
        if managed:
            close_text = "Zarejestruj ponowny zakup…" if position.status == STATUS_CLOSED else "Zarejestruj sprzedaż…"
        close_action = menu.addAction(close_text)
        menu.addSeparator()
        delete_action = menu.addAction("Usuń")
        delete_action.setEnabled(not managed)
        selected = menu.exec(global_pos)
        if selected == history_action:
            FinancialHistoryDialog(self.database, position.isin, self).exec()
            self.refresh_data()
        elif selected == review_action:
            self.add_review(position)
        elif selected == edit_action:
            self.edit_position(position)
        elif selected == price_action:
            self.set_market_price(position)
        elif selected == close_action:
            self.toggle_position_status(position)
        elif selected == delete_action:
            self.delete_position(position)

    def toggle_position_status(self, position: Position) -> None:
        if position.id is None:
            QMessageBox.critical(self, "Błąd statusu", "Pozycja nie ma identyfikatora.")
            return
        try:
            if self.database.investments.is_managed(position.id):
                with self.database.connection() as conn:
                    account = conn.execute("SELECT account_key FROM investment_position_links WHERE position_id=?", (position.id,)).fetchone()[0]
                dialog = ManualEventDialog([account], self, isin=position.isin, ccy=position.currency,
                                           kind="BUY" if position.status == STATUS_CLOSED else "SELL",
                                           quantity=None if position.status == STATUS_CLOSED else position.quantity)
                dialog.account.setEnabled(False)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                preview = self.database.investments.manual_preview(account, dialog.get_event())
                if ImportPreviewDialog(self.database.investments, parent=self, prepared=preview).exec() == QDialog.DialogCode.Accepted:
                    self.refresh_data()
                return
            if position.status == STATUS_CLOSED:
                quantity, accepted = QInputDialog.getInt(
                    self,
                    "Otwórz pozycję ponownie",
                    "Nowa ilość akcji:",
                    1,
                    1,
                    2147483647,
                )
                if not accepted:
                    return
                average_cost, accepted = QInputDialog.getDouble(
                    self,
                    "Otwórz pozycję ponownie",
                    f"Nowy średni koszt ({position.currency}):",
                    position.average_cost,
                    0.0001,
                    999999999.99,
                    4,
                )
                if not accepted:
                    return
                self.database.reopen_position(
                    position.id, quantity, average_cost
                )
            else:
                dialog = ClosePositionDialog(position, self)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                self.database.close_position(
                    position.id,
                    sell_price=dialog.sell_price,
                    sell_date=dialog.sell_date,
                )
        except Exception as exc:
            QMessageBox.critical(self, "Błąd statusu", str(exc))
            return
        self.refresh_data()

    def set_market_price(self, position: Position) -> None:
        if position.id is None:
            QMessageBox.critical(self, "Cena rynkowa", "Pozycja nie ma identyfikatora.")
            return
        value, accepted = QInputDialog.getDouble(
            self,
            f"Cena rynkowa — {position.ticker}",
            f"Aktualna cena ({position.currency}):",
            position.current_price or position.average_cost,
            0.0001,
            999999999.99,
            4,
        )
        if not accepted:
            return
        try:
            self.database.update_position_current_price(position.id, value)
        except Exception as exc:
            QMessageBox.critical(self, "Cena rynkowa", str(exc))
            return
        self.refresh_data()

    def delete_position(self, position: Position) -> None:
        answer = QMessageBox.question(
            self,
            "Usuń pozycję",
            f"Usuń pozycję {position.ticker} wraz z historią rewizji?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.database.delete_position(position.id or 0)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd usuwania", str(exc))
            return
        self.refresh_data()

    def import_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Importuj CSV lightyear",
            str(Path.home()),
            "CSV (*.csv);;Wszystkie pliki (*)",
        )
        if not path:
            return
        try:
            result = import_lightyear_csv(Path(path), self.database)
        except Exception as exc:
            QMessageBox.critical(self, "Import lightyear", str(exc))
            return
        if result.already_imported:
            QMessageBox.information(
                self,
                "Import lightyear",
                "Plik o identycznej zawartości został już zaimportowany. "
                "Dane nie zostały zmienione.",
            )
            return
        QMessageBox.information(
            self,
            "Import lightyear",
            f"Dodano: {result.inserted}, zaktualizowano: {result.updated}, "
            f"pominięto: {result.skipped}, błędów: {len(result.errors)}",
        )
        self.refresh_data()

    def export_xlsx_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Eksport XLSX",
            str(Path.home() / "dziennik_inwestora.xlsx"),
            "Excel (*.xlsx)",
        )
        if not path:
            return
        try:
            export_xlsx(Path(path), self.database)
        except Exception as exc:
            QMessageBox.critical(self, "Eksport XLSX", str(exc))
            return
        QMessageBox.information(self, "Eksport XLSX", "Eksport zakończony.")

    def export_csv_file(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Katalog eksportu CSV", str(Path.home())
        )
        if not directory:
            return
        try:
            export_positions_csv(Path(directory) / "positions.csv", self.database)
            export_reviews_csv(Path(directory) / "reviews.csv", self.database)
        except Exception as exc:
            QMessageBox.critical(self, "Eksport CSV", str(exc))
            return
        QMessageBox.information(
            self, "Eksport CSV", "Wyeksportowano positions.csv i reviews.csv"
        )

    def export_backup_file(self) -> None:
        default = Path.home() / f"dziennik_backup_{date.today().isoformat()}.db"
        path, _ = QFileDialog.getSaveFileName(
            self, "Backup bazy", str(default), "SQLite DB (*.db);;Wszystkie pliki (*)"
        )
        if not path:
            return
        try:
            backup_database(Path(path), self.database)
        except Exception as exc:
            QMessageBox.critical(self, "Backup bazy", str(exc))
            return
        QMessageBox.information(self, "Backup bazy", "Backup zapisany.")

    def open_asset_allocation(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Alokacja aktywów")
        dialog.resize(640, 640)
        layout = QVBoxLayout(dialog)
        layout.addWidget(AssetAllocationWidget(self.database, dialog))
        dialog.exec()

    def toggle_closed(self, checked: bool) -> None:
        self.show_closed = checked
        self.refresh_data()

    def update_metrics(self) -> None:
        self.offline_metrics_message()

    def offline_metrics_message(self) -> None:
        QMessageBox.information(
            self,
            "Tryb offline",
            "Automatyczne pobieranie metryk jest wyłączone. W tej wersji dane wpisujesz ręcznie albo importujesz z CSV.",
        )

    def show_about(self) -> None:
        QMessageBox.about(
            self,
            f"O aplikacji {APP_NAME}",
            f"{APP_NAME}\n\nInwestycyjny dziennik wartości inwestora oparty o SQLite, PySide6 i jasne reguły inwestycyjne.",
        )
