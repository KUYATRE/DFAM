"""Observable contracts at the Gas Usage calculation and cache boundaries."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from gas_usage import CalculationCancelled, GasUsageConfig, SourceChanged, calculate_monthly_usage
from gas_usage_cache import source_stamp
from gas_usage_report import inventory_settings
from gas_usage_sources import LogSelection, overlap_components


class SelectionTests(unittest.TestCase):
    def test_legacy_selection_preserves_unknown_period_for_diagnostics_without_io(self):
        config = GasUsageConfig("2026-01", "2026-01", filename_period=False)
        paths = [Path(name) for name in ("TUBE02_late.csv", "TUBE01_unknown.csv", "TUBE01_a.csv")]
        start, stop = (stamp.value for stamp in config.date_bounds)

        def read_bounds(path):
            if path == paths[1]:
                raise OSError("synthetic probe failure")
            return (stop, stop + 1) if path == paths[0] else (start - 1, start)

        selection = LogSelection(config, paths)
        selection.select_legacy(read_bounds, lambda *_: None, lambda: False)
        self.assertEqual(selection.candidates, paths[1:])
        self.assertEqual(selection.identities, {"TUBE02"})
        self.assertEqual(selection.bounds, [None, (start - 1, start)])
        self.assertEqual(overlap_components(selection.candidates, selection.bounds), [[0, 1]])
        self.assertEqual(inventory_settings(selection)["Skipped outside period"], 1)


class AnalysisContracts(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / "usage.db"
        self.config = GasUsageConfig("2026-01-01", "2026-01-01", ("N",), ("O",))
        self.path = self.root / "TUBE01_260101_0.csv"
        self.path.write_text(
            "Time,N,O\n2026-01-01 00:00:00,28316.846592,0\n2026-01-01 00:01:00,28316.846592,0\n",
            encoding="utf-8",
        )

    def test_persisted_schema_and_metadata_match_the_released_cache(self):
        stat = self.path.stat()
        self.assertEqual(source_stamp(self.path), (
            str(self.path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
        ))
        self.assertIsNone(source_stamp(self.root / "missing.csv"))
        calculate_monthly_usage(self.root, self.config, period_cache=self.cache)
        query = ["v3.12-1", str(self.root.resolve()), {
            "start_month": "2026-01-01", "end_month": "2026-01-01", "n2_columns": ["N"],
            "o2_columns": ["O"], "time_column": "Time", "max_gap_seconds": None, "filename_period": True,
        }]
        with closing(sqlite3.connect(self.cache)) as db:
            key, frames = db.execute("SELECT query_key, payload FROM gas_results_v1").fetchone()
            component, = db.execute("SELECT payload FROM gas_components_v1").fetchone()
        self.assertEqual(key, hashlib.sha256(json.dumps(query, sort_keys=True).encode()).hexdigest())
        self.assertEqual(list(json.loads(frames)), ["tubes", "monthly", "issues", "files", "settings", "channels"])
        self.assertEqual(set(json.loads(component)), {"totals", "records", "issues"})

    def test_cached_result_reports_current_inventory_without_reopening_selected_csv(self):
        fresh = calculate_monthly_usage(self.root, self.config, period_cache=self.cache)
        (self.root / "TUBE01_260201_0.csv").touch()
        events = []
        with patch("gas_usage.read_flow_csv", side_effect=AssertionError("unexpected read")):
            warm = calculate_monthly_usage(
                self.root, self.config, lambda *args: events.append(args), period_cache=self.cache,
            )
        self.assertEqual(events, [
            (0, 2, "Selecting dates by filename without reading CSV contents"),
            (2, 2, "Reusing results for unchanged logs"),
        ])
        expected = fresh.settings.set_index("Setting")
        expected.loc["Scanned files", "Value"] = 2
        expected.loc["Skipped outside period", "Value"] = 1
        expected.loc["Result cache", "Value"] = "Reused (source metadata unchanged)"
        pd.testing.assert_frame_equal(warm.settings.set_index("Setting"), expected)

    def test_cancellation_flushes_only_completed_components_and_resume_reuses_them(self):
        second = self.root / "TUBE02_260101_0.csv"
        second.write_bytes(self.path.read_bytes())
        stop = False

        def progress(done, total, message):
            nonlocal stop
            if done == 1 and message.endswith(second.name):
                stop = True

        with self.assertRaises(CalculationCancelled):
            calculate_monthly_usage(self.root, self.config, progress, lambda: stop, period_cache=self.cache)
        resumed = calculate_monthly_usage(self.root, self.config, period_cache=self.cache)
        settings = resumed.settings.set_index("Setting")["Value"]
        self.assertEqual(settings["Result cache"], "Fresh calculation")
        self.assertEqual(settings["Reused files"], 1)
        self.assertEqual(settings["Direct streaming files"], 1)
        self.assertEqual(resumed.files["Tube"].tolist(), ["TUBE01", "TUBE02"])
        self.assertAlmostEqual(resumed.monthly.iloc[0]["N2 (ft³)"], 2.0)

    def test_legacy_range_drift_is_fatal_and_never_publishes_incomplete_totals(self):
        config = GasUsageConfig("2026-01", "2026-01", ("N",), ("O",), filename_period=False)
        start = pd.Timestamp("2026-01-01").value
        with (
            patch("gas_usage.LogPeriodIndex.bounds", return_value=(start, start)),
            self.assertRaisesRegex(SourceChanged, "recording period changed"),
        ):
            calculate_monthly_usage(self.root, config, period_cache=self.cache)
        result = calculate_monthly_usage(self.root, config, period_cache=self.cache)
        self.assertEqual(result.settings.set_index("Setting").loc["Reused files", "Value"], 0)
        self.assertAlmostEqual(result.monthly.iloc[0]["N2 (ft³)"], 1.0)
