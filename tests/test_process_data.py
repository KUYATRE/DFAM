"""Contracts for analytics without a running QApplication."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from process_logs import comparison, csv_data, history, plot_data, statistics


class ProcessDataTests(unittest.TestCase):
    def test_analytics_import_without_desktop_toolkit(self):
        subprocess.run([sys.executable, "-c", (
            "import sys; from process_logs import comparison, csv_data, discovery, history, "
            "plot_data, statistics; import gas_usage, heater_life, boat_history; "
            "sys.exit(bool({'PySide6', 'qfluentwidgets', 'main'} & sys.modules.keys()))"
        )], cwd=Path(__file__).resolve().parents[1], check=True, timeout=30)

    def test_column_priority_exact_normalized_substring(self):
        df = pd.DataFrame(columns=["First Step Name", "Step.No", "Step Number", "Step Desc"])
        self.assertEqual(csv_data.step_number_column(df), "Step Number")
        self.assertEqual(csv_data.step_name_column(df), "Step Desc")
        self.assertEqual(csv_data.step_number_column(df.iloc[:, :2]), "Step.No")
        self.assertEqual(csv_data.step_number_column(df.iloc[:, :1]), "First Step Name")

    def test_step_lookup_and_plot_preserve_order_and_raw_values(self):
        frame = pd.DataFrame({
            "Time": ["2026-01-01 00:00:02", "2026-01-01 00:00:00", "2026-01-01 00:00:00"],
            "Step": [3, 1, 2], "A": ["9", "inf", "bad"], "B": [0, 8, 7],
        })
        axis = csv_data.prepare_axis(frame, True)
        self.assertEqual(axis.step_times.index.tolist(), [1, 2, 0])
        self.assertEqual(csv_data.step_at(frame, axis.step_times, pd.Timestamp("2026-01-01"), "Step", None),
                         ("2", None))
        visible = plot_data.plot_frame(frame, frame["_x"].notna(), {"_x", "A", "B"}, True)
        self.assertEqual(plot_data.finite_samples(visible, "A").tolist(), [9])
        self.assertEqual(plot_data.finite_samples(visible, "B").tolist(), [0, 8, 7])
        self.assertEqual(frame["A"].tolist(), ["9", "inf", "bad"])
        self.assertEqual(frame["_x"].dtype, "datetime64[ns]")

    def test_reference_and_comparison_use_distinct_ordering_rules(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "run.csv"
            path.write_text("Time,Step,Temp\n2026-01-01 01:00:03,1,30\n"
                            "2026-01-01 01:00:00,1,20\n", encoding="utf-8")
            stats = statistics.load_reference(path)
            self.assertTrue(pd.isna(stats.summary.iloc[0]["Duration (s)"]))
            self.assertEqual(stats.metrics.iloc[0]["Mean"], 25)
            curves = list(comparison.comparison_series([path], "Elapsed", ["Temp"], "1", set()))
            self.assertEqual(curves[0][2].tolist(), [0, 3])
            self.assertEqual(curves[0][3].tolist(), [20, 30])

    def test_history_snapshot_lasts_until_force_or_directory_change(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cache = history.HistoryCache()
            empty = cache.get(root)
            (root / "R_20260101_1300.csv").write_text("Job ID,Recipe Name\nJ,R\n", encoding="utf-8")
            self.assertIs(cache.get(root), empty)
            self.assertEqual(len(cache.get(root, force=True)), 1)
            self.assertTrue(cache.get(root / "absent").empty)

    def test_history_sort_does_not_change_raw_frame(self):
        frame = pd.DataFrame({"path": list("abcdef"), "tube": list("ABCBDE"),
                              "date_dt": pd.to_datetime(["2026-01-01"] * 2 + ["2026-01-02"] * 4)})
        dates, groups, data = history.daily_pivot(frame, "Total", "Count desc")
        self.assertEqual((dates, groups, data), (["2026-01-02", "2026-01-01"], ["Total"], {"Total": [4, 2]}))
        self.assertEqual(history.collapse_recipe_top4(history.pie_data(frame, "Total")[1]),
                         {"B": 2, "A": 1, "C": 1, "D": 1, "Others": 1})
        self.assertNotIn("date_label", frame)
