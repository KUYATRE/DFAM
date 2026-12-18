"""Reference policy examples, independent of GUI, CSV ordering and file clocks."""

import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd

from heater_forecast import compare, health, hpi, performance_delta, remaining, observed_usage, status, Trend
from heater_baseline import connect, add_replacement
from heater_matrix import modify
from heater_performance import analyze, prepare, publish, load_table
from heater_measurements import Measurements
from heater_life import scan

from heater_matrix import build_table, key_for
from heater_measurements import Policy, Run
from heater_life import Settings


def run(
    day,
    grid,
    *,
    tube=1,
    equipment="A",
    recipe="Recipe A",
    revision="1",
    boat=True,
    issue="",
    zone="ZONE1",
    stamp="s",
):
    wins = [
        dict(
            tc=400 + 10 * i,
            level=80 + 10 * j,
            rate=v,
            count=31,
            mv=80 + 10 * j,
            step="Ramp",
            begin=10,
            end=40,
            mv_min=80 + 10 * j,
            mv_max=80 + 10 * j,
            fit=1,
            k=v / (80 + 10 * j),
        )
        for i, row in enumerate(grid)
        for j, v in enumerate(row)
        if v is not None
    ]
    date = f"2026-01-{day:02d}"
    return Run(
        f"run{day}",
        stamp,
        equipment,
        tube,
        f"TUBE{tube}",
        recipe,
        "",
        revision,
        date + " 00:00:00",
        date + " 01:00:00",
        "Boat In" if boat else "",
        issue,
        {zone: dict(windows=wins, active=[[0, 3600]], coverage=[[0, 3600]], excluded={})},
    )


class MatrixExample(unittest.TestCase):
    def setUp(self):
        self.cfg = Settings()
        self.policy = Policy(low=400, high=430)
        self.runs = [
            run(1, [[None, None, 25.0], [None, 21.8, 24.8], [None, None, 24.6]]),
            run(2, [[None, 22.0, 25.2], [None, 22.1, 25.0], [18.6, None, 24.8]]),
            run(3, [[19.0, 22.5, 25.5], [18.8, 22.0, 25.1], [None, 21.6, 24.9]]),
        ]

    def test_section_3_5_rates_and_source_runs(self):
        table = build_table(self.runs[::-1], self.cfg, self.policy)
        cells = [[table["cells"][key_for("ZONE1", mv, tc)] for mv in (80, 90, 100)] for tc in (400, 410, 420)]
        self.assertEqual(
            [[c["rate"] for c in row] for row in cells], [[19, 22, 25], [18.8, 21.8, 24.8], [18.6, 21.6, 24.6]]
        )
        self.assertEqual(
            [[c["path"] for c in row] for row in cells],
            [["run3", "run2", "run1"], ["run3", "run1", "run1"], ["run2", "run3", "run1"]],
        )
        self.assertEqual(len(table["cells"]), 9)

    def test_first_actual_boat_even_if_incomplete_and_wrong_revision(self):
        for problem in ("Abort", "미완료", "timestamp damage"):
            runs = [
                run(1, [[9]], boat=False),
                run(2, [[8]], tube=2),
                run(3, [[7]], issue=problem),
                run(4, [[6]], recipe="Recipe AA"),
                run(5, [[5]], revision="2"),
                run(6, [[4]], equipment="B"),
                run(7, [[0]]),
                run(8, [[3]], recipe=" recipe a.RCP ", boat=False),
            ]
            table = build_table(runs[::-1], self.cfg, self.policy)
            self.assertEqual(table["anchor"]["path"], "run3")
            self.assertEqual(table["cells"]["ZONE1|80|400"]["rate"], 3)
            self.assertIn("run5", table["skipped"][1])

    def test_same_run_median_and_no_cross_zone_pooling(self):
        first = run(1, [[3]])
        wins = first.zones["ZONE1"]["windows"]
        wins.extend([dict(wins[0], rate=n) for n in (5, 100, -1)])
        table = build_table([first, run(2, [[0.1]]), run(3, [[8]], zone="FN")], self.cfg, self.policy)
        self.assertEqual(table["cells"]["ZONE1|80|400"]["rate"], 5)
        self.assertEqual(table["cells"]["FN|80|400"]["rate"], 8)
        self.assertNotIn("ZONE1|90|400", table["cells"])

    def test_no_fabricated_anchor(self):
        for r in (run(1, [[1]], tube=2), run(1, [[1]], boat=False), run(1, [[1]], recipe="")):
            self.assertFalse(build_table([r], self.cfg, self.policy)["cells"])


