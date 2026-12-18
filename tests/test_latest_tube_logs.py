import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSettings, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from latest_tube_logs import LatestTubeDialog, scan_latest_runs
from main import CompareDialog, MainWindow


class LatestTubeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def write(self, folder, name):
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Time,Temp\n2026-11-24 12:00:00,10\n2026-11-24 12:00:01,15\n")
        return path

    def wait_until(self, predicate):
        deadline = monotonic() + 6
        while not predicate() and monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(predicate())

    def test_filename_time_top_five_per_recipe_and_distinct_equipment(self):
        a, b = Path("MachineA/TUBE01"), Path("MachineB/TUBE01")
        self.write(a, "TUBE01_R_Old_J1_20261015_1200.CSV")
        for day in range(1, 9):
            path = self.write(a / "2026", f"TUBE01_R_New_J1_202611{day:02d}_120001.csv")
            os.utime(path, (100000 - day, 100000 - day))
        self.write(b, "TUBE01_R_New_J1_20261102_1200.csv")
        self.write(a, "TUBE01_R_New_J1_20261132_9999.csv")
        self.write("RecipeHistoryLog/TUBE01", "TUBE01_R_New_J1_20261201_1200.csv")
        with patch("pandas.read_csv", side_effect=AssertionError("Read a CSV while listing")):
            groups = scan_latest_runs(self.root, Event())
        self.assertEqual(set(groups), {str(a), str(b)})
        self.assertEqual([r.dt.day for r in groups[str(a)][None]], [8, 7, 6, 5, 4])
        self.assertEqual(groups[str(a)][None], groups[str(a)]["R_New"])
        self.assertEqual(groups[str(a)]["R_Old"][0].dt.month, 10)

    def test_filter_selection_override_and_comparison_reach_target_graph(self):
        a, b = Path("A/TUBE01"), Path("B/TUBE01")
        latest = self.write(a, "TUBE01_R1_J1_20261125_1200.csv")
        previous = self.write(a, "TUBE01_R1_J1_20261124_1200.csv")
        self.write(a, "TUBE01_R2_J2_20261126_1200.csv")
        other = self.write(b, latest.name)
        settings = QSettings(str(self.root / "ui.ini"), QSettings.IniFormat)
        with patch("app.main_window.QSettings", return_value=settings), patch("gas_usage_dialog.QSettings", return_value=settings):
            window = MainWindow(self.root, self.root, self.root, self.root)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        panel = window.plot_panel
        panel.add_graph()
        area = panel._areas[-1]

        def select(dialog):
            self.assertFalse(dialog.compare.isEnabled())
            for row in range(2):
                cell = dialog.table.visualItemRect(dialog.table.item(row, 0))
                QTest.mouseClick(dialog.table.viewport(), Qt.LeftButton,
                                 pos=QPoint(cell.left() + 24, cell.center().y()))
                self.assertEqual(dialog.table.item(row, 0).checkState(), Qt.Checked)
            dialog.recipe.setCurrentText("R2")
            self.assertFalse(dialog.compare.isEnabled())
            self.assertEqual(dialog.table.item(1, 3).text(), "No run for this recipe")
            dialog.recipe.setCurrentText("R1")
            self.assertTrue(dialog.compare.isEnabled())
            self.assertIn(latest, dialog.selected_runs())
            dialog.choices[str(a)].setCurrentIndex(1)
            self.assertEqual(dialog.selected_runs(), {previous: str(a), other: str(b)})
            self.assertEqual(dialog.table.item(0, 2).text(), "2026-11-24 12:00:00")
            dialog.compare.click()

        errors = []
        def interact():
            dialog = self.app.activeModalWidget()
            try:
                if isinstance(dialog, LatestTubeDialog) and dialog.recipe.isEnabled():
                    select(dialog)
                elif isinstance(dialog, CompareDialog):
                    dialog.y_pick.set_selected(["Temp"])
                    dialog._on_accept()
                elif monotonic() > deadline:
                    self.fail("Compare dialog did not become ready")
            except Exception as exc:
                errors.append(exc)
                if dialog:
                    dialog.reject()

        timer = QTimer()
        timer.timeout.connect(interact)
        deadline = monotonic() + 10
        timer.start(20)
        try:
            area.act_latest.trigger()
        finally:
            timer.stop()
        if errors:
            raise errors[0]
        self.assertTrue(area.compare_active)
        self.assertFalse(panel._areas[0].compare_active)
        self.assertEqual({s.name() for s in area.left_series}, {f"{a} | Temp", f"{b} | Temp"})
        self.assertTrue(all(s.count() == 2 for s in area.left_series))
        with patch.object(panel, "compare_files") as compare:
            QTimer.singleShot(30, lambda: self.app.activeModalWidget().reject())
            panel.compare_latest_action.trigger()
            compare.assert_not_called()

    def test_closing_while_scanning_cancels_without_blocking(self):
        entered, finished = Event(), Event()
        worker_ids = []

        def slow_scan(root, cancelled, excluded):
            worker_ids.append(get_ident())
            entered.set()
            cancelled.wait(5)
            finished.set()
            return {}

        with patch("latest_tube_logs.scan_latest_runs", side_effect=slow_scan):
            dialog = LatestTubeDialog(self.root)
            self.addCleanup(dialog.deleteLater)
            dialog.show()
            self.wait_until(entered.is_set)
            self.assertNotEqual(worker_ids[0], get_ident())
            dialog.close()
            self.assertFalse(dialog.isVisible())
            self.assertTrue(dialog.scan.cancelled.is_set())
            self.wait_until(finished.is_set)
