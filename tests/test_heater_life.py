import json
import os
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
import pandas as pd
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QTableWidgetItem, QWidget
from qfluentwidgets import BodyLabel, CardWidget, PushButton, TableWidget, Theme, setTheme

from heater_baseline import (
    HOLD,
    NORMAL,
    SUSPECT,
    Assessment,
    add_replacement,
    assess,
    connect,
    previous_approvals,
    register,
)
from heater_charts import reference_duration
from heater_life import Settings, extract_file, load_trace, scan, tags_for
from heater_life_dialog import HeaterLifeDialog
from heater_log_review import low_response_windows, window_evidence
from heater_settings import SettingsDialog, load_settings, save_settings
from heater_widgets import STATE_COLORS
from step_statistics import StepStatisticsDialog


def trace(day=0, rate=18, mv=80, initial=704, repeats=1, with_cap=False):
    sec = np.arange(repeats * 48)
    phases = sec % 48
    frame = pd.DataFrame(
        {
            "Time": pd.Timestamp("2025-01-01") + pd.Timedelta(days=day) + pd.to_timedelta(sec, unit="s"),
            "Tube ID": "T1",
            "Recipe Name": "A",
            "Step No": np.where(sec == 0, 10, np.where(sec == 1, 20, 9)),
            "Step Name": np.where(sec == 0, "Boat In", np.where(sec == 1, "Load", "Ramp")),
            "ZONE1(Spike)": initial + (phases - 11) * rate / 60,
            "ZONE1(MV)": np.where(phases >= 1, mv, 30),
            "ZONE1(SP)": 900,
            "ZONE1(Profile)": 500,
            "ZONE1(PowerW)": 3000,
        }
    )
    if with_cap:
        frame["ZONE1(MVLimit)"] = 100
    return frame


