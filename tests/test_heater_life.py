import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pandas as pd
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableWidgetSelectionRange, QWidget

from heater_baseline import CAUTION, HOLD, NORMAL, SUSPECT, add_replacement, assess, connect, register
from heater_life import Ramp, Settings, extract_file, scan, tags_for
from heater_life_dialog import HeaterLifeDialog
from heater_settings import SettingsDialog


def trace():
    return pd.DataFrame(
        {
            "Time": [datetime(2025, 1, 1) + timedelta(seconds=s) for s in [0, 1, 3, 6]],
            "Recipe Name": ["R"] * 4,
            "Tube ID": ["T1"] * 4,
            "Step No": [1] * 4,
            "Step Name": ["Heat"] * 4,
            "ZOnE1(Profile)": [690, 700, 720, 750],
            "ZONE1(SP)": [750] * 4,
            "ZONE1(MV)": [10, 40, 80, 80],
            "ZONE1(MVLimit)": [80] * 4,
            "ZONE1(PowerW)": [2000] * 4,
        }
    )


class Extraction(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "sample.csv"

    def read(self, frame, cfg=None, aborted=False):
        frame.to_csv(self.path, index=False)
        return extract_file(self.path, self.path.name, "", None, cfg or Settings(), "stamp", aborted)[0]

    def test_interpolation_weighted_commands_and_energy(self):
        cfg = Settings(mappings={"T1": {"ZONE1": {"cap": 65}}})
        r = self.read(trace(), cfg)
        self.assertTrue(r.eligible(), r.quality)
        self.assertEqual((r.begin_s, r.end_s, r.duration, r.rate), (1, 4, 3, 600))
        self.assertAlmostEqual(r.mv, 160 / 3)
        self.assertEqual(r.cap, 80)
        self.assertEqual(r.cap_seconds, 1)
        self.assertAlmostEqual(r.saturation, 100 / 3)
        self.assertAlmostEqual(r.lag, 35)
        self.assertAlmostEqual(r.power, 2)
        self.assertAlmostEqual(r.energy, 2 * 3 / 3600)

    def test_missing_cap_manual_cap_and_missing_optional_power(self):
        df = trace().drop(columns=["ZONE1(MVLimit)", "ZONE1(PowerW)"])
        r = self.read(df)
        self.assertIn("상한", r.quality)
        self.assertIsNone(r.saturation)
        self.assertIsNotNone(r.mv)
        r = self.read(df, Settings(mappings={"T1": {"ZONE1": {"cap": 90}}}))
        self.assertTrue(r.eligible(), r.quality)
        self.assertIsNone(r.energy)
        self.assertEqual(r.saturation, 0)

    def test_partial_and_bad_time_data(self):
        df = trace()
        df.loc[3, "ZOnE1(Profile)"] = 725
        r = self.read(df)
        self.assertIn("미도달", r.quality)
        self.assertIsNone(r.duration)
        self.assertIsNotNone(r.mv)
        r = self.read(trace(), Settings(max_gap=2))
        self.assertIn("시간 결측", r.quality)
        self.assertIsNone(r.duration)
        self.assertIsNone(r.cap_seconds)
        df = trace()
        df.loc[1, "ZONE1(MV)"] = float("nan")
        r = self.read(df)
        self.assertIsNone(r.mv)
        self.assertIsNotNone(r.duration)
        self.assertFalse(r.eligible())
        df = trace().iloc[[0, 2, 1, 3]]
        with self.assertRaisesRegex(ValueError, "역순"):
            self.read(df)

    def test_abort_unidentified_step_and_recipe(self):
        self.assertIn("Abort", self.read(trace(), aborted=True).quality)
        df = trace().drop(columns=["Recipe Name", "Step No", "Step Name"])
        self.assertIn("식별 실패", self.read(df).quality)
        df["ZONE1(SP)"] = [700, 710, 730, 750]
        r = self.read(df)
        self.assertIn("레시피 미확인", r.quality)
        cfg = Settings(conditions={"sample.csv": "확인한 공정 A"})
        r = self.read(df, cfg)
        self.assertTrue(r.eligible(), r.quality)
        self.assertEqual(r.recipe, "확인한 공정 A")
        self.assertIn("SV Ramp", r.step)

    def test_external_air_hold_and_missing_cap_tag(self):
        df = trace()
        df["ZOnE1(Profile)"] = [699, 701, 699, 700]
        df["Step Name"] = "Hold"
        self.assertIn("식별 실패", self.read(df).quality)
        df = trace()
        df["ZONE1(MVLimit)"] = float("nan")
        r = self.read(df, Settings(mappings={"T1": {"ZONE1": {"cap": 90}}}))
        self.assertEqual((r.cap, r.cap_source), (90, "사용자 등록"))
        df["ZONE1(MVLimit)"] = [80, 80, 85, 85]
        r = self.read(df, Settings(mappings={"T1": {"ZONE1": {"cap": 90}}}))
        self.assertIn("변경", r.quality)
        self.assertIsNone(r.saturation)

    def test_history_abort_shift_exclusion_and_idle(self):
        tube = self.root / "TUBE01"
        tube.mkdir()
        first = tube / "TUBE01_R_1_20250101_000006.csv"
        trace().to_csv(first, index=False)
        second = tube / "TUBE01_R_2_20250102_000006.csv"
        df = trace()
        df["Time"] += pd.Timedelta(days=1)
        df.to_csv(second, index=False)
        trace().to_csv(self.root / "TUBE01_250101_0.csv", index=False)
        h = self.root / "RecipeHistoryLog"
        (h / "TUBE01").mkdir(parents=True)
        (h / "TUBE01" / "R_20250101_000006_AB.csv").touch()
        rows, issues = scan(self.root, Settings(cold_idle_hours=12), None, history_dir=h)
        self.assertEqual((len(rows), issues), (2, []))
        self.assertIn("Abort", rows[0].quality)
        self.assertEqual(rows[1].mode, "냉간 추정")
        self.assertAlmostEqual(rows[1].idle_hours, 24 - 6 / 3600)

    def test_zone_register_aliases_and_overrides(self):
        df = trace().rename(columns={"Time": "clock", "Tube ID": "furnace", "Step No": "phase", "ZONE1(MV)": "out"})
        cfg = Settings(
            log_columns={"time": "clock", "tubeid": "furnace", "stepno": "phase"},
            mappings={"T1": {"ZONE1": {"mv": "out"}}},
        )
        measured = self.read(df, cfg)
        self.assertTrue(measured.eligible(), measured.quality)
        self.assertEqual(measured.tube, "T1")
        cols = [
            "RTI1_PTC1",
            "RTI1_SET POINT Z1",
            "RTI1_Zone 1의 제어 출력값 (MV %)",
            "custom",
            "FN(Profile)",
            "FN(SP)",
            "FN(MV)",
            "N2(SP)",
        ]
        _, zones = tags_for(cols, {"ZONE1": {"mv": "custom"}})
        self.assertEqual(set(zones), {"ZONE1", "FN"})
        self.assertEqual(zones["ZONE1"]["pv"], cols[0])
        self.assertEqual(zones["ZONE1"]["mv"], "custom")
        self.assertEqual(zones["FN"]["sv"], "FN(SP)")

    def test_cache_reopen_change_and_delete(self):
        db = connect(self.root / "audit.db")
        self.addCleanup(db.close)
        trace().to_csv(self.path, index=False)
        cfg = Settings()
        r, _ = scan(self.root, cfg, db)
        db.commit()
        with patch("heater_life.read_csv", side_effect=AssertionError("unexpected reread")):
            self.assertEqual(scan(self.root, replace(cfg, alpha=0.8), db)[0], r)
        df = trace().drop(columns=["ZONE1(MVLimit)"])
        df.to_csv(self.path, index=False)
        self.assertIsNone(scan(self.root, cfg, db)[0][0].cap)
        self.path.unlink()
        self.assertEqual(scan(self.root, cfg, db)[0], [])


def sample(i, **changes):
    day = datetime(2025, 1, 1) + timedelta(days=i)
    r = Ramp(
        path=f"run{i}.csv",
        tube="T",
        zone="Z",
        recipe="R",
        step="Heat",
        start=str(day),
        end=str(day + timedelta(minutes=10)),
        low=700,
        high=730,
        tag_signature="tags",
        stamp=str(i),
        reached=True,
        duration=100.0,
        rate=18.0,
        mv=60.0,
        cap=90.0,
        saturation=2.0,
        cap_seconds=2.0,
        lag=10.0,
    )
    return replace(r, **changes)


class Judgment(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = connect(self.root / "diag.sqlite")
        self.addCleanup(self.db.close)
        self.cfg = Settings()
        self.training = [sample(i) for i in range(5)]

    def score(self, rows):
        return assess(rows, self.db, self.root, self.cfg)

    def train(self):
        return register(self.db, self.root, self.training, self.cfg, "검증 정상")

    def test_fixed_baseline_no_lookahead_and_minimum(self):
        self.assertTrue(all(a.state == HOLD for a in self.score(self.training)))
        with self.assertRaises(ValueError):
            register(self.db, self.root, self.training[:4], self.cfg, "")
        self.train()
        self.assertEqual(self.score([*self.training, sample(6)])[-1].state, NORMAL)
        self.assertTrue(all(a.state == HOLD for a in self.score(self.training)))
        self.assertEqual(self.db.execute("SELECT count(*), n FROM heater_baselines").fetchone()[:], (1, 5))
        with self.assertRaises(ValueError):
            register(self.db, self.root, [*self.training[:-1], sample(5, quality="Abort 기록")], self.cfg, "")

    def test_output_reserve_before_slower_heating(self):
        self.train()
        rows = [sample(i, mv=80.0) for i in range(5, 8)]
        a = self.score(rows)
        self.assertEqual([x.state for x in a], [NORMAL, NORMAL, CAUTION])
        self.assertAlmostEqual(a[0].ewma["mv"], 66.0)
        self.assertIn("3회 연속", a[-1].evidence)
        self.assertEqual(a[-1].row.duration, a[-1].baseline["stats"]["duration"]["center"])

    def test_saturation_plus_time_or_lag_and_reset(self):
        self.train()
        for changes in ({"duration": 150.0}, {"lag": 35.0}):
            rows = [sample(i, saturation=70.0, **changes) for i in range(5, 8)]
            self.assertEqual(self.score(rows)[-1].state, SUSPECT)
            rows.insert(2, sample(7, cap=None, quality="상한 결측"))
            rows[-1] = replace(rows[-1], start=sample(8).start, end=sample(8).end)
            self.assertEqual(self.score(rows)[-1].state, NORMAL)
        self.assertEqual(self.score([sample(i, duration=160.0) for i in range(5, 12)])[-1].state, NORMAL)

    def test_replacement_and_archived_evidence(self):
        old = self.train()
        self.score([sample(6)])
        add_replacement(self.db, self.root, "T", "Z", sample(7).start, "정비 교체")
        rows = [sample(i, mv=55.0) for i in range(7, 12)]
        self.assertEqual(self.score(rows)[-1].state, HOLD)
        with self.assertRaises(ValueError):
            register(self.db, self.root, [*self.training[:4], rows[0]], self.cfg, "혼합")
        new = register(self.db, self.root, rows, self.cfg, "교체 후")
        a = self.score([sample(6), sample(12)])
        self.assertEqual([x.baseline["id"] for x in a], [old, new])
        self.assertNotEqual(a[0].epoch, a[1].epoch)
        previous = self.db.execute("SELECT state FROM heater_history WHERE baseline=?", (old,)).fetchall()
        self.assertIn(NORMAL, [x[0] for x in previous])


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait_for_rows(self, dlg):
        end = monotonic() + 10
        while dlg.worker and monotonic() < end:
            QTest.qWait(20)
        self.assertIsNone(dlg.worker)

    def test_operator_approval_to_dashboard_warning(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for day in range(8):
                frame = trace()
                frame["Time"] += pd.Timedelta(days=day)
                frame["ZONE1(MV)"] = 60 if day < 5 else 80
                frame.to_csv(root / f"run{day}.csv", index=False)
            dlg = HeaterLifeDialog(root, database=root / "diag.sqlite")
            dlg.show()
            self.wait_for_rows(dlg)
            self.assertEqual(dlg.locations[0].state, HOLD)
            dlg.open_location()
            dlg.runs.clearSelection()
            dlg.runs.setRangeSelected(QTableWidgetSelectionRange(0, 0, 4, dlg.runs.columnCount() - 1), True)
            with patch("heater_life_dialog.QInputDialog.getText", return_value=("승인", True)):
                dlg.register_selected()
            self.wait_for_rows(dlg)
            self.assertEqual(dlg.locations[0].state, CAUTION)
            self.assertIn("주의 1개", dlg.summary.text())
            dlg.open_location()
            self.assertEqual(dlg.selected.baseline["n"], 5)
            self.assertIn("3회 연속", dlg.evidence.text())
            self.assertIn("EWMA", [s.name() for s in dlg.trend.chart().series()])
            dlg.reject()
            dlg.deleteLater()

    def test_open_run_dashboard_charts_settings_and_warm_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "chosen.csv"
            trace().to_csv(path, index=False)
            parent = QWidget()
            parent.plot_panel = type("Panel", (), {"csv_path": path})()
            for warm in (False, True):
                with (
                    patch("heater_life.read_csv", side_effect=AssertionError("reread"))
                    if warm
                    else patch("heater_life.read_csv", wraps=__import__("heater_life").read_csv)
                ):
                    dlg = HeaterLifeDialog(root, parent, database=root / "diag.sqlite")
                    dlg.show()
                    self.wait_for_rows(dlg)
                    self.assertEqual(dlg.scope.currentIndex(), 1)
                    self.assertEqual(dlg.over.rowCount(), 1, dlg.status.text())
                    dlg.open_location()
                    self.assertEqual(dlg.selected.row.path, path.name)
                    self.assertTrue(dlg.trend.chart().series())
                dlg.graph_tabs.setCurrentIndex(1)
                names = [s.name() for s in dlg.raw.chart().series()]
                self.assertIn("구간 시작", names)
                self.assertIn("목표 도달", names)
                self.assertIn("MV", names)
                settings = SettingsDialog(dlg.cfg, "T1", "ZONE1", parent=dlg)
                settings.accept()
                self.assertEqual(settings.result_cfg, dlg.cfg)
                dlg.reject()
                dlg.deleteLater()
            parent.deleteLater()


if __name__ == "__main__":
    unittest.main()
