"""Windows offscreen application benchmark using only generated data."""

import argparse
import json
import os
import sys
from contextlib import chdir, closing
from math import isclose
from multiprocessing import get_context
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch

NORMAL_ROWS = 10_000
GAS_ROWS = 28_800
HEATER_RUNS = 12


def generate(root: Path, large_rows: int) -> None:
    """Keep generation time and its memory high-water mark out of measured processes."""
    import numpy as np
    import pandas as pd
    from boat_timeline_benchmark import generate as generate_timeline

    from gas_usage import CM3_PER_FT3, DEFAULT_N2, DEFAULT_O2

    for name in ("gas", "heater", "timeline", "alarms", "history", "process"):
        (root / name).mkdir()
    for name, rows in (("sample", NORMAL_ROWS), ("large", large_rows)):
        index = np.arange(rows)
        pd.DataFrame({
            "Time": pd.date_range("2025-01-01", periods=rows, freq="s"),
            "Temp": 700 + index % 40, "Pressure": index % 100,
            "Step No": index // 600, "Step Name": "Ramp",
        }).to_csv(root / "process" / f"{name}.csv", index=False)
    gas = pd.DataFrame({"Time": pd.date_range("2025-01-01", periods=GAS_ROWS, freq="s"), "Tube ID": 1})
    for channels in (DEFAULT_N2, DEFAULT_O2):
        for channel in channels:
            gas[channel] = CM3_PER_FT3 / len(channels)
    gas.to_csv(root / "gas" / "TUBE01_250101_0.csv", index=False)
    sec = np.arange(48)
    for day in range(HEATER_RUNS):
        pd.DataFrame({
            "Time": pd.Timestamp("2025-01-01") + pd.Timedelta(days=day) + pd.to_timedelta(sec, unit="s"),
            "Tube ID": "T1", "Recipe Name": "A",
            "Step No": [10, 20] + [9] * 46, "Step Name": ["Boat In", "Load"] + ["Ramp"] * 46,
            "ZONE1(Spike)": 704 + (sec - 11) * 0.3, "ZONE1(MV)": np.where(sec >= 1, 80, 30),
            "ZONE1(SP)": 900, "ZONE1(Profile)": 500, "ZONE1(PowerW)": 3000,
        }).to_csv(root / "heater" / f"run{day:02}.csv", index=False)
    generate_timeline(root / "timeline", days=14)


def elapsed(start: float) -> float:
    return (perf_counter() - start) * 1000


def measure_plot(app, panel, folder: Path, large_rows: int, times: dict) -> None:
    from PySide6.QtCore import QTimer

    area = panel._areas[0]
    area.left_cols, area.right_cols = ["Temp"], ["Pressure"]
    plot = panel.plot

    def render():
        start = perf_counter()
        plot()
        area.view.repaint()
        return elapsed(start)

    def first_plot():
        times["first_plot_ms"] = render()

    def load(name, key, rows):
        start = perf_counter()
        panel.load_csv(folder / f"{name}.csv")
        app.processEvents()
        times[key] = elapsed(start)
        if [s.count() for s in area.left_series + area.right_series] != [rows, rows]:
            raise ValueError(f"Unexpected number of rendered points for {name}")

    with patch.object(panel, "plot", first_plot):
        load("sample", "load_ms", NORMAL_ROWS)
    times["replot_ms"] = render()
    load("sample", "reload_ms", NORMAL_ROWS)
    queued = perf_counter()
    QTimer.singleShot(0, lambda: times.update(timer_lag_ms=elapsed(queued)))
    load("large", "large_load_ms", large_rows)
    if "timer_lag_ms" not in times:
        raise RuntimeError("Qt timer did not fire")


def measure_analysis(root: Path, times: dict) -> None:
    from gas_usage import GasUsageConfig, calculate_monthly_usage
    from heater_baseline import assess, connect
    from heater_life import Settings, scan

    config = GasUsageConfig("2025-01", "2025-01")
    for reuse, key in enumerate(("gas_ms", "gas_cache_ms")):
        start = perf_counter()
        gas = calculate_monthly_usage(root / "gas", config, period_cache=Path("gas.sqlite"))
        times[key] = elapsed(start)
        cache = gas.settings.set_index("Setting").at["Result cache", "Value"]
        if cache.startswith("Reused") != bool(reuse):
            raise ValueError(f"Unexpected cache status {cache}")
        for channel in ("N2", "O2"):
            if not isclose(gas.monthly.iloc[0][f"{channel} (ft³)"], (GAS_ROWS - 1) / 60):
                raise ValueError(f"Unexpected {channel} volume")

    cfg = Settings()
    for key in ("heater_ms", "heater_repeat_ms"):
        start = perf_counter()
        with closing(connect(Path("heater.sqlite"))) as db, db:
            rows, issues = scan(root / "heater", cfg, db)
            items = assess(rows, db, root / "heater", cfg)
        times[key] = elapsed(start)
        if issues or len(items) != HEATER_RUNS or any(not isclose(item.row.rate, 18) for item in items):
            raise ValueError(f"Unexpected heater results {issues}")


