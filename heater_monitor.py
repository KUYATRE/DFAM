"""Monitor the same per-run Heater Life diagnoses used by the dashboard."""

from collections import Counter
from dataclasses import replace
from contextlib import closing
from itertools import chain
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QStandardPaths, Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QApplication

from background_work import background_resources
from utils.source_metadata import source_stamp
from heater_baseline import HOLD, NORMAL, SUSPECT, assess, connect
from heater_life import scan, scan_sources
from heater_settings import load_settings
from heater_measurements import Measurements, Policy
from heater_performance import analyze, prepare, smoothing_only


def database_path():
    data = Path(QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation))
    return data / "DFAM" / "HeaterDiagnostics" / "diagnostics.sqlite3"


def latest_locations(items):
    rank = {SUSPECT: 2, NORMAL: 1, HOLD: 0}
    locations = {}
    for item in items:
        row = item.row
        key = row.tube, row.zone
        previous = locations.get(key)
        if previous is None or (row.start, rank[item.state]) > (previous.row.start, rank[previous.state]):
            locations[key] = item
    return sorted(locations.values(), key=lambda a: (-rank[a.state], a.row.tube, a.row.zone))


class HeaterScan(QObject):
    progress = Signal(str)
    finished = Signal(object, object, str)
    # Reuse a completed evaluation when reopening an unchanged source and reference set.
    snapshot = None

    def __init__(self, root, cfg, db_path, history_dir, extra, previous=None):
        super().__init__()
        self.root, self.cfg, self.db_path = root, cfg, db_path
        self.history_dir, self.extra = history_dir, extra
        self.cancelled = Event()
        self.previous = previous
        self.inventory = None
        self.performance = None

    def revisions(self, db):
        return tuple(
            db.execute("SELECT max(id) FROM " + name + " WHERE root=?", (str(self.root),)).fetchone()[0]
            for name in ("spike_baselines", "heater_replacements", "hpi_versions")
        )

    def run(self):
        try:
            with background_resources(), closing(connect(self.db_path)) as db:
                prepare(db)
                sources = scan_sources(self.root, self.cancelled.is_set, self.history_dir, self.extra)
                files, aborts, source_issues = sources
                stamps = {}
                for path, _, _ in files:
                    if self.cancelled.is_set():
                        return
                    stamps[path] = source_stamp(path)
                revisions = self.revisions(db)
                inventory = (self.root, self.history_dir, self.cfg, stamps, aborts, tuple(source_issues))
                if self.cancelled.is_set():
                    return
                previous = None
                if self.previous:
                    (prior, last_revisions), results, report = self.previous
                    unchanged = (prior[:2], prior[3:], last_revisions) == (inventory[:2], inventory[3:], revisions)
                    if unchanged and smoothing_only(prior[2], self.cfg):
                        self.inventory = inventory, revisions
                        self.performance = (report if prior[2] == self.cfg else
                                            report.resmooth(Policy(**self.cfg.performance)))
                        self.finished.emit(results, source_issues, "")
                        return
                    if prior[2].conditions == self.cfg.conditions:
                        previous = report
                measurements = Measurements(db, self.root, self.cfg, previous)
                rows, issues = scan(
                    self.root, self.cfg, db, self.cancelled.is_set, self.progress.emit, sources=sources,
                    measurements=measurements, stamps=stamps)
                db.commit()
                if self.cancelled.is_set():
                    return
                self.progress.emit("Tube 1 기준표 · 관측 가동시간 및 HPI 추세 계산 중…")
                self.performance = analyze(measurements, self.cancelled.is_set)
                if self.cancelled.is_set():
                    return
                revisions = self.revisions(db)
                signature = (
                    self.root,
                    self.db_path,
                    replace(self.cfg, performance={}),
                    revisions[:2],
                    tuple((r.path, r.stamp, r.group(), r.idle_hours) for r in rows),
                )
                cached = HeaterScan.snapshot
                if cached is not None and cached[0] == signature:
                    results = cached[1]
                else:
                    results = assess(rows, db, self.root, self.cfg)
                    # First-open automatic creation can change the revision during assess().
                    revisions = (
                        db.execute(
                            "SELECT max(id) FROM spike_baselines WHERE root=?", (str(self.root),)
                        ).fetchone()[0],
                        *revisions[1:],
                    )
                    HeaterScan.snapshot = (*signature[:3], revisions[:2], signature[4]), results
                if not issues and all(stamp is not None for stamp in stamps.values()):
                    self.inventory = inventory, revisions
            error = ""
        except Exception as exc:  # noqa: BLE001 - propagate worker failures to the dialog.
            results, issues, error = [], [], str(exc)
        if not self.cancelled.is_set():
            self.finished.emit(results, issues, error)


