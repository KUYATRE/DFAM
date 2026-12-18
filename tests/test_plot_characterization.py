"""Process-log behavior captured from v3.28.0 with synthetic files."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import load_workbook
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from main import CompareDialog, CsvPlotPanel, RefLineDialog, scan_history_logs


class PlotCharacterizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.panel = CsvPlotPanel(self.root, self.root, proc_log_dir=self.root)
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.area = self.panel._areas[0]
        self.error = self.enterContext(patch.object(QMessageBox, "critical"))
        self.info = self.enterContext(patch.object(QMessageBox, "information"))

    def write(self, name, body, encoding="utf-8"):
        path = self.root / name
        path.write_text(body, encoding=encoding)
        return path

    def load_run(self):
        self.panel.load_csv(self.write(
            "run.csv", "Time,Temp,Flow,Step No,Step Name,Tube ID\n"
            "2026-01-09 12:00:00,20,1,1,Start,12\n"
            "2026-01-09 12:00:02,30,2,2,Heat,12\n"
            "2026-01-09 12:00:04,40,3,2,Heat,12\n"
            "2026-01-09 12:00:06,60,4,3,Hold,12\n"))
        self.error.assert_not_called()

    def test_cp949_headers_and_duplicate_normalized_names(self):
        path = self.write("encoded.csv", " Time , 온도 \n2026-01-09,5\n2026-01-10,7\n", "cp949")
        _, encoding = self.panel.read_csv_with_fallback(path)
        self.assertEqual(encoding, "cp949")
        self.panel.load_csv(path)
        self.assertEqual(self.area.left_series[0].name(), "L:온도")
        duplicate = self.write("dup.csv", "Time,온도, 온도\u00a0\n2026-01-09,1,2\n", "utf-8-sig")
        self.panel.load_csv(duplicate)
        self.error.assert_called_once()
        self.assertIn("duplicated after normalization", self.error.call_args.args[2])
        self.assertEqual(self.panel.csv_path, path)
        self.assertEqual(self.area.left_series[0].at(1).y(), 7)

    def test_invalid_time_duplicate_time_and_nonfinite_samples(self):
        self.panel.load_csv(self.write(
            "mixed.csv", "Time,Temp,Flow\n"
            "2026-01-09 12:00:00,10,1\n"
            "bad,88,9\n"
            "2026-01-09 12:00:01,11,inf\n"
            "2026-01-09 12:00:01,12,-inf\n"
            "2026-01-09 12:00:02,invalid,2\n"))
        self.assertTrue(self.panel.x_is_datetime)
        self.area.right_cols = ["Flow"]
        self.panel.plot()
        points = self.area.left_series[0].points()
        self.assertEqual([p.y() for p in points], [10, 11, 12])
        self.assertEqual(points[1].x(), points[2].x())
        self.assertEqual([p.y() for p in self.area.right_series[0].points()], [1, 2])

    def test_numeric_and_index_fallback_and_no_numeric_sensor(self):
        self.panel.load_csv(self.write("n.csv", "X,Temp\n1,10\n?,15\n3,20\n5,30\n"))
        self.assertFalse(self.panel.x_is_datetime)
        self.assertEqual(self.panel._min_zoom_span, 4)
        self.assertEqual([p.x() for p in self.area.left_series[0].points()], [1, 3, 5])
        self.panel.load_csv(self.write("i.csv", "X,Temp\na,11\nb,12\nc,13\n"))
        self.assertEqual(self.panel.x_col, "(index)")
        self.assertEqual([p.x() for p in self.area.left_series[0].points()], [0, 1, 2])
        self.panel.load_csv(self.write("text.csv", "X,Temp\na,cold\nb,hot\n"))
        self.assertEqual(self.panel.status.text(), "No numeric columns found")
        self.assertFalse(self.panel.plot_btn.isEnabled())
        self.assertFalse(self.area.chart.series())

    def test_manual_axis_bounds_palette_and_crosshair(self):
        self.load_run()
        panel, area = self.panel, self.area
        area.right_cols = ["Flow"]
        panel.left_scale_mode.setCurrentText("Manual")
        panel.right_scale_mode.setCurrentText("Manual")
        panel.left_ymin.setValue(80)
        panel.left_ymax.setValue(-5)
        panel.right_ymin.setValue(0)
        panel.right_ymax.setValue(5)
        panel.plot()
        self.assertEqual((area.axis_y_left.min(), area.axis_y_left.max()), (-5, 80))
        self.assertEqual((area.axis_y_right.min(), area.axis_y_right.max()), (0, 5))
        left, right = area.left_series[0], area.right_series[0]
        self.assertIn(area.axis_y_left, left.attachedAxes())
        self.assertIn(area.axis_y_right, right.attachedAxes())
        self.assertEqual([s.pen().color().name() for s in (left, right)], ["#1f77b4", "#ff7f0e"])
        self.assertEqual([s.pen().widthF() for s in (left, right)], [1.6, 1.6])
        self.assertEqual(area.axis_x_dt.format(), "MM-dd HH:mm")
        self.assertEqual(area.build_crosshair_text(left.at(1).x()),
                         "2026-01-09 12:00:02\nStep: 2 | Heat\n\n"
                         "[Left]\nL:Temp = 30\n\n[Right]\nR:Flow = 2")
        panel.btn_reset_left_scale.click()
        self.assertEqual(panel.left_scale_mode.currentText(), "Auto")
        self.assertEqual(panel.right_scale_mode.currentText(), "Manual")

    def test_graph_add_delete_and_shared_zoom_bounds(self):
        self.load_run()
        panel = self.panel
        panel.btn_add_graph.click()
        self.assertEqual(len(panel._areas), 2)
        second = panel._areas[1]
        start = self.area.left_series[0].at(0).x()
        panel._apply_zoom_from_chart(second, start + 4000, start + 2000)
        for area in panel._areas:
            self.assertEqual([p.y() for p in area.left_series[0].points()], [30, 40])
        panel._apply_zoom_from_chart(second, start, start + 1999)
        self.assertIn("minimum range", panel.status.text())
        self.assertEqual(self.area.left_series[0].at(0).y(), 30)
        panel.btn_reset_zoom.click()
        self.assertEqual([a.left_series[0].count() for a in panel._areas], [4, 4])
        second.btn_delete.click()
        self.assertEqual(panel._areas, [self.area])
        self.area.btn_delete.click()
        self.assertEqual(self.info.call_args.args[2], "At least one graph must remain.")
        self.assertEqual(panel._areas, [self.area])

    def test_mouse_drag_reset_and_double_click_reference_lines(self):
        self.panel.resize(1150, 780)
        self.panel.show()
        rows = "".join(f"2026-01-09 12:00:{i:02},{i}\n" for i in range(11))
        self.panel.load_csv(self.write("drag.csv", "Time,Temp\n" + rows))
        self.app.processEvents()
        area = self.area
        view = area.view

        def position(fraction):
            rect = area.chart.plotArea()
            return view.mapFromScene(QPointF(rect.x() + rect.width() * fraction, rect.center().y()))

        QTest.mouseMove(view.viewport(), position(0.2))
        self.assertTrue(view.tip_cross.isVisible())
        QTest.mousePress(view.viewport(), Qt.LeftButton, pos=position(0.15))
        QTest.mouseMove(view.viewport(), position(0.85))
        self.assertTrue(view._rubber.isVisible())
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=position(0.85))
        self.assertEqual([p.y() for p in area.left_series[0].points()], list(range(2, 9)))
        QTest.mouseClick(self.panel.btn_reset_zoom, Qt.LeftButton)
        self.assertEqual(area.left_series[0].count(), 11)
        middle = area.left_series[0].at(5).x()
        with patch.object(RefLineDialog, "exec", lambda dialog: QDialog.Accepted), \
                patch.object(RefLineDialog, "values", lambda dialog: (True, middle, True, "left", 3)):
            QTest.mouseDClick(view.viewport(), Qt.LeftButton, pos=position(0.5))
            QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=position(0.5))
        self.assertTrue(view._ref_hline.isVisible())
        self.assertTrue(view._ref_vline.isVisible())

    def test_alarm_tube_and_time_filter_grouping_and_reload(self):
        alarm = self.write(
            "Alarm_260109.csv", "Time,UnitID,Set,Text\n"
            "2026-01-09 12:00:02,Main,Set,First\n"
            "2026-01-09 12:00:02,TUBE02,Set, Second \n"
            "2026-01-09 12:00:02,TUBE01,Set,Wrong tube\n"
            "2026-01-09 12:00:02,TUBE02,Reset,Reset\n"
            "2026-01-09 12:00:07,Main,Set,Outside\n"
            "bad,Main,Set,Invalid\n")
        self.load_run()
        area = self.area
        self.assertEqual(area.alarm_series.count(), 1)
        self.assertEqual(area.alarm_series.color().name(), "#ff0000")
        self.assertEqual(area.alarm_series.markerSize(), 10)
        point = area.alarm_series.at(0)
        self.assertEqual(point.x(), area.left_series[0].at(1).x())
        self.assertEqual(area._alarm_text_from_key(int(point.x())),
                         "2026-01-09 12:00:02\nStep: 2 | Heat\nAlarms: 2\n1. First\n2. Second")
        alarm.write_text("Time,Text\n2026-01-09 12:00:02,Missing unit\n", encoding="utf-8")
        self.panel.plot()
        self.assertIsNone(area.alarm_series)
        self.assertFalse(area._alarm_map)

    def test_compare_step_sort_elapsed_index_and_restore_zoom(self):
        a = self.write("a.csv", "Time,Temp,Step No,Step Name,Flow\n"
                       "2026-01-09 13:00:05,30,2,Heat,5\n"
                       "2026-01-09 13:00:00,20,2,Heat,2\n"
                       "2026-01-09 12:59:59,10,1,Start,1\n")
        b = self.write("b.csv", "Time,Temp,Step Number,Step Desc\n"
                       "2026-01-10 09:00:00,11,2,Heat\n"
                       "2026-01-10 09:00:03,21,2,Heat\n")
        self.assertEqual(self.panel._common_numeric_columns([a, b]), ["Temp"])
        selections = iter([("Elapsed seconds (Δt)", "2"), ("Index", "")])

        def choose(dialog):
            mode, step = next(selections)
            dialog.y_pick.set_selected(["Temp"])
            dialog.step_no_edit.setText(step)
            dialog.x_mode.setCurrentText(mode)
            return QDialog.Accepted

        self.enterContext(patch.object(CompareDialog, "exec", choose))
        self.panel.compare_files([a, b], tube_labels={a: "T1", b: "T2"})
        area = self.area
        self.assertEqual(area.titlebar.lbl.text(), "COMPARE (Δt) | Step=2 | Heat")
        self.assertEqual([s.name() for s in area.left_series],
                         ["T1 | Step=2 | Temp", "T2 | Step=2 | Temp"])
        self.assertEqual([[(p.x(), p.y()) for p in s.points()] for s in area.left_series],
                         [[(0, 20), (5, 30)], [(0, 11), (3, 21)]])
        self.panel._apply_zoom_from_chart(area, 1, 4)
        self.assertEqual((area.axis_x_num.min(), area.axis_x_num.max()), (1, 4))
        self.panel.btn_reset_zoom.click()
        self.assertEqual((area.axis_x_num.min(), area.axis_x_num.max()), (0, 5))
        self.panel.compare_files([a, b])
        self.assertEqual(area.titlebar.lbl.text(), "COMPARE (Index)")
        self.assertEqual([(p.x(), p.y()) for p in area.left_series[0].points()],
                         [(0, 10), (1, 20), (2, 30)])
        self.load_run()
        self.assertFalse(area.compare_active)
        self.assertEqual(area.left_series[0].name(), "L:Temp")

    def test_history_excel_metadata_order_daily_totals_and_abort_counts(self):
        for tube, suffix, recipe in (("TUBE01", "", "R1"), ("TUBE02", "_AB", "R2")):
            (self.root / tube).mkdir()
            self.write(f"{tube}/Name_20260109_1200{suffix}.csv",
                       f"Job ID,Lot,Recipe Name,Unused\nJ1,L1,{recipe},Ignore\n")
        runs = scan_history_logs(self.root)
        output = self.root / "export.xlsx"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")):
            self.panel.export_history_to_excel(runs)
        self.error.assert_not_called()
        self.assertNotIn("date_label", runs)
        workbook = load_workbook(output, read_only=True)
        self.addCleanup(workbook.close)
        self.assertEqual(workbook.sheetnames, [
            "raw_files", "daily_total", "daily_by_tube", "daily_by_recipe",
            "abort_by_tube", "abort_by_recipe"])
        self.assertEqual(next(workbook["raw_files"].values), (
            "path", "tube", "recipe", "recipe_from_filename", "Job ID", "Lot", "Recipe Name",
            "job_id", "date", "time", "dt", "is_abort", "abort_flag"))
        self.assertEqual(list(workbook["daily_total"].values),
                         [("date_label", "runs", "abort_runs"), ("2026-01-09", 2, 1)])
        for group, names in (("tube", ("TUBE01", "TUBE02")), ("recipe", ("R1", "R2"))):
            for kind, counts in (("daily", (1, 1)), ("abort", (0, 1))):
                self.assertEqual(list(workbook[f"{kind}_by_{group}"].values),
                                 [("date_label", *names), ("2026-01-09", *counts)])