def measure_timeline(app, folder: Path, times: dict) -> None:
    from boat_timeline import BoatTimelineDialog

    start = perf_counter()
    dialog = BoatTimelineDialog(folder)
    dialog.show()
    try:
        while dialog.scan is not None:
            if elapsed(start) > 60_000:
                raise TimeoutError("Timeline scan")
            app.processEvents()
            sleep(.002)
        app.processEvents()
        dialog.repaint()
        times["timeline_ms"] = elapsed(start)
        if dialog.issues or len(dialog.index.runs) != 6 * 48 * 2:
            raise ValueError(f"Unexpected timeline results {dialog.issues}")
    finally:
        dialog.close()


def sample(source: Path, root: Path, work: Path, large_rows: int) -> None:
    """Use a fresh interpreter, INI files, empty caches and a private working directory."""
    os.chdir(work)
    sys.path.insert(0, str(source))
    start = perf_counter()
    from PySide6 import QtCore
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    settings = QtCore.QSettings

    def local_settings(organization, application):
        return settings(str(work / f"{application}.ini"), settings.IniFormat)

    with patch.object(QtCore, "QSettings", local_settings):
        from fluent_ui import app_stylesheet, configure_fluent
        from main import MainWindow

        app = QApplication([])
        configure_fluent(app)
        app.setWindowIcon(QIcon(str(source / "icons/LP_icon_big.ico")))
        app.setStyleSheet(app_stylesheet())
        with patch("heater_monitor.database_path", return_value=work / "monitor.sqlite"):
            window = MainWindow(root / "process", root / "alarms", root / "history", proc_log_dir=root / "gas")
            window.heater_monitor.stop()
        window.show()
        app.processEvents()
        window.repaint()
        times = {"startup_ms": elapsed(start)}
        try:
            measure_plot(app, window.plot_panel, root / "process", large_rows, times)
            measure_analysis(root, times)
            measure_timeline(app, root / "timeline", times)
        finally:
            window.close()
            app.processEvents()
    import win32api
    import win32process

    info = win32process.GetProcessMemoryInfo(win32api.GetCurrentProcess())
    times["peak_working_set_mib"] = info["PeakWorkingSetSize"] / 1024**2
    Path("sample.json").write_text(json.dumps(times), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--large-rows", type=int, default=100_000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if sys.platform != "win32" or args.repeat < 1 or args.large_rows < 2:
        parser.error("Windows, --repeat >= 1 and --large-rows >= 2 required")
    os.environ.update(QT_QPA_PLATFORM="offscreen", PYTHONHASHSEED="0")
    source = args.source.resolve()
    if not (source / "main.py").is_file():
        parser.error("--source must be a DFAM source tree")
    samples = []
    with TemporaryDirectory() as temp, chdir(temp):
        root = Path(temp).resolve()
        generate(root, args.large_rows)
        for index in range(args.repeat):
            work = root / str(index)
            work.mkdir()
            process = get_context("spawn").Process(target=sample, args=(source, root, work, args.large_rows))
            process.start()
            process.join(300)
            if process.is_alive():
                process.terminate()
                process.join()
                raise TimeoutError("Benchmark sample exceeded 300 seconds")
            if process.exitcode:
                raise RuntimeError(f"Benchmark sample failed with exit code {process.exitcode}")
            samples.append(json.loads((work / "sample.json").read_text(encoding="utf-8")))
    result = {"large_rows": args.large_rows, "samples": samples,
              "median": {key: round(median(s[key] for s in samples), 2) for key in samples[0]}}
    output = json.dumps(result, indent=2)
    print(output)
    if args.output:
        args.output.write_text(output, encoding="utf-8")


if __name__ == "__main__":
    main()
