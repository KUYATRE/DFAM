import os
import unittest
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QDate, QEvent, QSettings, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from boat_history import BoatGap, RunIndex, load_boat_history
from boat_timeline import BoatTimelineDialog, PHASES, RunBars, gap_segments, standard_times
from step_statistics import StepStatisticsDialog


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

    def test_timeline_and_details_scroll_like_step_statistics(self):
        self.write("TUBE03", "TUBE03_261127.csv", "".join(
            f"{i},{1000+i},1,R,1,,,2026-11-27 05:00:00,2026-11-27 06:00:00,NORMAL\n"
            for i in range(80)))
        reference = StepStatisticsDialog._table()
        self.addCleanup(reference.deleteLater)
        dialog = BoatTimelineDialog(self.root)
        self.addCleanup(self.close_dialog, dialog)
        dialog.show()
        self.wait_loaded(dialog)
        dialog.scale.setCurrentIndex(2)
        self.app.processEvents()
        for view in (dialog.timeline, dialog.table):
            self.assertEqual(view.verticalHeader().defaultSectionSize(), reference.verticalHeader().defaultSectionSize())
            self.assertEqual(view.alternatingRowColors(), reference.alternatingRowColors())
            for bar, native in ((view.scrollDelagate.hScrollBar, view.horizontalScrollBar()),
                                (view.scrollDelagate.vScrollBar, view.verticalScrollBar())):
                self.assertIs(type(bar), type(reference.scrollDelagate.vScrollBar))
                self.assertTrue(bar.isVisible())
                target = min(33, bar.maximum())
                self.assertGreater(target, 0)
                bar.setValue(target, useAni=False)
                self.assertEqual(native.value(), target)

    def test_reset_uses_next_run_of_same_boat_and_gaps_skip_overlaps(self):
        first = load_boat_history(self.root)[0][0]
        start = first.start

        def interval(begin, end, count, tube):
            return replace(first, start=start + timedelta(minutes=begin), end=start + timedelta(minutes=end),
                           count=count, tube=tube)

        outer = interval(0, 20, "8", "T1")
        other_boat = replace(outer, boat="33")
        inner = interval(5, 10, "9", "T1")
        reset = interval(70, 80, "01.0", "T2")
        repeat = interval(85, 90, "1", "T2")
        unknown = interval(95, 100, "", "T2")
        index = RunIndex([outer, other_boat, inner, reset, repeat, unknown])
        self.assertEqual(index.reset_after, {inner})
        self.assertEqual(reset.count_number, 1)
        self.assertIsNone(unknown.count_number)
        gaps = list(index.gaps_between(start + timedelta(minutes=30), start + timedelta(minutes=40)))
        self.assertEqual(gaps, [BoatGap(outer, reset)])
        self.assertEqual(list(index.gaps_between(outer.end, reset.start, boat="33")), [])

    def test_cycle_start_when_abort_repeats_count_or_first_attempt_fails(self):
        self.write("TUBE01", "cycle.csv",
                   "1,007,1,R,1,,,2026-11-27 00:00:00,2026-11-27 01:00:00,NORMAL\n"
                   "2,007,2,R,1,,,2026-11-27 04:00:00,2026-11-27 05:00:00,REWORK\n"
                   "3,007,0,R,1,,,2026-11-27 06:00:00,2026-11-27 07:00:00,ABORT\n"
                   "3,007,1,R,1,,,2026-11-27 08:00:00,2026-11-27 09:00:00,REWORK\n"
                   "4,007,3,R,1,,,2026-11-27 10:00:00,2026-11-27 11:00:00,NORMAL\n"
                   "5,007,1,R,1,,,2026-11-27 12:00:00,2026-11-27 13:00:00,NORMAL\n")
        self.write("TUBE02", "retry.csv",
                   "2,007,1,R,1,,,2026-11-27 02:00:00,2026-11-27 03:00:00,ABORT\n"
                   "6,008,1,R,1,,,2026-11-27 02:00:00,2026-11-27 03:00:00,ABORT\n")
        dialog = BoatTimelineDialog(self.root)
        self.addCleanup(self.close_dialog, dialog)
        self.wait_loaded(dialog)
        starts = dialog.index.first_runs
        self.assertEqual(sorted((r.boat, r.start.hour) for r in starts), [("007", 0), ("007", 6), ("007", 12)])
        dialog.boat.setCurrentText("007")
        dialog.tube.setCurrentText("TUBE02")
        dialog.abort_only.setChecked(True)
        for mode in ("Boat 기준", "Tube 기준"):
            dialog.view_mode.setCurrentText(mode)
            self.assertEqual([r.count for r in dialog.details.runs], ["1"])
            self.assertNotIn(dialog.details.runs[0], dialog.timeline_model.first_runs)

    def test_hover_follows_run_and_clears_on_exit_and_view_change(self):
        dialog = BoatTimelineDialog(self.root)
        self.addCleanup(self.close_dialog, dialog)
        dialog.show()
        self.wait_loaded(dialog)
        dialog.first.setDate(QDate(2026, 11, 27))
        dialog.scale.setCurrentText("폭 맞춤")
        bars = dialog.timeline.itemDelegate()
        viewport = dialog.timeline.viewport()
        for mode in ("Boat 기준", "Tube 기준"):
            dialog.view_mode.setCurrentText(mode)
            self.app.processEvents()  # Settle header and scrollbar geometry before targeting a bar.
            self.assertIsNone(bars.hovered_run)
            index = dialog.timeline_model.index(0, 0)
            entries = list(bars.bars(index, dialog.timeline.visualRect(index)))
            for _, run, bar in entries[-2:]:
                QTest.mouseMove(viewport, bar.center().toPoint())
                self.assertIs(bars.hovered_run, run)
                self.assertTrue(bars.tip.isVisible())
                self.assertIn(run.status, bars.tip.text())
                self.assertIn(str(run.start), bars.tip.text())
        QCoreApplication.sendEvent(viewport, QEvent(QEvent.Leave))
        self.assertIsNone(bars.hovered_run)
        self.assertFalse(bars.tip.isVisible())

    def test_phase_lengths_and_threshold_to_the_second(self):
        first, following = load_boat_history(self.root)[0][:2]
        seconds = tuple(n for _, n, _ in PHASES)
        for elapsed, lengths in ((0, []), (121, [120, 1]), (1650, list(seconds)),
                                 (1651, [*seconds, 1])):
            gap = BoatGap(first, replace(following, start=first.end + timedelta(seconds=elapsed)))
            segments = list(gap_segments(gap, seconds))
            self.assertEqual([(b - a).total_seconds() for a, b, _, _ in segments], lengths)
        self.assertEqual(segments[-1][2], "표준 초과")
        self.assertEqual([s[2] for s in gap_segments(gap, (0, 0, 0, 0))], ["표준 초과"])

    def test_gap_hover_distinguishes_tube_idle_from_incoming_boat_wait(self):
        self.root = self.root / "line"
        self.root.mkdir()
        self.write("T1", "a.csv",
                   "1,A,1,R,1,,,2026-11-27 06:00:00,2026-11-27 07:00:00,NORMAL\n"
                   "2,B,2,R,1,,,2026-11-27 07:10:00,2026-11-27 08:00:00,NORMAL\n")
        self.write("T2", "b.csv",
                   "3,B,1,R,1,,,2026-11-27 03:00:00,2026-11-27 05:00:00,NORMAL\n")
        dialog = BoatTimelineDialog(self.root)
        self.addCleanup(self.close_dialog, dialog)
        dialog.show()
        self.wait_loaded(dialog)
        dialog.recent_days(1)
        dialog.scale.setCurrentText("폭 맞춤")
        model, view = dialog.timeline_model, dialog.timeline
        delegate, viewport = view.itemDelegate(), view.viewport()
        for mode, lane in (("Boat 기준", "B"), ("Tube 기준", "T1")):
            dialog.view_mode.setCurrentText(mode)
            self.app.processEvents()
            self.assertIsNone(delegate.hovered_gap)
            row = next(i for i, (name, _) in enumerate(model.lanes) if name == lane)
            item = model.index(row, 0)
            rect = view.visualRect(item)
            pieces = list(delegate.gap_bars(item, rect))
            gap, _, _, bar = max(pieces, key=lambda piece: piece[3].width())
            point = bar.center().toPoint()
            QTest.mouseMove(viewport, point)
            self.assertIs(delegate.hovered_gap, gap)
            self.assertIsNone(delegate.hovered_run)
            self.assertIn("130분 00초", delegate.tip.text())
            if model.by_tube:
                self.assertIn("Tube 유휴시간 10분 00초", delegate.tip.text())
                self.assertIn("Boat A → Boat B", delegate.tip.text())
            else:
                self.assertIn("초과 102분 30초", delegate.tip.text())
            _, following, run_bar = list(delegate.bars(item, rect))[-1]
            QTest.mouseMove(viewport, run_bar.center().toPoint())
            self.assertIs(delegate.hovered_run, following)
            self.assertIsNone(delegate.hovered_gap)
            self.assertIn("130분 00초", delegate.tip.text())
        dialog.abort_only.setChecked(True)
        self.assertFalse(any(model.lane_gaps))
        self.assertFalse(delegate.tip.isVisible())

    def test_tube_gap_crosses_date_boundary_and_excludes_overlapping_occupancy(self):
        first = load_boat_history(self.root)[0][0]
        start = first.start
        nested = replace(first, boat="B", start=start + timedelta(minutes=2), end=first.end - timedelta(minutes=1))
        last = replace(first, boat="C", start=first.end + timedelta(days=2), end=first.end + timedelta(days=3))
        index = RunIndex([first, nested, last])
        middle = first.end + timedelta(hours=1)
        self.assertEqual(list(index.gaps_between(middle, middle + timedelta(minutes=1), by_tube=True)),
                         [BoatGap(first, last)])
        self.assertNotIn(last, index.previous_boat_end)

    def test_boat_order_follows_latest_visible_end_and_tube_order_stays_numeric(self):
        self.write("TUBE06", "a.csv",
                   "1,ZZ,1,R,1,,,2026-11-27 01:00:00,2026-11-27 09:00:00,NORMAL\n"
                   "2,AA,1,R,1,,,2026-11-27 06:00:00,2026-11-27 06:30:00,ABORT\n")
        dialog = BoatTimelineDialog(self.root)
        self.addCleanup(self.close_dialog, dialog)
        self.wait_loaded(dialog)
        model = dialog.timeline_model
        self.assertEqual([name for name, _ in model.lanes], ["ZZ", "33", "0012", "AA"])
        dialog.abort_only.setChecked(True)
        self.assertEqual([name for name, _ in model.lanes], ["0012", "AA"])
        dialog.view_mode.setCurrentText("Tube 기준")
        self.assertEqual([name for name, _ in model.lanes], ["TUBE01", "TUBE02", "TUBE06"])

    def test_tube_labels_filters_and_timing_editor(self):
        settings = QSettings(str(self.root / "test.ini"), QSettings.IniFormat)
        with patch("boat_timeline.QSettings", return_value=settings):
            dialog = BoatTimelineDialog(self.root)
        self.addCleanup(self.close_dialog, dialog)
        dialog.show()
        self.wait_loaded(dialog)
        model = dialog.timeline_model
        normal = next(r for r in dialog.details.runs if r.kind == "NORMAL")
        self.assertEqual(RunBars.label(normal, model.by_tube), "8")
        dialog.abort_only.setChecked(True)
        # Only adjacent aborts may be connected; the intervening rework stays hidden.
        self.assertEqual([g.following.streak for row in model.lane_gaps for g in row], [2])
        dialog.abort_only.setChecked(False)
        dialog.view_mode.setCurrentText("Tube 기준")
        self.assertEqual({name for name, _ in model.lanes}, {"TUBE01", "TUBE02"})
        for tube, row in model.lanes:
            for number, run in row:
                self.assertEqual(tube, run.tube)
                self.assertIs(dialog.details.runs[number], run)
                self.assertEqual(RunBars.label(run, model.by_tube), run.boat)
        for (tube, _), gaps in zip(model.lanes, model.lane_gaps):
            for gap in gaps:
                self.assertEqual((tube, tube), (gap.previous.tube, gap.following.tube))
        self.assertTrue(any(model.lane_gaps))
        dialog.view_mode.setCurrentText("Boat 기준")

        def edit(accept):
            editor = QApplication.activeModalWidget()
            editor.inputs[3][1].setValue(45 if accept else 0)
            if accept:
                editor.accept()
            else:
                editor.reject()

        for accept in (True, False):
            QTimer.singleShot(0, lambda: edit(accept))
            dialog.timing_button.click()
            self.assertEqual(model.seconds, (120, 900, 300, 345))
            self.assertEqual(standard_times(settings), model.seconds)


if __name__ == "__main__":
    unittest.main()
