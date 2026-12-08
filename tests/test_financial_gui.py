import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QT = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(QT, "PySide6 niedostępne; nowe testy GUI niewykonane")
class FinancialGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.database import Database
        from test_investment_events import LEGACY_REVIEW_DATE, PRIMARY_ISIN
        self.primary_isin = PRIMARY_ISIN
        self.legacy_review_date = LEGACY_REVIEW_DATE
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Database(Path(self.folder.name)/"temporary.db")
        self.db.init()

    def test_preview_is_read_only_until_explicit_confirmation(self):
        from PySide6.QtWidgets import QDialogButtonBox
        from src.lightyear_reports import parse_report
        from src.ui.financial_history_dialog import ImportPreviewDialog
        from test_lightyear_events import ACCOUNT
        dialog = ImportPreviewDialog(self.db.investments,[parse_report(ACCOUNT)])
        self.assertFalse(dialog.buttons.button(QDialogButtonBox.StandardButton.Save).isEnabled())
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM investment_events").fetchone()[0],0)
        dialog.complete_box.setChecked(True)
        dialog.adopt_box.setChecked(True)
        dialog.confirm_box.setChecked(True)
        self.assertTrue(dialog.buttons.button(QDialogButtonBox.StandardButton.Save).isEnabled())
        dialog.save()
        p = self.db.get_position_by_isin(self.primary_isin)
        self.assertEqual((p.quantity,p.status),(0,"CLOSED"))

    def test_cancel_preserves_legacy_position_and_review_date(self):
        from src.lightyear_reports import parse_report
        from src.ui.financial_history_dialog import ImportPreviewDialog
        from test_lightyear_events import ACCOUNT
        from test_investment_events import legacy_position
        pid = self.db.insert_position(legacy_position())
        dialog = ImportPreviewDialog(self.db.investments,[parse_report(ACCOUNT)])
        dialog.complete_box.setChecked(True)
        dialog.adopt_box.setChecked(True)
        dialog.reject()
        p = self.db.get_position_by_id(pid)
        self.assertEqual((p.quantity,p.status,p.review_date),(12,"OPEN",self.legacy_review_date))

    def test_history_summary_and_manual_unknown_fee(self):
        from src.ui.financial_history_dialog import FinancialHistoryDialog, ManualEventDialog
        from test_lightyear_events import ACCOUNT,INCOME
        from src.lightyear_reports import parse_report
        pv = self.db.investments.preview([parse_report(ACCOUNT),parse_report(INCOME)],adopt=True,complete_history=True)
        self.db.investments.commit(pv,confirmed=True)
        dialog = FinancialHistoryDialog(self.db,self.primary_isin)
        self.assertEqual(dialog.summary_table.rowCount(),1)
        self.assertEqual(dialog.summary_table.item(0,9).text(),"191.73")
        manual = ManualEventDialog(["LY-TEST"],kind="BUY",isin=self.primary_isin)
        manual.fields["occurred_at"].setText("2018-10-26T11:35:04")
        manual.fields["quantity"].setText("7")
        manual.fields["price"].setText("41.85")
        self.assertIsNone(manual.get_event().cash)


if __name__ == "__main__":
    unittest.main()