class FormulaTests(unittest.TestCase):
    def test_examples_and_thresholds(self):
        self.assertEqual(hpi(16, 20), 80)
        self.assertAlmostEqual(hpi(17.3, 21.6), 80.09, places=2)
        self.assertAlmostEqual(health(80, 70)[1], 100 / 3)
        self.assertEqual(hpi(21, 20), 105)
        self.assertEqual(health(105, 70)[1], 100)
        self.assertEqual(health(65, 70)[1], 0)
        self.assertEqual(remaining(88, -2, 70), 9000)
        self.assertEqual(remaining(65, 0, 70), 0)
        for dr in (0, 1):
            self.assertIsNone(remaining(88, dr, 70))
        for bad in (-1, 0, float("nan"), 1e-10):
            self.assertIsNone(hpi(16, bad))
            self.assertIsNone(hpi(bad, 16))
        for v in (-1, 100, 101, float("nan")):
            with self.assertRaises(ValueError):
                Policy(eol=v)
        self.assertEqual(
            [status(v, Policy()) for v in (80, 60, 30, 1, 0, None)],
            ["Normal", "Attention", "Warning", "Critical", "EOL Reached", "Insufficient Data"],
        )

    def test_balanced_hpi_and_self_reference(self):
        r = run(1, [[16, 21]])
        wins = r.zones["ZONE1"]["windows"]
        groups = {"a": [wins[0]] * 10, "b": [wins[1]], "c": [wins[0]]}
        cells = {k: dict(rate=20, version=3, uid=u) for k, u in (("a", r.uid), ("b", "other"))}
        score = compare(r, "ZONE1", groups, cells)
        self.assertEqual(score["hpi"], 92.5)
        self.assertEqual(score["independent"], {"b": 105})
        self.assertEqual(score["missing"], 1)
        self.assertEqual(score["count"], 12)
        self.assertTrue(score["reference"])

    def trend(self, values, **options):
        settings = Policy(min_runs=5, **options)
        trend = Trend(settings)
        for i, y in enumerate(values):
            point = dict(
                hpi=y,
                hours=1000 * i,
                independent={"a": y},
                reference=False,
                abnormal=False,
                match=100,
                coverage=100,
                daily=10,
                end="2026-01-01",
                mad=0,
            )
            trend.update(point, dict(a=dict(epoch="", late=False, manual=False, ordinal=1)), 9, [])
        return point

    def test_regress_raw_not_ewma(self):
        p = self.trend([100, 98, 96, 94, 92, 90, 88])
        self.assertAlmostEqual(p["dr"], -2)
        self.assertAlmostEqual(p["fitted"], 88)
        self.assertAlmostEqual(p["rul"], 9000)
        self.assertAlmostEqual(p["days"], 900)
        self.assertGreater(p["ewma"], 88)
        self.assertAlmostEqual(p["hhi"], health(p["ewma"], 70)[1])
        self.assertEqual(self.trend([90, 85, 80, 75, 70])["rul"], 0)

    def test_pending_flat_improvement_noisy_and_sudden_drop(self):
        for data in ([90] * 10, range(90, 100), [100, 60, 100, 60, 99], [100, 95]):
            self.assertIsNone(self.trend(data)["rul"])
        p = self.trend([100] * 6 + [75, 73])
        self.assertEqual(p["outliers"], 2)
        self.assertIn("연속 하락", str(p["warnings"]))
        self.assertEqual(p["n"], 8)

    def test_condition_drift_blocks_extrapolation_even_for_a_perfect_overall_fit(self):
        trend = Trend(Policy(min_runs=3))
        cells = {k: dict(epoch=k, late=True, manual=False, ordinal=2) for k in ("a", "b")}
        for i, key in enumerate(("a", "a", "b", "b")):
            point = dict(
                hpi=100 - i,
                hours=100 * i,
                independent={key: 100 - i},
                reference=False,
                abnormal=False,
                match=100,
                coverage=100,
                daily=10,
                end="2026-01-01",
                mad=0,
            )
            trend.update(point, cells, 2, [])
        self.assertAlmostEqual(point["dr"], -10)
        self.assertAlmostEqual(point["r2"], 1)
        self.assertIsNone(point["rul"])
        self.assertEqual(point["confidence"], "Low")
        self.assertIn("공통 조건", str(point["warnings"]))
        self.assertIn("교체 주기 혼합", str(point["warnings"]))
        self.assertIn("장기 외삽", self.trend([100, 99, 98, 97, 96])["warnings"])

    def test_observed_time_overlaps_boundaries_replacement_and_date_coverage(self):
        rows = [run(1, [[10]]), run(1, [[10]]), run(2, [[10]])]
        rows[1].start = "2026-01-01 00:30:00"
        rows[1].end = "2026-01-01 01:30:00"
        observed = list(observed_usage(rows, "ZONE1", {}, Policy()))
        self.assertEqual([u["hours"] for _, u in observed], [1, 1.5, 2.5])
        self.assertIsNone(observed[-1][1]["daily"])
        changes = {("TUBE1", "ZONE1"): [dict(at="2026-01-02 00:30:00")]}
        p = list(observed_usage(rows, "ZONE1", changes, Policy()))[-1][1]
        self.assertTrue(p["crossing"])
        self.assertEqual(p["hours"], 0.5)
        long = run(1, [[10]])
        long.end = "2026-01-11 00:00:00"
        long.zones["ZONE1"].update(active=[[0, 432000]], coverage=[[0, 864000]])
        self.assertEqual(list(observed_usage([long], "ZONE1", {}, Policy()))[0][1]["daily"], 12)


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "test.sqlite"
        self.cfg = Settings(performance=dict(low=400, high=430))

    def csv(
        self,
        day,
        *,
        name=None,
        tube=1,
        mv=80,
        recipe="A",
        revision="1",
        rate=20,
        boat="Boat In",
        equipment="A",
        end="Completed",
        duration=40,
        edit=None,
        temp=401,
    ):
        t = np.arange(duration + 1)
        frame = pd.DataFrame(
            {
                "Time": pd.Timestamp(f"2026-01-{day:02d}") + pd.to_timedelta(t, unit="s"),
                "Step Name": np.where(t < 2, boat, "Heat"),
                "Step No": np.where(t < 2, 2, 3),
                "Tube ID": f"T{tube}",
                "Equipment ID": equipment,
                "Recipe Name": recipe,
                "Recipe Revision": revision,
                "ZONE1(MV)": mv,
                "ZONE1(Spike)": temp + (t - 10) * rate / 60,
                "Status": np.where(t == duration, end, "Running"),
            }
        )
        if edit:
            edit(frame)
        path = self.root / (name or f"{equipment}{day}-{tube}.csv")
        frame.to_csv(path, index=False)
        return path

    def analyze(self):
        with closing(connect(self.path)) as db:
            prepare(db)
            data = Measurements(db, self.root, self.cfg)
            _, errors = scan(self.root, self.cfg, db, measurements=data)
            self.assertFalse(errors)
            db.commit()
            self.report = analyze(data)
        self.table = self.report.tables["A"]
        self.cells = self.table["cells"]
        return self.report.positions

    def change(self, action, **options):
        proposal = modify(
            self.table,
            action,
            list(self.report.runs.values()),
            self.cfg,
            Policy(**self.cfg.performance),
            self.report.usage,
            **options,
        )
        key = str(self.root), self.report.scope, "A"
        with closing(connect(self.path)) as db, db:
            return publish(db, key, proposal, action, self.table["version"], operator=True)

    def test_actual_times_machine_revision_whole_run_and_late_fill(self):
        self.csv(1, boat="Pre Boat In")
        self.csv(2, tube=2)
        self.csv(5, name="a.csv", revision="2")
        self.csv(3, name="z.csv", end="Abort")
        self.csv(4, recipe="B")
        self.csv(6, boat="Heat", duration=100)
        self.csv(1, equipment="B", rate=15)
        self.cfg.performance["late_days"] = 2
        self.analyze()
        self.assertEqual(self.table["anchor"]["path"], "z.csv")
        self.assertEqual(len(self.cells), 3)
        c = self.cells["ZONE1|80|420"]
        self.assertEqual(c["path"], "A6-1.csv")
        self.assertTrue(c["late"])
        self.assertIn("Heat", c["windows"][0]["step"])
        self.assertAlmostEqual(c["rate"], 20)
        self.assertAlmostEqual(c["windows"][0]["k"], 0.25)
        self.assertAlmostEqual(self.report.tables["B"]["cells"]["ZONE1|80|400"]["rate"], 15)

    def test_boat_names_and_no_false_positive(self):
        for label in (
            "Boat In",
            "Boat in",
            "BOAT IN",
            "Boat_In",
            "Boat-In",
            "BoatIn",
            "Boat Inside",
            "Load Boat In",
        ):
            self.csv(1, boat=label)
            with closing(connect(self.path)) as db:
                data = Measurements(db, self.root, self.cfg)
                scan(self.root, self.cfg, db, measurements=data)
                self.assertEqual(bool(data.runs[0].boat), label not in ("Boat Inside", "Load Boat In"))

    def test_timestamp_sensor_command_fit_and_sample_rejections(self):
        for col, index, value in [
            ("Time", 10, "2026-01-01 00:00:09"),
            ("Time", 20, "2026-01-01 00:00:01"),
            ("Time", 13, None),
            ("ZONE1(Spike)", 20, 9000),
            ("ZONE1(Spike)", 15, None),
            ("ZONE1(MV)", 14, 0),
            ("ZONE1(MV)", 21, 105),
            ("ZONE1(MV)", 30, None),
        ]:

            def corrupt(f):
                f.loc[index, col] = value

            self.csv(1, edit=corrupt)
            self.analyze()
            self.assertFalse(self.cells, col)
        self.csv(1, edit=lambda f: f.drop(index=range(11, 20), inplace=True))
        self.analyze()
        self.assertFalse(self.cells)
        self.csv(1)
        self.cfg.min_points = 35
        self.analyze()
        self.assertFalse(self.cells)

    def test_unchanged_eol_ewma_edit_no_reads_and_frozen_history(self):
        self.csv(1)
        self.csv(2, tube=2, recipe="Other", rate=16)
        loc = ("A", 2, "ZONE1")
        p = self.analyze()[loc][-1]
        self.assertAlmostEqual(p["hpi"], 80)
        self.assertAlmostEqual(p["hhi"], 100 / 3)
        self.assertFalse(p["same"])
        self.assertTrue(self.report.positions["A", 1, "ZONE1"][0]["reference"])
        self.assertEqual(self.report.positions["A", 1, "ZONE1"][0]["n"], 0)
        old = self.table
        with patch("heater_life.read_csv", side_effect=AssertionError("reread")):
            self.cfg.performance.update(eol=60, alpha=0.7)
            with patch("heater_performance.compare", side_effect=AssertionError("recalculated HPI")):
                self.assertAlmostEqual(self.analyze()[loc][0]["hhi"], 50)
            self.change("수동 수정", key="ZONE1|80|400", value=10)
            self.assertAlmostEqual(self.analyze()[loc][0]["hpi"], 160)
            self.assertAlmostEqual(self.report.historical[loc][0]["hpi"], 80)
            self.change("복원", restore=old)
            self.assertAlmostEqual(self.analyze()[loc][0]["hpi"], 80)
            self.change("초기화")
            self.assertIsNone(self.analyze()[loc][0]["hpi"])
            self.change("재생성")
            self.assertAlmostEqual(self.analyze()[loc][0]["hpi"], 80)
            self.change("Cell 재탐색", key="ZONE1|80|400")
            self.assertAlmostEqual(self.analyze()[loc][0]["hpi"], 80)
        with closing(connect(self.path)) as db:
            saved = load_table(db, (str(self.root), self.report.scope, "A"), old["version"])
            self.assertEqual(saved, old)

    def test_future_reference_and_backfill_review(self):
        self.csv(2)
        self.csv(3, tube=2, mv=90)
        self.csv(5, mv=90)
        loc = ("A", 2, "ZONE1")
        self.assertAlmostEqual(self.analyze()[loc][0]["hpi"], 100)
        self.assertIsNone(self.report.historical[loc][0]["hpi"])
        self.csv(4, mv=90, rate=15)
        self.csv(1, recipe="Earlier")
        self.analyze()
        self.assertIn("Anchor", str(self.table["review"]))
        self.assertIn("이전 유효값", str(self.table["review"]))
        self.assertEqual(self.cells["ZONE1|90|400"]["path"], "A5-1.csv")
        self.change(
            "기준 Run 선택", selected=next(r for r in self.report.runs.values() if r.recipe == "Earlier")
        )
        self.analyze()
        self.assertEqual(self.table["anchor"]["recipe"], "Earlier")
        self.assertNotIn("ZONE1|90|400", self.cells)

    def test_incremental_manual_immutable_and_deleted_source(self):
        path = self.csv(1)
        self.analyze()
        self.change("수동 수정", key="ZONE1|80|400", value=13)
        self.csv(2, mv=90)
        self.csv(3, mv=100, recipe="B")
        self.csv(4, mv=80, rate=27)
        self.analyze()
        self.assertEqual(self.cells["ZONE1|80|400"]["rate"], 13)
        self.assertNotIn("ZONE1|100|400", self.cells)
        self.assertEqual(self.cells["ZONE1|90|400"]["path"], "A2-1.csv")
        path.unlink()
        self.csv(2, mv=90, rate=10)
        self.analyze()
        self.assertAlmostEqual(self.cells["ZONE1|90|400"]["rate"], 20)
        self.assertIn("변경·삭제", str(self.table["review"]))
        self.assertEqual(len(self.report.runs), 3)

    def test_replacement_epochs_and_negative_response(self):
        for day in range(1, 5):
            self.csv(day, tube=1, mv=80 if day < 3 else 90)
            self.csv(day, tube=2, rate=20 - day)
        self.csv(5, tube=2, rate=-1)
        self.cfg.performance.update(min_runs=3, min_hours=0)
        p = self.analyze()["A", 2, "ZONE1"]
        self.assertIsNotNone(p[3]["dr"])
        self.assertTrue(p[4]["abnormal"])
        with closing(connect(self.path)) as db:
            for tube in ("T1", "T2"):
                add_replacement(db, self.root, tube, "ZONE1", "2026-01-02 12:00:00", "service")
        self.csv(6, mv=100)
        p = self.analyze()["A", 2, "ZONE1"]
        self.assertAlmostEqual(p[2]["hours"], 40 / 3600)
        self.assertAlmostEqual(p[2]["hpi"], p[2]["ewma"])
        self.assertIsNone(p[3]["dr"])
        self.assertTrue(self.cells["ZONE1|100|400"]["epoch"])
        self.assertEqual(self.cells["ZONE1|80|400"]["path"], "A1-1.csv")

    def test_damaged_anchor_can_still_supply_recipe_identity(self):
        self.csv(1, edit=lambda f: f.drop(columns=["ZONE1(MV)", "ZONE1(Spike)"], inplace=True))
        self.csv(2, boat="Ramp")
        with closing(connect(self.path)) as db:
            prepare(db)
            data = Measurements(db, self.root, self.cfg)
            _, errors = scan(self.root, self.cfg, db, measurements=data)
            self.assertTrue(errors)
            t = analyze(data).tables["A"]
            self.assertEqual(t["anchor"]["path"], "A1-1.csv")
            self.assertEqual(t["cells"]["ZONE1|80|400"]["path"], "A2-1.csv")

    def test_late_first_anchor_unlocks_cached_successor_without_boat(self):
        self.csv(2, boat="Ramp", mv=90)
        self.analyze()
        self.assertIsNone(self.table["anchor"])
        self.csv(1)
        self.analyze()
        self.assertEqual(self.cells["ZONE1|90|400"]["path"], "A2-1.csv")
        self.assertFalse(self.table["review"])

    def test_cancel_does_not_publish_partial_reference_and_stale_preview_is_rejected(self):
        self.csv(1)
        with closing(connect(self.path)) as db:
            prepare(db)
            data = Measurements(db, self.root, self.cfg)
            scan(self.root, self.cfg, db, measurements=data)
            db.commit()
            key = str(self.root), data.scope, "A"
            self.assertFalse(analyze(data, cancelled=lambda: True).positions)
            self.assertIsNone(load_table(db, key))
            table = analyze(data).tables["A"]
            with self.assertRaises(ValueError), db:
                publish(db, key, table, "stale preview", 0, operator=True)
            self.assertEqual(load_table(db, key), table)

    def test_equipment_specific_replacement_and_no_new_run(self):
        for machine in ("A", "B"):
            self.csv(1, equipment=machine)
            self.csv(2, equipment=machine)
        self.analyze()
        with closing(connect(self.path)) as db:
            add_replacement(db, self.root, "T1", "ZONE1", "2026-01-01 10:00:00", "service", position=("A", 1))
        points = self.analyze()
        self.assertAlmostEqual(points["A", 1, "ZONE1"][-1]["hours"], 40 / 3600)
        self.assertAlmostEqual(points["B", 1, "ZONE1"][-1]["hours"], 80 / 3600)
        with closing(connect(self.path)) as db:
            add_replacement(db, self.root, "T1", "ZONE1", "2026-01-05 10:00:00", "service", position=("A", 1))
        self.analyze()
        self.assertEqual(list(self.report.waiting), [("A", 1, "ZONE1")])

    def test_full_and_incremental_equivalent_and_selective_invalidation(self):
        self.csv(1)
        self.analyze()
        v = self.table["version"]
        self.csv(2, rate=25)
        self.analyze()
        self.assertEqual(self.table["version"], v)
        self.csv(3, mv=90)
        self.csv(4, mv=90, tube=2, rate=16)
        loc = ("A", 2, "ZONE1")
        incremental = self.analyze()[loc][0]
        self.path = self.root / "new.sqlite"
        full = self.analyze()[loc][0]
        self.assertEqual(full["hpi"], incremental["hpi"])
        self.assertEqual(full["hours"], incremental["hours"])
        self.change("수동 수정", key="ZONE1|90|400", value=16)
        with patch("heater_performance.compare", wraps=compare) as recalc:
            self.assertAlmostEqual(self.analyze()[loc][0]["hpi"], 100)
            self.assertEqual(recalc.call_count, 2)
        self.change("미확보 탐색")
        self.analyze()
        self.assertEqual(self.cells["ZONE1|90|400"]["rate"], 16)
        self.cfg.tc_width = 5
        self.analyze()
        self.assertAlmostEqual(self.cells["ZONE1|90|400"]["rate"], 20)


