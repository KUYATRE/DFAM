import json
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from qfluentwidgets import TableWidget

from heater_baseline import (
    SUSPECT,
    add_replacement,
    assess,
    connect,
    register,
    replay_at,
    restore,
    save_change,
)
from heater_life import Settings
from heater_reference_dialog import ReferenceDialog
from heater_selection import AUTO, LEGACY, MANUAL, pools, propose
from heater_spike import Response


def runs(rates):
    result = []
    for i, rate in enumerate(rates):
        start = datetime(2025, 1, 1) + timedelta(days=i)
        result.append(
            Response(
                f"file-{100 - i}.csv",
                "TUBE01",
                "ZONE1",
                str(start),
                str(start + timedelta(minutes=1)),
                "R",
                "mode",
                str(i),
                "tags",
                level=80,
                mv_low=79,
                mv_high=81,
                tc_low=700,
                tc_high=710,
                recipe_group="R",
                rate=rate,
            )
        )
    return result


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.db = connect(self.root / "data.sqlite")
        self.addCleanup(self.db.close)
        self.cfg = Settings()

    def score(self, rows, **kwargs):
        return assess(rows, self.db, self.root, self.cfg, **kwargs)

    def test_earlier_fast_stable_wins_long_late_plateau_and_freezes(self):
        data = runs([18] * 5 + [17, 15, 13, 11] + [10] * 21)
        result = self.score(data[::-1])
        ref = result[-1].reference
        self.assertEqual(ref["origin"], AUTO)
        self.assertEqual(ref["starts"], {r.start for r in data[:5]})
        self.assertTrue(all(a.baseline is None for a in result[:5]))
        self.assertEqual(result[-1].state, SUSPECT)
        updated = data + runs([30] * 40)[len(data) :]
        self.assertEqual(self.score(updated)[-1].reference["id"], ref["id"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM spike_baselines").fetchone()[0], 1)

    def test_weights_tie_decline_outlier_and_shortage(self):
        data = runs([10] * 5 + [30] * 5)
        pool = next(iter(pools(data, {}).values()))
        early, a = propose(pool, replace(self.cfg, age_weight=1, speed_weight=0))
        fast, _ = propose(pool, replace(self.cfg, age_weight=0, speed_weight=1))
        self.assertEqual(early, data[:5])
        self.assertEqual(fast, data[-5:])
        self.assertTrue(all(0 <= c[k] <= 100 for c in a["candidates"] for k in ("age", "speed", "score")))
        tied = runs([10] * 9)
        self.assertEqual(
            propose(next(iter(pools(tied, {}).values())), replace(self.cfg, age_weight=0))[0], tied[:5]
        )
        for rates, reason in [
            ([10, 10, 36, 10, 10], "단발"),
            ([12, 11.9, 11.8, 11.7, 11.6], "하락"),
            ([10, 11, 10], "3개 / 최소 5개"),
        ]:
            results = self.score(runs(rates))
            self.assertIsNone(results[-1].reference)
            self.assertIn(reason, results[-1].evidence)
        unstable = runs([30, 5, 40, 6, 22] + [12] * 5)
        self.assertEqual(self.score(unstable)[-1].reference["starts"], {r.start for r in unstable[-5:]})

    def test_abort_quality_breaks_candidates_and_retry(self):
        data = runs([15] * 10)
        data[2] = replace(data[2], aborted=True)
        data[4] = replace(data[4], exclusions=[[1, 80, "Spike TC 결측"]])
        self.assertIsNone(self.score(data[:7])[-1].reference)
        ref = self.score(data)[-1].reference
        self.assertEqual(ref["starts"], {r.start for r in data[5:]})
        self.assertEqual({x[-1] for x in ref["audit"]["excluded"]}, {"Spike TC 결측", "Abort Run"})

    def test_replacement_and_confirmed_post_service_priority(self):
        data = runs([18] * 10 + [10] * 5 + [9])
        registered = register(self.db, self.root, data[:5], self.cfg, "v3.21")
        add_replacement(self.db, self.root, "TUBE01", "ZONE1", data[5].start, "교체")
        self.assertIsNone(self.score(data[:8])[-1].reference)
        with self.db:
            self.db.execute(
                "INSERT INTO heater_baselines(root,tube,zone,sources) VALUES(?,?,?,?)",
                (str(self.root), "TUBE01", "ZONE1", json.dumps([vars(r) for r in data[10:15]])),
            )
        result = self.score(data)
        self.assertEqual(result[3].reference["id"], registered)
        self.assertEqual(result[3].reference["origin"], LEGACY)
        self.assertEqual(result[-1].reference["starts"], {r.start for r in data[10:15]})

    def test_manual_restore_recalculation_and_history(self):
        data = runs([18] * 5 + [10] * 6)
        original = self.score(data)[-1].reference
        audit = original["audit"]
        edit = save_change(self.db, self.root, data[5:10], self.cfg, MANUAL, audit, original["id"])
        with self.assertRaises(ValueError):
            save_change(self.db, self.root, data[:5], self.cfg, AUTO, audit, original["id"])
        db2 = connect(self.root / "data.sqlite")
        try:
            current = assess(data, db2, self.root, self.cfg)[-1]
            self.assertEqual((current.baseline["id"], current.baseline["stats"]["rate"]["center"]), (edit, 10))
        finally:
            db2.close()
        with self.assertRaises(ValueError):
            save_change(self.db, self.root, data[:3], self.cfg, MANUAL, audit, edit)
        self.assertEqual(self.score(data)[-1].reference["id"], edit)
        prev = restore(self.db, self.root, data[0].group(), 0, original["id"], edit)
        self.assertEqual(self.score(data)[-1].baseline["stats"]["rate"]["center"], 18)
        chosen, new_audit = propose(next(iter(pools(data, {}).values())), self.cfg)
        new_audit["epoch"] = 0
        new = save_change(self.db, self.root, chosen, self.cfg, AUTO, new_audit, prev)
        self.assertEqual(self.score(data)[-1].baseline["id"], new)
        self.assertEqual(
            {
                r[0]
                for r in self.db.execute(
                    "SELECT DISTINCT baseline FROM spike_history WHERE start=? AND baseline IS NOT NULL",
                    (data[-1].start,),
                )
            },
            {original["id"], edit, prev, new},
        )

    def test_as_of_replays_only_information_available_then(self):
        data = runs([10] * 6 + [30] * 6)
        self.cfg = replace(self.cfg, age_weight=0)
        later = self.score(data)[-1].reference
        self.assertEqual(later["stats"]["rate"]["center"], 30)
        history = replay_at(data, self.db, self.root, self.cfg, data[5].end)
        self.assertEqual(len(history), 6)
        self.assertEqual(history[-1].baseline["stats"]["rate"]["center"], 10)
        self.assertTrue(all(s["end"] < history[-1].row.start for s in history[-1].baseline["sources"]))
        self.assertEqual(history[-1].baseline["audit"]["through"], data[5].end)
        self.assertFalse(any(a.baseline for a in replay_at(data, self.db, self.root, self.cfg, data[3].end)))
        self.assertEqual(self.db.execute("SELECT count(*) FROM spike_baselines").fetchone()[0], 1)

    def test_preview_does_not_replace_on_failure_and_raw_jump(self):
        app = QApplication.instance() or QApplication([])
        data = runs([20] * 5 + [10] * 3)
        result = self.score(data)
        d = ReferenceDialog(self.db, self.root, data, result[-1], self.cfg, 0)
        self.assertIsInstance(d.candidates, TableWidget)
        self.assertEqual(d.sources.rowCount(), 5)
        self.assertIn("자동 생성", d.header.text())
        d.open_source(1)
        self.assertEqual(d.raw_source, (data[1].start, data[1].path, data[1].stamp))
        d = ReferenceDialog(self.db, self.root, data, result[-1], self.cfg, 1)
        d.edit.item(0, 0).setCheckState(Qt.Unchecked)
        self.assertFalse(d.apply.isEnabled())
        d.edit.item(5, 0).setCheckState(Qt.Checked)
        self.assertTrue(d.apply.isEnabled())
        d.commit()
        after = self.score(data)[-1]
        self.assertEqual(after.reference["origin"], MANUAL)
        d = ReferenceDialog(self.db, self.root, data, after, replace(self.cfg, min_samples=10), 0)
        d.preview_auto()
        self.assertFalse(d.apply.isEnabled())
        self.assertIn("최소 10개", d.preview.text())
        d.reject()
        self.assertEqual(self.score(data)[-1].reference["id"], after.reference["id"])
        app.processEvents()