class Diagnostics(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = Settings()
        self.db = connect(self.root / "baseline.sqlite")
        self.addCleanup(self.db.close)

    def rows(self, frame, name="run.csv", cfg=None, abort=False):
        p = self.root / name
        frame.to_csv(p, index=False)
        return extract_file(p, p.name, "T1", None, cfg or self.cfg, name, abort)

    def series(self, days=8):
        return [self.rows(trace(i, 18 if i < 5 else 19 - i, repeats=2), f"r{i}.csv")[0] for i in range(days)]

    def test_irregular_regression_exact_window_and_measured_power(self):
        d = trace().drop(index=[12, 13, 22])
        d["ZONE1(Spike)"] += np.sin(np.arange(len(d))) * 0.2
        r = self.rows(d)[0]
        w = r.windows[0]
        self.assertEqual((w["entry"], w["begin"], w["end"], w["count"]), (1, 11, 41, 28))
        sub = d.loc[11:41]
        seconds = (sub.Time - sub.Time.iloc[0]).dt.total_seconds()
        self.assertAlmostEqual(r.rate, np.polyfit(seconds, sub["ZONE1(Spike)"], 1)[0] * 60)
        self.assertEqual(w["power"], 3)
        self.assertTrue(r.eligible())

    def test_per_run_median_ewma_and_separate_conditions(self):
        d = trace(repeats=3)
        for j, rate in enumerate([18, 2, 13]):
            d.loc[j * 48 : (j + 1) * 48 - 1, "ZONE1(Spike)"] = 704 + (np.arange(48) - 11) * rate / 60
        r = self.rows(d)[0]
        self.assertEqual(len(r.windows), 3)
        self.assertAlmostEqual(r.rate, 13)
        rows = self.series()
        ref = register(self.db, self.root, rows[:5], self.cfg, "approved")
        res = assess(rows, self.db, self.root, self.cfg)
        self.assertEqual([a.state for a in res[-3:]], [NORMAL, NORMAL, SUSPECT])
        self.assertEqual([a.streak for a in res[-3:]], [1, 2, 3])
        self.assertAlmostEqual(res[-3].ewma["rate"], 0.7 * 18 + 0.3 * 14)
        self.assertEqual(res[-1].baseline["id"], ref)
        self.assertIn("3 Run 연속", res[-1].evidence)
        for d in (trace(10, mv=90), trace(10, initial=720)):
            wrong = self.rows(d, "other.csv")[0]
            self.assertNotEqual(r.group(), wrong.group())
            a = assess([wrong], self.db, self.root, self.cfg)[0]
            self.assertEqual(a.state, HOLD)
            self.assertIn("일치", a.evidence)
        with self.assertRaises(ValueError):
            register(self.db, self.root, [*rows[:4], wrong], self.cfg, "")

    def test_pv_and_cap_independence(self):
        rows = self.series()
        register(self.db, self.root, rows[:5], self.cfg, "approved")
        for has_cap in (True, False):
            data = [self.rows(trace(i, 10, with_cap=has_cap), f"r{i}.csv")[0] for i in range(6, 9)]
            self.assertEqual(assess(data, self.db, self.root, self.cfg)[-1].state, SUSPECT)
        d = trace(7).drop(columns=["ZONE1(SP)", "ZONE1(Profile)"])
        self.assertTrue(self.rows(d)[0].eligible())
        info = reference_duration(load_trace(self.root / "run.csv", {}), rows[0], rows[0].windows[0], self.cfg)
        self.assertIn("PV 누락", info)

    def test_review_uses_original_records_and_checks_boat_boundaries(self):
        day = trace(rate=-2)
        day.loc[42:, ["Step No", "Step Name"]] = [7, "Boat-Out"]
        day.loc[42, "Step Name"] = ""
        prefix = day.iloc[[0]].assign(Time=pd.NaT)
        row = self.rows(pd.concat([prefix, day], ignore_index=True))[0]
        raw = load_trace(self.root / "run.csv", {})
        w = row.windows[0]
        summary, headers, records = window_evidence(raw, row, w)
        self.assertIn("Boat In 미포함 · Boat Out 미포함", summary)
        self.assertIn("샘플 수·기울기 일치", summary)
        self.assertIn("00:00:42", summary)
        self.assertEqual(headers[-2:], ["ZONE1(Spike)", "ZONE1(MV)"])
        self.assertEqual((records[0][0], records[-1][0], len(records)), (13, 43, 31))
        wrong, _, _ = window_evidence(raw, row, {**w, "end": 42})
        self.assertIn("Boat Out 포함", wrong)
        self.assertIn("저장값과 불일치", wrong)
        first, _, _ = window_evidence(raw, row, {**w, "begin": 0})
        self.assertIn("Boat In 포함", first)
        self.assertIn("시작 이전 포함", first)
        self.rows(trace(rate=-2))
        truncated, _, _ = window_evidence(load_trace(self.root / "run.csv", {}), row, w)
        self.assertIn("Boat Out 미확인", truncated)

    def test_low_response_filter_uses_each_windows_actual_mv_and_rate(self):
        r = self.rows(trace())[0]
        windows = [
            {"mv_min": lo, "mv_max": hi, "rate": rate}
            for lo, hi, rate in [(70, 90, -3), (80, 80, 0.99), (80, 80, 1.0), (69.9, 80, -1), (89, 90.1, 0)]
        ]
        item = Assessment(replace(r, windows=windows))
        self.assertEqual(low_response_windows([item], self.root), [(item, 0), (item, 1)])
        self.assertEqual(low_response_windows([item], self.root, self.root / "other.csv"), [])

    def test_window_step_evidence_includes_transitions_and_missing_tags(self):
        day = trace()
        day.loc[20:39, "Step Name"] = "Hold"
        day.loc[42:, ["Step No", "Step Name"]] = [3, "Outside"]
        row = self.rows(day)[0]
        window = row.windows[0]
        raw = load_trace(self.root / "run.csv", {})
        label = reference_duration(raw, row, window, self.cfg)
        self.assertIn("분석창 Step 9 Ramp → 9 Hold → 9 Ramp", label)
        self.assertNotIn("Outside", label)
        day.drop(columns=["Step No", "Step Name"]).to_csv(self.root / "run.csv", index=False)
        raw = load_trace(self.root / "run.csv", {})
        self.assertIn("분석창 Step 미확인", reference_duration(raw, row, row.windows[0], self.cfg))

    def test_boat_step_boundaries_for_training_and_diagnosis(self):
        day = trace(repeats=5)
        day["Step No"], day["Step Name"] = 2, "Boat In"
        day.loc[40:58, ["Step No", "Step Name"]] = [4, "Boat In Heat Up"]
        day.loc[59:136, ["Step No", "Step Name"]] = [6, "Boat In Heat Up"]
        day.loc[137:174, ["Step No", "Step Name"]] = [8, "BoAt_oUt"]
        day.loc[175:, ["Step No", "Step Name"]] = [9, "End"]
        # Name arrives one sample late. The first sample of step 8 is already Boat Out.
        day.loc[137, "Step Name"] = ""
        row = self.rows(day, cfg=replace(self.cfg, analysis_step=6))[0]
        self.assertEqual([(w["begin"], w["end"]) for w in row.windows], [(59, 89)])
        self.assertIn("이전 분석창", row.exclusions[0][2])
        # [107,137] touches Boat Out, and two more windows start after the cutoff.
        self.assertEqual(sum("Boat Out" in e[2] for e in row.exclusions), 3)
        self.assertTrue(row.eligible())
        self.assertIn("Step 이름 태그 누락", self.rows(day.drop(columns=["Step Name"]))[0].quality)
        self.assertIn("Boat In Step 미확인", self.rows(day.iloc[40:])[0].quality)
        self.assertIn("다다음 Step 미확보", self.rows(day.iloc[:59])[0].quality)
        named = day.drop(columns=["Step No"]).copy()
        named.loc[59:136, "Step Name"] = "Ramp"
        named.loc[137, "Step Name"] = "Boat Out"
        self.assertIn("Step 번호 태그 누락", self.rows(named)[0].quality)

    def test_selected_step_is_contiguous_per_zone_and_separates_baselines(self):
        day = trace(repeats=3)
        day["ZONE2(Spike)"] = day["ZONE1(Spike)"]
        day["ZONE2(MV)"] = day["ZONE1(MV)"]
        day.loc[41:88, "Step No"] = 12  # First window ends exactly on the transition.
        day.loc[92:, "Step No"] = 12
        cfg = replace(self.cfg, mappings={"T1": {"ZONE2": {"analysis_step": 12}}})
        one, two = self.rows(day, cfg=cfg)
        self.assertEqual((one.analysis_step, two.analysis_step), (9, 12))
        self.assertFalse(one.windows)
        self.assertIn("Step 9 밖", one.quality)
        self.assertEqual([w["begin"] for w in two.windows], [107])
        alternate = self.rows(day, cfg=replace(cfg, analysis_step=12))
        self.assertNotEqual(one.group(), alternate[0].group())
        self.assertEqual(two.group(), alternate[1].group())
        self.assertIn("Step 22 기록 없음", self.rows(day, cfg=replace(cfg, analysis_step=22))[0].quality)
        interrupted = trace()
        interrupted.loc[27, "Step No"] = np.nan
        self.assertFalse(self.rows(interrupted)[0].windows)

    def test_mv_break_gap_and_sensor_failures(self):
        cases = []
        df = trace()
        df.loc[25, "ZONE1(MV)"] = 75
        cases.append((df, "범위 이탈"))
        cases.append((trace().drop(index=list(range(16, 27))), "시간 결측"))
        df = trace()
        df.loc[20, "ZONE1(Spike)"] = 1800
        cases.append((df, "이상값"))
        df = trace()
        df.loc[20, "ZONE1(Spike)"] = 850
        cases.append((df, "이상값"))
        df = trace()
        df.loc[20, "ZONE1(Spike)"] = np.nan
        cases.append((df, "결측"))
        cases.append((trace().drop(columns=["ZONE1(Spike)"]), "Spike TC 태그 누락"))
        cases.append((trace().drop(columns=["ZONE1(MV)"]), "MV 태그 누락"))
        for frame, reason in cases:
            with self.subTest(reason=reason):
                r = self.rows(frame)[0]
                self.assertIn(reason, r.quality)
                self.assertIsNone(r.rate)

    def test_mv_quality_blocks_training_even_with_another_valid_window(self):
        for bad, reason in ((np.nan, "MV 결측"), (110, "MV 범위 이상값")):
            with self.subTest(reason=reason):
                day = trace(4, repeats=2)
                day.loc[25, "ZONE1(MV)"] = bad
                row = self.rows(day, "quality.csv")[0]
                self.assertEqual(len(row.windows), 1)
                self.assertIn(reason, [why for _, _, why in row.exclusions])
                good = self.series(4)
                diagnosis = assess([*good, row], self.db, self.root, self.cfg)[-1]
                self.assertIsNone(diagnosis.reference)
                self.assertIn("4개 / 최소 5개", diagnosis.evidence)

    def test_bad_timestamps_only_invalidate_affected_episode(self):
        for corruption in ("duplicate", "reverse", "missing"):
            df = trace(repeats=2)
            if corruption == "duplicate":
                df.loc[21, "Time"] = df.loc[20, "Time"]
            elif corruption == "reverse":
                df.loc[21, "Time"] = df.loc[19, "Time"]
            else:
                df.loc[21, "Time"] = pd.NaT
            r = self.rows(df)[0]
            self.assertEqual(len(r.windows), 1)
            self.assertEqual(r.windows[0]["entry"], 49)
            self.assertIn("타임스탬프", r.exclusions[0][2])

    def test_abort_before_window_and_after_window(self):
        rows = self.series()
        register(self.db, self.root, rows[:5], self.cfg, "approved")
        df = trace(8, 11, repeats=2)
        df["Abort"] = 0
        df.loc[45:, "Abort"] = 1
        r = self.rows(df)[0]
        self.assertTrue(r.aborted)
        self.assertFalse(r.eligible())
        self.assertEqual(len(r.windows), 1)
        self.assertEqual(assess([r], self.db, self.root, self.cfg)[0].state, NORMAL)
        self.assertIn("Abort", r.exclusions[-1][2])
        with self.assertRaises(ValueError):
            register(self.db, self.root, [*rows[:4], r], self.cfg, "bad")
        df["Abort"] = 1
        self.assertIn("Abort", self.rows(df)[0].quality)
        self.assertIsNone(self.rows(trace(), abort=True)[0].rate)

    def test_named_abort_run_history_and_unknown_entry(self):
        d = trace()
        d.to_csv(self.root / "TUBE01_A_1_20250101_000045_AB.csv", index=False)
        rows, issues = scan(self.root, self.cfg, self.db)
        self.assertFalse(issues)
        self.assertTrue(rows[0].aborted)
        self.assertIsNotNone(rows[0].rate)
        d["ZONE1(MV)"] = 80
        left = self.rows(d)[0]
        measured = self.rows(trace())[0]
        self.assertFalse(left.entry_observed)
        self.assertNotEqual(left.group(), measured.group())

    def test_minimum_points_thermal_and_neighbor_conditions(self):
        self.assertIn("샘플 수", self.rows(trace(), cfg=replace(self.cfg, min_points=32))[0].quality)
        a = trace()
        a["ZONE2(MV)"] = 30
        cfg = replace(self.cfg, neighbor_width=10)
        cold = self.rows(a, cfg=cfg)[0]
        self.assertEqual(cold.neighbor_band, 30)
        a["ZONE2(MV)"] = 55
        self.assertNotEqual(cold.group(), self.rows(a, cfg=cfg)[0].group())
        a["StartMode"] = "cold"
        r = self.rows(a)[0]
        a["StartMode"] = "warm"
        self.assertNotEqual(r.group(), self.rows(a)[0].group())

    def test_sustained_run_count_resets_on_recovery(self):
        rows = self.series(10)
        register(self.db, self.root, rows[:5], self.cfg, "confirmed")
        rows[7] = self.rows(trace(7, 18), "r7.csv")[0]
        result = assess(rows, self.db, self.root, self.cfg)
        self.assertEqual([a.streak for a in result[5:]], [1, 2, 0, 1, 2])
        self.assertTrue(all(a.state == NORMAL for a in result[5:]))

    def test_legacy_approvals_and_replacement(self):
        rows = self.series()
        source = [{k: getattr(r, k) for k in ("path", "stamp", "start")} for r in rows[:5]]
        with self.db:
            self.db.execute(
                "INSERT INTO heater_baselines(root,tube,zone,sources) VALUES(?,?,?,?)",
                (str(self.root), "T1", "ZONE1", json.dumps(source)),
            )
        self.assertEqual(previous_approvals(self.db, self.root, rows), list(range(5)))
        auto = assess(rows, self.db, self.root, self.cfg)[-1]
        self.assertEqual(auto.state, SUSPECT)
        self.assertEqual(auto.baseline["origin"], "자동 생성")
        old = register(self.db, self.root, rows[:5], self.cfg, "before")
        add_replacement(self.db, self.root, "T1", "ZONE1", rows[6].start, "service")
        rows = self.series(13)
        self.assertEqual(assess(rows, self.db, self.root, self.cfg)[-1].state, HOLD)
        new = register(self.db, self.root, rows[6:11], self.cfg, "after")
        a = assess(rows, self.db, self.root, self.cfg)
        self.assertEqual((a[5].baseline["id"], a[-1].baseline["id"]), (old, new))
        self.assertEqual(self.db.execute("SELECT count(*) FROM heater_baselines").fetchone()[0], 1)

    def test_tag_mapping_missing_recipe_and_zone(self):
        df = trace().rename(columns={"Time": "Clock", "ZONE1(Spike)": "Sensor", "ZONE1(MV)": "Output"})
        self.assertTrue(
            self.rows(
                df,
                cfg=Settings(
                    log_columns={"time": "Clock"}, mappings={"T1": {"ZONE1": {"spike": "Sensor", "mv": "Output"}}}
                ),
            )[0].eligible()
        )
        df = trace().drop(columns=["Recipe Name"])
        self.assertIn("Recipe", self.rows(df)[0].quality)
        self.assertTrue(self.rows(df, cfg=Settings(conditions={"run.csv": "A"}))[0].eligible())
        _, zones = tags_for(["RTI1_STC1", "RTI1_Zone 1의 제어 출력값 (MV %)", "FN(MV)"], {})
        self.assertEqual(zones["ZONE1"]["spike"], "RTI1_STC1")
        self.assertIn("FN", zones)

    def test_cache_new_files_deleted_files_and_rules(self):
        self.rows(trace())
        with self.db:
            results, _ = scan(self.root, self.cfg, self.db)
            self.db.execute("CREATE TABLE ramp_cache_v1(fake TEXT)")
        with patch("heater_life.read_csv", side_effect=AssertionError("reread")):
            self.assertEqual(scan(self.root, replace(self.cfg, alpha=0.5), self.db)[0], results)
        changed = scan(self.root, replace(self.cfg, window=20), self.db)[0]
        self.assertEqual(changed[0].windows[0]["end"], 31)
        other_step = scan(self.root, replace(self.cfg, analysis_step=12), self.db)[0]
        self.assertIn("Step 12 기록 없음", other_step[0].quality)
        with patch("heater_life.read_csv", side_effect=AssertionError("reread")):
            self.assertEqual(scan(self.root, self.cfg, self.db)[0], results)
        self.rows(trace(rate=10))
        self.assertAlmostEqual(scan(self.root, self.cfg, self.db)[0][0].rate, 10)
        (self.root / "run.csv").unlink()
        self.assertEqual(scan(self.root, self.cfg, self.db)[0], [])


class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_closed_dashboard_monitors_minimized_window_and_reuses_alarms(self):
        import subprocess
        import sys

        # Native window activation and the Windows taskbar require their own QApplication.
        tests = Path(__file__).resolve().parent
        env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(tests), os.environ.get("PYTHONPATH", ""))))
        if sys.platform == "win32":
            env["QT_QPA_PLATFORM"] = "windows"
        subprocess.run(
            [sys.executable, "-m", "unittest", "test_heater_life.UiTests.check_minimized_alarm"],
            cwd=tests.parent, env=env, check=True, timeout=90,
        )

    def check_minimized_alarm(self):
        from PySide6.QtCore import QCoreApplication, QEvent, QSettings
        from main import MainWindow

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefs = QSettings(str(root / "paths.ini"), QSettings.IniFormat)
            for day in range(5):
                trace(day).to_csv(root / f"r{day}.csv", index=False)
            with patch("app.main_window.QSettings", return_value=prefs), patch("heater_monitor.database_path", return_value=root / "diag.db"):
                window = MainWindow(root, root, root, root)
            monitor = window.heater_monitor

            def wait_for_scan():
                deadline = monotonic() + 12
                while monitor.worker and monotonic() < deadline:
                    QTest.qWait(10)
                self.assertIsNone(monitor.worker)

            try:
                window.showMinimized()
                with patch.object(QApplication, "alert", wraps=QApplication.alert) as flash:
                    QTest.qWait(25)
                    wait_for_scan()
                    self.assertTrue(window.isMinimized())
                    self.assertFalse(window.heater_badge.isHidden())
                    self.assertIn("판정 보류 1개", window.heater_button.toolTip())
                    self.assertEqual(flash.call_count, 1)
                    with patch("heater_monitor.scan", wraps=scan) as extract:
                        monitor.timer.timeout.emit()
                        dialog = HeaterLifeDialog(root, window)
                        wait_for_scan()
                        self.assertEqual(dialog.locations[0].state, HOLD)
                        self.assertIsNone(dialog.worker)
                        dialog.reject()
                        dialog.deleteLater()
                        extract.assert_not_called()
                    flash.assert_called_once_with(window)
                    for day in range(5, 8):
                        trace(day, rate=11).to_csv(root / f"r{day}.csv", index=False)
                    monitor.timer.timeout.emit()
                    wait_for_scan()
                    self.assertIn("이상 의심 1개", window.heater_button.toolTip())
                    self.assertEqual(flash.call_count, 2)
                    trace(8).to_csv(root / "r8.csv", index=False)
                    monitor.poll()
                    wait_for_scan()
                    self.assertTrue(window.heater_badge.isHidden())
                    self.assertEqual(flash.call_count, 2)
            finally:
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_alarm_from_previous_folder_does_not_reappear_after_path_change(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        from heater_monitor import HeaterMonitor

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = root / "empty"
            empty.mkdir()
            trace().to_csv(root / "first.csv", index=False)
            parent = QWidget()
            parent.root_dir = parent.history_dir = root
            monitor = HeaterMonitor(parent, root / "diag.db")
            updates = []
            monitor.alertsChanged.connect(lambda s, h: updates.append((s, h)))
            monitor.poll()
            monitor.set_sources(empty, empty)
            deadline = monotonic() + 10
            while monitor.worker and monotonic() < deadline:
                QTest.qWait(10)
            self.assertIsNone(monitor.worker)
            self.assertFalse(updates)
            self.assertFalse(monitor.alerts)
            monitor.stop()
            parent.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_step_settings_migrate_and_round_trip_global_and_zone(self):
        with patch("heater_settings.QSettings") as prefs:
            saved = prefs.return_value
            saved.value.return_value = '{"consecutive":5,"sigma":5.0}'
            cfg = load_settings("test")
            self.assertEqual((cfg.analysis_step, cfg.consecutive), (9, 5))
            dlg = SettingsDialog(cfg, "T1", "ZONE1")
            dlg.boxes["analysis_step"].setValue(12)
            col = dlg.maps.columnCount() - 1
            dlg.maps.setItem(0, col, QTableWidgetItem("9"))
            dlg.accept()
            save_settings("test", dlg.result_cfg)
            saved.value.return_value = saved.setValue.call_args.args[1]
            back = load_settings("test")
            self.assertEqual(
                (back.analysis_step, back.mappings["T1"]["ZONE1"]["analysis_step"], back.consecutive), (12, 9, 5)
            )
            dlg.deleteLater()

    def test_low_response_opens_selected_window_and_rejects_changed_source(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "r.csv"
            trace(rate=-2, repeats=2).to_csv(path, index=False)
            dlg = HeaterLifeDialog(root, database=root / "diag.sqlite")
            until = monotonic() + 15
            while dlg.worker and monotonic() < until:
                QTest.qWait(20)
            calls = []

            def inspect(dialog):
                view = dialog.findChild(TableWidget)
                calls.append(dialog.windowTitle())
                if len(calls) == 1:
                    self.assertEqual(view.rowCount(), 2)
                    view.setCurrentCell(1, 0)
                    return QDialog.Accepted
                self.assertEqual(view.rowCount(), 31)
                self.assertEqual(view.item(0, 2).text(), "59")
                labels = " ".join(label.text() for label in dialog.findChildren(QLabel))
                self.assertIn(str(path.resolve()), labels)
                self.assertIn("원본 재계산 -2.00000", labels)
                return QDialog.Rejected

            with patch.object(QDialog, "exec", inspect):
                dlg.review_low_response()
            self.assertEqual(len(calls), 2)
            self.assertEqual(dlg.window_choice.currentIndex(), 1)
            path.write_text("changed", encoding="utf-8")
            with patch("heater_life_dialog.QMessageBox.information") as info:
                dlg.review_window()
            self.assertIn("원본 누락 또는 변경", info.call_args.args[-1])
            self.assertFalse(dlg.log_button.isEnabled())
            dlg.reject()
            dlg.deleteLater()

    def test_tube_cards_match_scope_and_link_to_the_suspected_zone(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "open.csv"
            trace().to_csv(path, index=False)
            original = extract_file(path, path.name, "TUBE2", None, Settings(), "stamp", False)[0]
            parent = QWidget()
            parent.plot_panel = type("Panel", (), {"csv_path": path})()
            with patch.object(HeaterLifeDialog, "load", lambda self: None):
                dlg = HeaterLifeDialog(root, parent, database=root / "test.sqlite")

            def result(tube, zone, state, **changes):
                return Assessment(replace(original, tube=tube, zone=zone, **changes), state=state)

            rows = [
                result("TUBE2", "ZONE10", SUSPECT),
                result("TUBE2", "ZONE2", NORMAL),
                result("TUBE2", "ZONE2", SUSPECT, level=90),
                result("TUBE2", "FN", HOLD),
                result("TUBE10", "ZONE3", HOLD, path="other.csv"),
                result("TUBE2", "ZONE10", NORMAL, path="latest.csv", start="2025-02-01"),
            ]
            dlg.loaded(rows, [], "")

            def cards():
                return dlg.tube_cards.widget().findChildren(CardWidget)

            self.assertEqual(len(cards()), 1)
            status = cards()[0].findChild(BodyLabel)
            self.assertLess(status.text().index("ZONE2"), status.text().index("ZONE10"))
            self.assertEqual(status.text().count("ZONE2"), 1)
            status.linkActivated.emit("1")
            self.assertIs(dlg.selected, rows[0])
            self.assertEqual(dlg.tabs.currentIndex(), 1)
            dlg.scope.setCurrentIndex(0)
            self.assertEqual(len(cards()), 2)
            self.assertNotIn("ZONE10", cards()[0].findChild(BodyLabel).text())
            self.assertEqual(cards()[1].findChild(BodyLabel).text(), "전체 판정 보류")
            for theme, index in ((Theme.DARK, 1), (Theme.LIGHT, 0)):
                setTheme(theme, save=False)
                self.app.processEvents()
                self.assertIn(STATE_COLORS[HOLD][index], dlg.summary.text())
                for i, a in enumerate(dlg.locations):
                    self.assertEqual(dlg.over.item(i, 4).foreground().color().name(), STATE_COLORS[a.state][index])
                self.assertEqual(cards()[1].findChild(BodyLabel).darkColor.name(), STATE_COLORS[HOLD][1])
            dlg.loaded([], [], "")
            self.assertTrue(dlg.tube_cards.isHidden())
            self.assertFalse(cards())
            dlg.reject()
            parent.deleteLater()

    def test_automatic_baseline_editor_replays_only_selected_zone(self):
        from PySide6.QtCore import Qt

        from heater_reference_dialog import ReferenceDialog

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for day in range(8):
                frame = trace(day, 18 if day < 5 else 10)
                frame["ZONE2(Spike)"] = frame["ZONE1(Spike)"]
                frame["ZONE2(MV)"] = frame["ZONE1(MV)"]
                frame.to_csv(root / f"run{day}.csv", index=False)
            dlg = HeaterLifeDialog(root, database=root / "test.sqlite")
            until = monotonic() + 15
            while dlg.worker and monotonic() < until:
                QTest.qWait(20)
            self.assertEqual(len(dlg.locations), 2)
            dlg.open_location()
            zone = dlg.selected.row.zone
            unaffected = [a for a in dlg.items if a.row.zone != zone]

            def edit(dialog):
                dialog.edit.item(0, 0).setCheckState(Qt.Unchecked)
                dialog.edit.item(5, 0).setCheckState(Qt.Checked)
                dialog.commit()
                return dialog.result()

            with (
                patch.object(ReferenceDialog, "exec", edit),
                patch("heater_life_dialog.assess", wraps=assess) as replay,
            ):
                dlg.manage_reference(1)
            self.assertEqual(replay.call_count, 1)
            self.assertEqual({r.zone for r in replay.call_args.args[0]}, {zone})
            self.assertTrue(all(any(x is a for x in dlg.items) for a in unaffected))
            self.assertEqual(dlg.selected.reference["origin"], "수동 수정")

            def go_to_raw(dialog):
                dialog.open_source(0)
                return dialog.result()

            with patch.object(ReferenceDialog, "exec", go_to_raw):
                dlg.manage_reference(0)
            self.assertEqual(dlg.graph_tabs.currentIndex(), 1)
            self.assertEqual(dlg.selected.row.start, min(dlg.selected.reference["starts"]))
            self.assertIn("Spike TC", [s.name() for s in dlg.raw.chart().series()])
            dlg.reject()
            dlg.deleteLater()

    def test_reopen_after_reference_registration_shows_one_suspected_zone(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for day in range(8):
                trace(day, 18 if day < 5 else 19 - day, repeats=3).to_csv(root / f"r{day}.csv", index=False)
            from contextlib import closing

            with closing(connect(root / "diag.sqlite")) as db:
                rows, _ = scan(root, Settings(), db)
                db.commit()
                register(db, root, rows[:5], Settings(), "operator approved")
            with patch("heater_life.read_csv", side_effect=AssertionError("unchanged CSV read")):
                dlg = HeaterLifeDialog(root, database=root / "diag.sqlite")
                until = monotonic() + 15
                while dlg.worker and monotonic() < until:
                    QTest.qWait(25)
                self.assertIsNone(dlg.worker)
                self.assertIn("Heater Zone 이상 의심 1개", dlg.summary.text())
                dlg.open_location()
                self.assertEqual(dlg.selected.streak, 3)
                self.assertEqual(dlg.window_choice.count(), 3)
                self.assertIn("전력 계통", dlg.evidence.text())
                self.assertIn("EWMA", [s.name() for s in dlg.trend.chart().series()])
                dlg.reject()
                dlg.deleteLater()

    def test_dashboard_detail_raw_and_widget_theme(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "r.csv"
            trace(repeats=2).to_csv(path, index=False)
            parent = QWidget()
            parent.plot_panel = type("Panel", (), {"csv_path": path})()
            d = HeaterLifeDialog(root, parent, database=root / "diag.sqlite")
            d.show()
            until = monotonic() + 10
            while d.worker and monotonic() < until:
                QTest.qWait(30)
            self.assertIsNone(d.worker)
            self.assertEqual(d.over.rowCount(), 1, d.status.text())
            d.open_location()
            d.graph_tabs.setCurrentIndex(1)
            self.assertEqual(d.window_choice.count(), 2)
            d.window_choice.setCurrentIndex(1)
            series = {s.name(): s for s in d.raw.chart().series()}
            self.assertIn("Spike TC", series)
            self.assertIn("MV", series)
            self.assertEqual(series["분석창 시작"].at(0).x(), 59)
            self.assertEqual(series["분석창 종료"].at(0).x(), 89)
            dlg = SettingsDialog(d.cfg, "T1", "ZONE1", parent=d)
            reference = StepStatisticsDialog._table()
            for theme in (Theme.DARK, Theme.LIGHT):
                setTheme(theme, save=False)
                self.app.processEvents()
                for view in (d.over, d.runs, d.metrics, dlg.maps, dlg.conditions):
                    self.assertIs(type(view), type(reference))
                    self.assertEqual(view.styleSheet(), reference.styleSheet())
                    self.assertIs(type(view.scrollDelagate.hScrollBar), type(reference.scrollDelagate.hScrollBar))
                    self.assertIs(type(view.scrollDelagate.vScrollBar), type(reference.scrollDelagate.vScrollBar))
                self.assertIsInstance(d.config_btn, PushButton)
            dlg.accept()
            self.assertEqual(asdict(dlg.result_cfg), asdict(d.cfg))
            d.reject()
            parent.deleteLater()