class DashboardTests(unittest.TestCase):
    def test_signed_change_before_smoothing(self):
        from heater_health_map import delta_text

        for rate, expected in [(16, "-20.00%"), (20, "0.00%"), (21, "+5.00%"), (30, "+50.00%")]:
            self.assertEqual(delta_text(hpi(rate, 20)), expected)
        self.assertAlmostEqual(performance_delta(hpi(17.3, 21.6)), -19.9074074074)
        self.assertEqual(delta_text(99.99999), "0.00%")
        for value in [None, float("nan"), hpi(10, 0), hpi(-1, 20)]:
            self.assertEqual(delta_text(value), "N/A")

    def test_map_selection_filter_missing_zone_and_replacement(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from heater_life_dialog import HeaterLifeDialog

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Settings(performance=dict(low=400, high=430))
            with closing(connect(root / "test.sqlite")) as db:
                prepare(db)
                data = Measurements(db, root, cfg)
                first = run(1, [[20]], zone="ZONE2")
                first.zones.update(run(1, [[10]], zone="ZONE10").zones)
                data.runs = [
                    first,
                    run(2, [[21]], zone="ZONE2", tube=2, recipe="Other"),
                    run(3, [[16]], zone="ZONE2", tube=2),
                    run(4, [[16]], zone="ZONE2", tube=2, equipment="B"),
                ]
                data.paths = {r.path for r in data.runs}
                report = analyze(data)
            with patch.object(HeaterLifeDialog, "load", lambda self: None):
                host = HeaterLifeDialog(root, database=root / "test.sqlite")
            host.cfg = cfg
            page = host.performance
            page.display(report)
            grid = page.health_map.grid
            self.assertEqual((grid.rowCount(), grid.columnCount()), (3, 2))
            self.assertEqual(grid.horizontalHeaderItem(0).text(), "ZONE2")
            self.assertEqual(grid.item(0, 0).text(), "0.00%")
            self.assertEqual(grid.item(1, 0).text(), "-20.00%")
            self.assertFalse(grid.item(1, 1).flags() & Qt.ItemIsEnabled)
            self.assertEqual(grid.item(2, 0).text(), "N/A")
            grid.setCurrentCell(1, 0)
            self.assertEqual(page.location, ("A", 2, "ZONE2"))
            self.assertIn("-20.00%", page.kpi.text())
            self.assertEqual(page.over.item(page.over.currentRow(), 3).text(), "-20.00%")
            page.run.setCurrentIndex(0)
            self.assertIn("+5.00%", page.kpi.text())
            grid.cellClicked.emit(1, 0)
            self.assertIn("-20.00%", page.kpi.text())
            page.over.setCurrentCell(0, 0)
            self.assertEqual(grid.currentColumn(), 1)
            page.recipe.setCurrentIndex(page.recipe.findText("Other"))
            self.assertEqual(grid.rowCount(), 1)
            self.assertEqual(grid.item(0, 0).text(), "+5.00%")
            page.recipe.setCurrentIndex(0)
            report.waiting["A", 2, "ZONE2"] = "2026-01-15"
            page.refresh()
            self.assertEqual(grid.item(1, 0).text(), "N/A")
            grid.setCurrentCell(1, 0)
            self.assertIn("교체 전 기록", page.kpi.text())
            page.display(None)
            self.assertEqual(grid.rowCount(), 0)
            host.reject()
            host.deleteLater()
            app.processEvents()

    def test_integrated_matrix_and_forecast(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialog
        from heater_life_dialog import HeaterLifeDialog
        from heater_settings import SettingsDialog

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Settings(performance=dict(low=400, high=430, min_runs=3, min_hours=0))
            with closing(connect(root / "test.sqlite")) as db:
                prepare(db)
                data = Measurements(db, root, cfg)
                data.runs = [run(i, [[21 - i]]) for i in range(1, 6)]
                data.paths = {r.path for r in data.runs}
                report = analyze(data)
            with patch.object(HeaterLifeDialog, "load", lambda self: None):
                host = HeaterLifeDialog(root, database=root / "test.sqlite")
            host.cfg = cfg
            page = host.performance
            page.display(report)
            host.show()
            app.processEvents()
            self.assertEqual(page.over.rowCount(), 1)
            self.assertEqual(page.point["state"], "Attention")
            self.assertEqual(page.health_map.grid.item(0, 0).text(), "-20.00%")
            self.assertAlmostEqual(page.point["rul"], 2)
            changed = report.resmooth(Policy(alpha=1))
            self.assertEqual(changed.positions["A", 1, "ZONE1"][-1]["ewma"], 80)
            self.assertNotEqual(page.point["ewma"], 80)
            self.assertEqual(changed.positions["A", 1, "ZONE1"][-1]["dr"], page.point["dr"])
            self.assertIn("예측", [s.name() for s in page.chart.chart().series()])
            page.axis.setCurrentIndex(1)
            self.assertNotIn("예측", [s.name() for s in page.chart.chart().series()])
            self.assertEqual(page.matrix.grid.rowCount(), 3)
            page.matrix.mode.setCurrentIndex(5)
            self.assertIn("run1", page.matrix.grid.item(0, 0).text())
            page.mode.setCurrentIndex(1)
            self.assertFalse(page.matrix.apply.isEnabled())
            self.assertEqual(page.health_map.grid.item(0, 0).text(), "-20.00%")
            page.run.setCurrentIndex(0)
            self.assertIsNone(page.point["rul"])
            settings = SettingsDialog(cfg, parent=host)
            settings.performance["eol"].setValue(72)
            settings.accept()
            self.assertEqual(settings.result(), QDialog.Accepted)
            self.assertEqual(settings.result_cfg.performance["eol"], 72)
            host.reject()
            host.deleteLater()
            app.processEvents()
