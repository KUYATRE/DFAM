import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pandas as pd
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from heater_life import analyze_folder, forecast
from heater_life_dialog import HeaterLifeDialog, trend_chart


def run_rows(start, reach, ramp=False, recipe="R"):
    rows = []
    for second in range(-1, 62):
        step = "Process Start" if second < 0 else ("Process End" if second > 60 else "Heat Up")
        target = min(100, 60 + 2 * max(second, 0)) if ramp else 100
        value = min(101, 60 + 40 * max(second, 0) / reach)
        rows.append({"Time": start + pd.Timedelta(seconds=second), "Recipe Name": recipe, "Step No": 2,
                     "Step Name": step, "ZONE1(SP)": target, "ZONE1(Spike)": value,
                     " ZONE1(Profile)": 60 + max(second, 0) * 0.1})
    return rows


class HeaterTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.start = pd.Timestamp("2026-11-24 07:59:29")

    def save(self, rows):
        frame = pd.DataFrame(rows)
        for job, part in frame.groupby(frame["Step Name"].eq("Process Start").cumsum()):
            recipe = part["Recipe Name"].iloc[0]
            end = part["Time"].iloc[-1]
            path = self.root / f"TUBE01_{recipe}_{job}_{end:%Y%m%d_%H%M%S}.csv"
            part.to_csv(path, index=False, encoding="cp949")

    def history(self):
        data, issues = analyze_folder(self.root, tolerance=0)
        return {k.tc: values for k, values in data.items()}, issues

    def test_decline_and_crossing_from_individual_recipe_files(self):
        base = self.root
        for ramp in (True, False):
            with self.subTest(ramp=ramp):
                self.root = base / str(ramp)
                self.root.mkdir()
                rows = []
                for i, seconds in enumerate((30, 34, 40, 48)):
                    rows += run_rows(self.start + pd.Timedelta(minutes=3 * i), seconds, ramp)
                self.save(rows)
                data, issues = self.history()
                self.assertFalse(issues)
                spike = data["Spike"]
                self.assertEqual([r.run for r in spike], [1, 2, 3, 4])
                self.assertAlmostEqual(spike[-1].rate, 50)
                self.assertAlmostEqual(spike[-1].required, 40)
                estimate = forecast(spike)
                self.assertEqual(estimate.remaining, 1)
                self.assertLess(estimate.slope, 0)
                self.assertEqual(estimate.count, 4)
                app = QApplication.instance() or QApplication([])
                chart = trend_chart(spike, estimate, "승온 속도", 0)
                crossing = next(s for s in chart.series() if s.name() == "예상 미도달")
                self.assertEqual(crossing.at(0).x(), 5)
                chart.deleteLater()
                chart = trend_chart(spike, estimate, "예상 잔여 Run", 0)
                points = chart.series()[0].points()
                self.assertEqual([(p.x(), p.y()) for p in points], [(4, 1)])
                chart.deleteLater()
                app.processEvents()
                self.assertIn("정상 도달 이력", forecast(data["Profile"]).status)
                for i in (4, 5):
                    rows += run_rows(self.start + pd.Timedelta(minutes=3 * i), 90, ramp)
                    self.save(rows)
                    data, _ = self.history()
                    observed = forecast(data["Spike"])
                    self.assertIsNone(observed.remaining)
                    self.assertIn("최근 Run" if i == 4 else "수명 종료 의심", observed.status)

    def test_gaps_missing_sensor_partial_runs_and_changes_in_demand(self):
        rows = run_rows(self.start, 30)
        bad = run_rows(self.start + pd.Timedelta(minutes=4), 30)
        del bad[8:15]
        missing = run_rows(self.start + pd.Timedelta(minutes=6), 30)
        missing[6]["ZONE1(Spike)"] = np.nan
        isolated_peak = run_rows(self.start + pd.Timedelta(minutes=8), 80)
        isolated_peak[20]["ZONE1(Spike)"] = 120
        rows += bad + missing + isolated_peak
        rows += run_rows(self.start + pd.Timedelta(minutes=10), 80)[:-1]
        self.save(rows)
        data, issues = self.history()
        self.assertEqual([r.run for r in data["Spike"]], [1, 4])
        self.assertLess(data["Spike"][-1].peak, 100)
        self.assertEqual(forecast(data["Spike"]).count, 1)
        self.assertEqual(len(issues), 2)

    def test_file_boundaries_named_zones_actual_start_order_and_equipment(self):
        for machine in ("A", "B", "RecipeHistoryLog"):
            directory = self.root / machine / "TUBE01" / "2026"
            directory.mkdir(parents=True)
            for i, file_time in enumerate(("100300", "100200")):
                rows = run_rows(self.start + pd.Timedelta(minutes=2 * i), 40)[1:-1]
                frame = pd.DataFrame(rows).drop(columns=["Recipe Name"])
                frame.columns = [c.replace("ZONE1", "FCF") for c in frame.columns]
                path = directory / f"TUBE01_R_A_7_20261124_{file_time}.csv"
                frame.to_csv(path, index=False)
                if i == 1 and machine == "A":
                    frame.to_csv(directory.parent / path.name, index=False)
        (self.root / "TUBE01_261124_0.csv").write_text("Time,bad\n")
        data, issues = analyze_folder(self.root)
        self.assertEqual(len(issues), 1)
        self.assertIn("중복", issues[0])
        self.assertEqual({c.tube for c in data}, {str(Path(m, "TUBE01")) for m in ("A", "B")})
        for channel, readings in data.items():
            self.assertEqual((channel.zone, channel.recipe), ("FCF", "R_A"))
            self.assertEqual([r.run for r in readings], [1, 2])
            self.assertLess(readings[0].start, readings[1].start)
            self.assertTrue(readings[0].source.name.endswith("100300.csv"))

    def test_heater_menu_uses_current_process_logs_root(self):
        from main import MainWindow
        window = Mock(root_dir=self.root, proc_log_dir=self.root / "ProcLog")
        with patch("main.HeaterLifeDialog") as dialog:
            MainWindow.show_heater_life(window)
            dialog.assert_called_once_with(self.root, window)

    def test_register_named_recipe_channels(self):
        frame = pd.DataFrame(run_rows(self.start, 40))
        frame.rename(columns={"Recipe Name": "RTW1_Recipe Name", "Step No": "RTI1_Recipe Step Number",
                              "ZONE1(SP)": "RTI1_SET POINT Z1", "ZONE1(Spike)": "RTI1_STC1",
                              " ZONE1(Profile)": "RTI1_PTC1"}, inplace=True)
        frame.to_csv(self.root / "T1_R_0_20261124_080030.csv", index=False)
        data, issues = analyze_folder(self.root, tolerance=0)
        self.assertFalse(issues)
        self.assertEqual({(k.zone, k.tc) for k in data}, {("ZONE1", "Spike"), ("ZONE1", "Profile")})

    def test_stable_rates_and_new_recipe_conditions_do_not_project(self):
        rows = []
        for i in range(6):
            run = run_rows(self.start + pd.Timedelta(minutes=i * 3), 30)
            if i == 5:
                for row in run:
                    row["ZONE1(SP)"] += 30
            rows += run
        rows += run_rows(self.start + pd.Timedelta(minutes=24), 45, recipe="다른 레시피")
        self.save(rows)
        data, _ = analyze_folder(self.root)
        self.assertEqual(len(data), 4)
        spike = next(v for k, v in data.items() if k.recipe == "R" and k.tc == "Spike")
        self.assertIsNone(forecast(spike[:-1]).remaining)
        self.assertEqual(forecast(spike).count, 1)

    def test_dialog_draws_rate_and_temperature_series_for_selected_tc(self):
        app = QApplication.instance() or QApplication([])
        self.save(run_rows(self.start, 40))
        dialog = HeaterLifeDialog(self.root)
        self.addCleanup(dialog.close)
        end = monotonic() + 10
        while dialog.worker is not None and monotonic() < end:
            QTest.qWait(10)
        self.assertIsNone(dialog.worker)
        self.assertEqual(dialog.channel.count(), 2)
        chart = dialog.chart_view.chart()
        self.assertIn("목표 미도달", [s.name() for s in chart.series()])
        dialog.channel.setCurrentIndex(1)
        dialog.metric_picker.setCurrentIndex(1)
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual([s.name() for s in dialog.chart_view.chart().series()],
                         ["설정 온도", "최고 실측 (3샘플 유지)", "도달 기준"])
        app.processEvents()
