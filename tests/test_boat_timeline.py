import os
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QDate, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from boat_history import RunIndex, load_boat_history
from boat_timeline import BoatTimelineDialog


HEADER = "JobID,BoatID,BoatRCount,RecipeName,Step,RunTime,CycleTime,StartTime,EndTime,Status\n"


class BoatHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        before = "8,0012,4,증착,3,,,2026-11-26 23:45:00,2026-11-27 00:15:00,R_ABORT[1]\n"
        after = "8,0012,5,증착,4,,,2026-11-27 05:00:00,2026-11-27 06:00:00,ABORT\n"
        rework = "9,0012,6,증착,5,,,2026-11-27 06:01:00,2026-11-27 07:00:00,REWORK[2]\n"
        again = "10,0012,7,증착,6,,,2026-11-27 07:01:00,2026-11-27 08:00:00,ABORT\n"
        normal = "11,33,8,증착,6,,,2026-11-27 07:01:00,2026-11-27 08:00:00,NORMAL\n"
        self.write("TUBE01", "TUBE01_261127.csv", before + again + normal)
        self.write("TUBE02", "TUBE02_261127.csv", rework + after + after, encoding="cp949")

    def write(self, tube, name, rows, encoding="utf-8-sig"):
        directory = self.root / tube
        directory.mkdir(exist_ok=True)
        (directory / name).write_text(HEADER + rows, encoding=encoding)

    def test_cross_tube_streaks_retries_duplicates_and_invalid_rows(self):
        self.write("TUBE02", "bad.csv", "1,4,0,R,1,,,bad,2026-11-27 10:00:00,ABORT\n")
        (self.root / "foreign.csv").write_text("Time,Temperature\n", encoding="utf-8")
        runs, issues = load_boat_history(self.root)
        self.assertEqual([r.streak for r in runs if r.boat == "0012"], [1, 2, 0, 1])
        self.assertEqual(Counter(r.kind for r in runs), {"ABORT": 3, "REWORK": 1, "NORMAL": 1})
        self.assertEqual(len(issues), 2)
        self.assertEqual(runs[1].recipe, "증착")

    def wait_loaded(self, dialog):
        deadline = monotonic() + 10
        while dialog.scan and monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(dialog.scan)

    def close_dialog(self, dialog):
        dialog.close()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_recent_preview_is_completed_with_older_runs_and_overlapping_intervals(self):
        self.write("TUBE01", "TUBE01_261123.csv",
                   "0,0012,0,R,1,,,2026-11-23 10:00:00,2026-11-23 11:00:00,ABORT\n"
                   "0,0033,0,R,1,,,2026-11-23 10:00:00,2026-11-28 11:00:00,NORMAL\n")
        previews = []
        runs, _ = load_boat_history(self.root, preview=previews.append)
        self.assertEqual(len(previews), 1)
        self.assertEqual(len(previews[0]), 5)
        self.assertEqual([r.streak for r in runs if r.boat == "0012"], [1, 2, 3, 0, 1])
        selected = RunIndex(runs).between(datetime(2026, 11, 28), datetime(2026, 11, 29))
        self.assertEqual([r.boat for r in selected], ["0033"])

    def test_filters_clip_overnight_without_recalculating_streak_and_bar_selects_run(self):
        dialog = BoatTimelineDialog(self.root)
        self.addCleanup(self.close_dialog, dialog)
        dialog.show()
        self.wait_loaded(dialog)
        for days in (1, 2, 7):
            dialog.recent_days(days)
            self.assertEqual(dialog.first.date().daysTo(dialog.last.date()), days - 1)
        dialog.first.setDate(QDate(2026, 11, 27))
        dialog.abort_only.setChecked(True)
        self.assertEqual(len(dialog.details.runs), 3)
        dialog.tube.setCurrentText("TUBE02")
        self.assertEqual([r.streak for r in dialog.details.runs], [2])
        self.assertIn("50.0%", dialog.summary.text())
        index = dialog.timeline_model.index(0, 0)
        rect = dialog.timeline.visualRect(index)
        _, _, bar = next(dialog.timeline.itemDelegate().bars(index, rect))
        QTest.mouseClick(dialog.timeline.viewport(), Qt.LeftButton, pos=bar.center().toPoint())
        self.assertEqual([i.row() for i in dialog.table.selectionModel().selectedRows()], [0])
        dialog.reload()
        self.wait_loaded(dialog)
        self.assertEqual(dialog.tube.currentText(), "TUBE02")
        dialog.boat.setCurrentText("33")
        self.assertEqual(dialog.details.rowCount(), 0)
        self.assertEqual(dialog.timeline_model.rowCount(), 0)


if __name__ == "__main__":
    unittest.main()
