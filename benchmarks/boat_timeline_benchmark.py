"""Measure initial display and selected-period queries on Windows/Qt.

python benchmarks/boat_timeline_benchmark.py --days 365
python benchmarks/boat_timeline_benchmark.py --folder RecipeDailyHistoryLog
"""

import argparse
from datetime import datetime, timedelta
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication

from boat_timeline import BoatTimelineDialog
from fluent_ui import configure_fluent


def generate(root, days):
    for tube in range(6):
        directory = root / f"TUBE{tube + 1:02}"
        directory.mkdir()
        for day_index in range(days):
            day = datetime(2025, 1, 1) + timedelta(days=day_index)
            path = directory / f"{directory.name}_{day:%y%m%d}.csv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                stream.write("JobID,BoatID,BoatRCount,RecipeName,Step,RunTime,CycleTime,StartTime,EndTime,Status\n")
                for j in range(48):
                    start = day + timedelta(minutes=30 * j)
                    end = start + timedelta(minutes=26)
                    boat = 10000 + 4 * tube + j % 4
                    status = "ABORT" if (day_index + j) % 17 == 0 else "NORMAL"
                    stream.write(f"{48 * day_index + j},{boat},{day_index},TEST,1~12,00:26:00,"
                                 f"00:30:00,{start},{end},{status}\n")


def measure(app, folder):
    start = perf_counter()
    dialog = BoatTimelineDialog(folder)
    dialog.show()
    first = None
    while dialog.scan is not None:
        app.processEvents()
        if first is None and dialog.details.rowCount():
            dialog.repaint()
            first = perf_counter() - start
        sleep(.002)
    app.processEvents()
    dialog.repaint()
    elapsed = perf_counter() - start
    print(f"Runs {len(dialog.index.runs):,}, first populated paint {(first or elapsed):.3f} s, "
          f"complete {elapsed:.3f} s, file issues {len(dialog.issues)}")
    for days in (1, 2, 7):
        times = []
        for _ in range(7):
            dialog.recent_days(3)
            while dialog.scan is not None:
                app.processEvents()
                sleep(.002)
            t = perf_counter()
            dialog.recent_days(days)
            while dialog.scan is not None:
                app.processEvents()
                sleep(.002)
            dialog.repaint()
            app.processEvents()
            times.append(1000 * (perf_counter() - t))
        print(f"{days} days, {dialog.details.rowCount():,} runs, median paint {median(times):.1f} ms")
    dialog.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--folder", type=Path)
    group.add_argument("--days", type=int, default=365)
    args = parser.parse_args()
    app = QApplication([])
    configure_fluent(app)
    if args.folder:
        measure(app, args.folder)
    else:
        with TemporaryDirectory() as directory:
            generate(Path(directory), args.days)
            measure(app, Path(directory))
