import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pandas as pd
from main import CsvPlotPanel


class ProcessPlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.panel = CsvPlotPanel(self.root)
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.area = self.panel._areas[0]

    def load_day(self, day):
        path = self.root / f"run-{day}.csv"
        path.write_text(
            "Time,Temp,Pressure\n"
            f"{day} 12:00:00.125,10,1\n"
            f"{day} 12:00:01.125,99,\n"
            f"{day} 12:00:02.625,11,2\n", encoding="utf-8")
        self.panel.load_csv(path)
        return path

    def test_missing_sensor_sample_keeps_other_sensor_peak_on_either_axis(self):
        self.load_day("2026-11-24")
        for left, right in ((["Temp", "Pressure"], []), (["Pressure"], ["Temp"])):
            with self.subTest(left=left, right=right):
                self.area.left_cols, self.area.right_cols = left, right
                self.panel.plot()
                points = {s.name(): [p.y() for p in s.points()]
                          for s in self.area.left_series + self.area.right_series}
                self.assertEqual(points["L:Pressure"], [1, 2])
                peak_axis = self.area.axis_y_right if right else self.area.axis_y_left
                self.assertGreaterEqual(peak_axis.max(), 99)
                self.assertEqual(points["R:Temp" if right else "L:Temp"], [10, 99, 11])

    def test_failed_open_keeps_source_title_and_plotted_data_together(self):
        source = self.load_day("2026-11-24")
        empty = self.root / "empty.csv"
        empty.touch()
        with patch("main.QMessageBox.critical") as error:
            self.panel.load_csv(empty)
        error.assert_called_once()
        self.assertIn(empty.name, error.call_args.args[2])
        self.panel.plot()
        self.assertEqual(self.panel.csv_path, source)
        self.assertIn(source.name, self.panel.title.text())
        self.assertEqual(self.area.titlebar.lbl.text(), source.name)
        self.assertEqual([p.y() for p in self.area.left_series[0].points()], [10, 99, 11])

    def test_switching_dates_in_either_direction_shows_all_samples(self):
        for day in ("2026-11-24", "2026-11-25", "2026-11-23"):
            with self.subTest(day=day):
                self.load_day(day)
                self.assertEqual(self.panel.dt_start.dateTime().toPython(),
                                 datetime.fromisoformat(f"{day} 12:00:00.125"))
                self.assertEqual(self.panel.dt_end.dateTime().toPython(),
                                 datetime.fromisoformat(f"{day} 12:00:02.625"))
                self.assertEqual(self.area.left_series[0].count(), 3)

    def test_step_lookup_uses_latest_sample_at_cursor_and_refreshes_on_file_switch(self):
        path = self.root / "steps.csv"
        path.write_text("Time,Temp,Step No,Step Name\n"
                        "2026-11-24 12:01,10,3,Hold\n"
                        "2026-11-24 12:00,20,1,Start\n"
                        "2026-11-24 12:00,30,2,Heat\n", encoding="utf-8")
        self.panel.load_csv(path)
        for clock, expected in (("11:59", (None, None)), ("12:00", ("2", "Heat")),
                                ("12:01", ("3", "Hold"))):
            self.assertEqual(self.panel._step_info_at(pd.Timestamp(f"2026-11-24 {clock}")), expected)
        self.load_day("2026-11-25")
        self.assertEqual(self.panel._step_info_at(pd.Timestamp("2026-11-25")), (None, None))

    def test_crosshair_reads_nearest_sample_including_endpoints_and_ties(self):
        self.load_day("2026-11-24")
        series = self.area.left_series[0]
        start = series.at(0).x()
        for offset, expected in ((-1, 10), (500, 10), (501, 99), (3000, 11)):
            self.assertEqual(self.area._find_nearest_y(series, start + offset), expected)