class HeaterMonitor(QObject):
    """Serialize dialog and periodic scans, including while the main window is minimized."""

    finished = Signal(object, object, str)
    progress = Signal(str)
    alertsChanged = Signal(int, int)

    def __init__(self, window, database=None):
        super().__init__(window)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.db_path = database or database_path()
        self.root, self.history_dir = window.root_dir, window.history_dir
        self.cfg = load_settings(self.root)
        self.extra = self.worker = self.previous = None
        self.performance = None
        self.alerts = set()
        self.alert_rows = []
        self.stopped = False
        self.invalidated = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(0)

    def set_sources(self, root, history_dir):
        if (root, history_dir) == (self.root, self.history_dir):
            return
        self.root, self.history_dir = root, history_dir
        self.previous = None
        self.publish([])
        self.request(load_settings(root), None)

    def request(self, cfg, extra):
        self.cfg, self.extra = cfg, extra
        self.poll()

    def poll(self):
        if self.worker or self.stopped:
            return
        if self.timer.interval() == 0:
            self.timer.setInterval(60_000)
        self.worker = HeaterScan(self.root, self.cfg, self.db_path, self.history_dir, self.extra, self.previous)
        self.invalidated = False
        self.worker.progress.connect(self.progress, Qt.QueuedConnection)
        self.worker.finished.connect(self.completed, Qt.QueuedConnection)
        self.pool.start(self.worker.run)

    def completed(self, items, issues, error):
        worker, self.worker = self.worker, None
        if self.stopped or worker is None:
            return
        if self.invalidated or (worker.root, worker.history_dir, worker.cfg, worker.extra) != (
            self.root, self.history_dir, self.cfg, self.extra
        ):
            self.poll()
            return
        if not error:
            if not self.previous or self.previous[1] is not items:
                self.publish(items, issues)
            self.performance = worker.performance
            self.previous = (worker.inventory, items, self.performance) if worker.inventory is not None else None
        self.finished.emit(items, issues, error)

    def reference_changed(self, items):
        self.invalidated = True
        self.previous = None
        self.publish(items)
        self.poll()

    def publish(self, items, issues=()):
        # A temporarily unreadable run cannot clear a previously reported alarm.
        failed_paths = {issue.partition(" · ")[0] for issue in issues}
        retained = (a for a in self.alert_rows if a.row.path in failed_paths)
        current = (a for a in items if not Path(a.row.path).is_absolute())
        locations = latest_locations(chain(current, retained))
        self.alert_rows = [a for a in locations if a.state in (SUSPECT, HOLD)]
        alerts = {(a.row.tube, a.row.zone, a.row.start, a.state) for a in self.alert_rows}
        if alerts == self.alerts:
            return
        fresh = alerts - self.alerts
        self.alerts = alerts
        counts = Counter(key[-1] for key in alerts)
        self.alertsChanged.emit(counts[SUSPECT], counts[HOLD])
        window = self.parent()
        if fresh and window.isMinimized():
            QApplication.alert(window)

    def stop(self):
        self.stopped = True
        self.timer.stop()
        if self.worker:
            self.worker.cancelled.set()
        self.pool.waitForDone()
