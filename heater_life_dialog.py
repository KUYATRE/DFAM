"""Zone-level furnace diagnostics backed by per-run RecipeProcLog."""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from threading import Event

from PySide6.QtCharts import QChart, QChartView
from PySide6.QtCore import QDateTime, QObject, QStandardPaths, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PlainTextEdit as QPlainTextEdit
from qfluentwidgets import qconfig

from background_work import background_resources
from fluent_ui import FluentComboBox as QComboBox
from fluent_ui import FluentLineEdit as QLineEdit
from gas_usage_cache import source_stamp
from heater_baseline import (
    HOLD,
    METRICS,
    NORMAL,
    SUSPECT,
    add_replacement,
    assess,
    connect,
    replay_at,
)
from heater_charts import reference_duration, trace_chart, trend_chart
from heater_life import digest, load_trace, scan
from heater_log_review import choose_low_response, low_response_windows, show_window_log
from heater_reference_dialog import ReferenceDialog
from heater_selection import limit
from heater_settings import SettingsDialog, dialog_actions, load_settings, save_settings
from heater_widgets import TubeStatusCards, button, number, populate, state_color, status_counts, table


class HeaterScan(QObject):
    progress = Signal(str)
    finished = Signal(object, object, str)
    # Reuse a completed evaluation when reopening an unchanged source and reference set.
    snapshot = None

    def __init__(self, root, cfg, db_path, history_dir, extra):
        super().__init__()
        self.root, self.cfg, self.db_path = root, cfg, db_path
        self.history_dir, self.extra = history_dir, extra
        self.cancelled = Event()

    def run(self):
        try:
            with background_resources(), closing(connect(self.db_path)) as db:
                rows, issues = scan(
                    self.root, self.cfg, db, self.cancelled.is_set, self.progress.emit, self.history_dir, self.extra
                )
                db.commit()
                if self.cancelled.is_set():
                    return
                revisions = tuple(
                    db.execute("SELECT max(id) FROM " + name + " WHERE root=?", (str(self.root),)).fetchone()[0]
                    for name in ("spike_baselines", "heater_replacements")
                )
                signature = (
                    self.root,
                    self.db_path,
                    self.cfg,
                    revisions,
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
                        revisions[1],
                    )
                    HeaterScan.snapshot = (*signature[:3], revisions, signature[4]), results
            error = ""
        except Exception as exc:  # noqa: BLE001 - propagate worker failures to the dialog.
            results, issues, error = [], [], str(exc)
        if not self.cancelled.is_set():
            self.finished.emit(results, issues, error)


class HeaterLifeDialog(QDialog):
    def __init__(self, root, parent=None, *, database=None):
        super().__init__(parent)
        self.root = Path(root).resolve()
        self.cfg = load_settings(self.root)
        self.db_path = (
            Path(database)
            if database
            else Path(QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation))
            / "DFAM"
            / "HeaterDiagnostics"
            / "diagnostics.sqlite3"
        )
        self.history_dir = getattr(parent, "history_dir", self.root / "RecipeHistoryLog")
        panel = getattr(parent, "plot_panel", None)
        current = getattr(panel, "csv_path", None) if getattr(panel, "_mode", "single") == "single" else None
        self.opened = Path(current).resolve() if current else None
        self.worker = self.trace = self.trace_key = None
        self.items, self.locations, self.history, self.issues = [], [], [], []
        self.selected = None
        self.setWindowTitle("Heater Life · Zone별 가열 성능")
        self.resize(1180, 790)
        outer = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItem("위치별 최신 Run")
        if self.opened:
            self.scope.addItem("열린 Run · " + self.opened.name)
            self.scope.setCurrentIndex(1)
        self.scope.currentIndexChanged.connect(self.overview)
        bar.addWidget(self.scope)
        bar.addStretch()
        self.refresh_btn = button(bar, "새로 고침", self.load)
        self.config_btn = button(bar, "진단 설정", self.configure)
        self.issue_btn = button(bar, "파일 진단", self.show_issues)
        outer.addLayout(bar)
        self.status = QLabel()
        outer.addWidget(self.status)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        overview = QWidget()
        pane = QVBoxLayout(overview)
        self.summary = QLabel()
        pane.addWidget(self.summary)
        self.tube_cards = TubeStatusCards()
        self.tube_cards.zoneActivated.connect(self.open_details)
        pane.addWidget(self.tube_cards)
        self.over = table(["Tube", "Zone", "최근 Run", "MV · 초기 열 조건", "상태", "판정 근거"])
        pane.addWidget(self.over)
        self.over.cellDoubleClicked.connect(self.open_location)
        actions = QHBoxLayout()
        button(actions, "선택 위치 상세보기", self.open_location)
        button(actions, "저상승률 분석 로그", self.review_low_response)
        pane.addLayout(actions)
        self.tabs.addTab(overview, "위치 현황")
        detail = QWidget()
        pane = QVBoxLayout(detail)
        self.group = QComboBox()
        self.group.currentIndexChanged.connect(self.choose_group)
        pane.addWidget(self.group)
        split = QSplitter(Qt.Vertical)
        pane.addWidget(split)
        self.runs = table(
            ["Run 시작", "교체 구분", "상태", "Spike 기울기 (°C/min)", "하락 EWMA (°C/min)", "판정 근거"], True
        )
        self.runs.currentCellChanged.connect(self.select_run)
        split.addWidget(self.runs)
        self.graph_tabs = QTabWidget()
        split.addWidget(self.graph_tabs)
        self.metric_choice = QComboBox()
        for key, label in METRICS.items():
            self.metric_choice.addItem(label, key)
        self.metric_choice.currentIndexChanged.connect(self.draw_trend)
        graph_page = QWidget()
        gp = QVBoxLayout(graph_page)
        gp.addWidget(self.metric_choice)
        self.trend = QChartView()
        self.trend.setRenderHint(QPainter.Antialiasing)
        gp.addWidget(self.trend)
        self.graph_tabs.addTab(graph_page, "최근 Run 추이")
        self.raw = QChartView()
        self.raw.setRenderHint(QPainter.Antialiasing)
        raw_page = QWidget()
        raw_layout = QVBoxLayout(raw_page)
        self.window_choice = QComboBox()
        self.window_choice.currentIndexChanged.connect(self.draw_graph)
        window_bar = QHBoxLayout()
        window_bar.addWidget(self.window_choice, 1)
        self.log_button = button(window_bar, "분석에 사용한 로그", self.review_window)
        raw_layout.addLayout(window_bar)
        raw_layout.addWidget(self.raw)
        self.reference = QLabel()
        self.reference.setTextFormat(Qt.PlainText)
        self.reference.setWordWrap(True)
        raw_layout.addWidget(self.reference)
        self.graph_tabs.addTab(raw_page, "Spike TC · MV 분석창")
        self.metrics = table(["지표", "현재값", "정상 중심값", "편차", "정상 변동폭", "EWMA", "판정 편차 기준"])
        self.graph_tabs.addTab(self.metrics, "기준값과 편차")
        self.graph_tabs.currentChanged.connect(self.draw_graph)
        split.setSizes([190, 380])
        self.evidence = QLabel()
        self.evidence.setWordWrap(True)
        pane.addWidget(self.evidence)
        bar = QHBoxLayout()
        button(bar, "선정 근거", lambda: self.manage_reference(0))
        self.register_btn = button(bar, "기준선 수정", lambda: self.manage_reference(1))
        button(bar, "제외 구간", self.show_exclusions)
        button(bar, "Heater 교체 등록", self.replacement)
        button(bar, "기준선·교체·판정 이력", self.show_archive)
        pane.addLayout(bar)
        self.tabs.addTab(detail, "Zone 상세")
        self.tabs.setTabEnabled(1, False)
        qconfig.themeChangedFinished.connect(self.refresh_dashboard_colors)
        self.load()

    def load(self):
        if self.worker:
            return
        self.status.setText("RecipeProcLog 확인 중…")
        self.summary.clear()
        self.tube_cards.hide()
        self.refresh_btn.setEnabled(False)
        self.config_btn.setEnabled(False)
        self.tabs.setCurrentIndex(0)
        self.tabs.setEnabled(False)
        self.worker = HeaterScan(self.root, self.cfg, self.db_path, self.history_dir, self.opened)
        self.worker.progress.connect(self.status.setText, Qt.QueuedConnection)
        self.worker.finished.connect(self.loaded, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(self.worker.run)

    def loaded(self, items, issues, error):
        self.worker = None
        self.items, self.issues = items, issues
        self.tabs.setEnabled(True)
        self.tabs.setTabEnabled(1, False)
        self.refresh_btn.setEnabled(True)
        self.config_btn.setEnabled(True)
        self.selected = self.trace_key = self.trace = None
        self.status.setText(
            error
            or f"기본 분석 Step {self.cfg.analysis_step} · Boat In 다다음 Step부터 Boat Out 직전까지 · MV 진입 후 {self.cfg.delay:g}초 지연 · {self.cfg.window:g}초 Spike TC 응답 · 시범 기준 {self.cfg.min_samples} Run · EWMA {self.cfg.alpha:g} · {self.cfg.consecutive}회 연속"
        )
        self.overview()
        if error:
            self.summary.setText("로그 분석 실패")

    def overview(self, *_):
        self.tabs.setTabEnabled(1, False)
        self.tabs.setCurrentIndex(0)
        self.selected = None
        rank = {SUSPECT: 2, NORMAL: 1, HOLD: 0}
        locations = {}
        for a in self.items:
            r = a.row
            if self.scope.currentIndex() == 1 and (self.root / r.path) != self.opened:
                continue
            key = r.tube, r.zone
            prev = locations.get(key)
            if prev is None or (r.start, rank[a.state]) > (prev.row.start, rank[prev.state]):
                locations[key] = a
        self.locations = sorted(locations.values(), key=lambda a: (-rank[a.state], a.row.tube, a.row.zone))
        populate(
            self.over,
            [(a.row.tube, a.row.zone, a.row.start, a.row.condition(), a.state, a.evidence) for a in self.locations],
        )
        self.refresh_dashboard_colors()
        if self.locations:
            self.over.selectRow(0)

    def refresh_dashboard_colors(self):
        if self.worker:
            return
        self.tube_cards.set_locations(self.locations)
        if not self.locations and self.summary.text() == "로그 분석 실패":
            return
        counts = Counter(a.state for a in self.locations)
        self.summary.setText(status_counts(counts, (SUSPECT, NORMAL, HOLD)))
        for i, assessment in enumerate(self.locations):
            self.over.item(i, 4).setForeground(QColor(state_color(assessment.state)))

    def open_location(self, *_):
        idx = self.over.currentRow()
        if idx < 0:
            return
        self.open_details(self.locations[idx])

    def review_low_response(self):
        opened = self.opened if self.scope.currentIndex() == 1 else None
        chosen = choose_low_response(
            self, low_response_windows(self.items, self.root, opened), "열린 Run" if opened else "전체 Run 이력"
        )
        if chosen:
            assessment, index = chosen
            self.open_details(assessment)
            self.window_choice.setCurrentIndex(index)
            self.graph_tabs.setCurrentIndex(1)
            if self.log_button.isEnabled():
                self.review_window()

    def open_details(self, chosen):
        self.selected = chosen
        r = chosen.row
        grouped = {}
        for a in self.items:
            if (a.row.tube, a.row.zone) == (r.tube, r.zone):
                grouped.setdefault(a.row.group(), []).append(a)
        self.grouped = grouped
        self.group.blockSignals(True)
        self.group.clear()
        for key, items in grouped.items():
            v = items[-1].row
            self.group.addItem(
                f"{v.tube} · {v.zone} · {v.condition()}",
                key,
            )
        self.group.setCurrentIndex(self.group.findData(r.group()))
        self.group.blockSignals(False)
        self.tabs.setTabEnabled(1, True)
        self.tabs.setCurrentIndex(1)
        self.choose_group()

    def choose_group(self, *_):
        if self.group.currentIndex() < 0:
            return
        self.history = self.grouped[self.group.currentData()]
        chosen = self.selected if self.selected in self.history else self.history[-1]
        self.runs.blockSignals(True)
        populate(
            self.runs,
            [
                (
                    a.row.start,
                    f"교체 #{a.epoch}" if a.epoch else "최초",
                    a.state,
                    number(a.row.rate),
                    number(a.ewma.get("rate")),
                    a.evidence,
                )
                for a in self.history
            ],
        )
        i = self.history.index(chosen)
        self.runs.setCurrentCell(i, 0)
        self.runs.selectRow(i)
        self.runs.blockSignals(False)
        self.select_run(i)

    def select_run(self, i, *_):
        if i < 0 or i >= len(self.history):
            return
        a = self.selected = self.history[i]
        r = a.row
        base = a.baseline
        label = f"기준 #{base['id']} {base['label']} (n={base['n']})" if base else "적용 기준선 없음"
        if ref := a.reference:
            total = ref["audit"].get("total")
            label = (
                f"{ref['origin']} #{ref['id']} · {r.condition()} · 사용 기간 {a.period} · "
                + (f"유효 {total} Run 중 " if total is not None else "")
                + f"{ref['n']} Run 선정 · "
                f"{min(ref['starts'])} ~ {max(ref['starts'])} · 기준 {ref['stats']['rate']['center']:.2f} · "
                f"변동폭 {ref['stats']['rate']['spread']:.2f} · 허용폭 {limit(ref['stats'], self.cfg):.2f}°C/min · "
                f"{ref['effective']} 이후 적용"
                + (f" · 당시 적용 #{base['id']}" if base and base["id"] != ref["id"] else "")
            )
        abort = " · Abort Run (기준선 후보 제외)" if r.aborted else ""
        inspection = "\n현장 점검 항목 · Heater 소자, 전력 계통, Spike TC 측정 상태" if a.state == SUSPECT else ""
        self.evidence.setText(
            f"{r.path} · {a.state} · {a.evidence}{abort}\n{label} · 유효창 {len(r.windows)}개 · "
            f"직전 Run 이후 {number(r.idle_hours)}시간{inspection}"
        )
        self.window_choice.blockSignals(True)
        self.window_choice.clear()
        for win in r.windows:
            self.window_choice.addItem(
                f"{win['begin']:g}~{win['end']:g}초 · 시작 {win['tc']:.2f}°C · "
                f"MV {win['mv_min']:g}~{win['mv_max']:g}% · {win['rate']:.2f}°C/min · {win['count']}샘플 · "
                f"전력 {number(win['power'])} kW · 인접 MV {number(win['neighbor_mv'])}%"
            )
        self.window_choice.blockSignals(False)
        records = []
        for k, label in METRICS.items():
            value = getattr(r, k)
            stats = base["stats"].get(k, {}) if base else {}
            center = stats.get("center")
            diff = value - center if value is not None and center is not None else None
            records.append(
                [
                    label,
                    number(value),
                    number(center),
                    number(diff),
                    number(stats.get("spread")),
                    number(a.ewma.get(k)),
                    number(a.thresholds.get(k)),
                ]
            )
        populate(self.metrics, records)
        self.draw_graph()

    def verified_trace(self, row):
        path = self.root / row.path
        stamp = source_stamp(path)
        if not stamp or row.stamp not in (digest([stamp, True]), digest([stamp, False])):
            raise ValueError(f"원본 누락 또는 변경 · 새로 고침 필요\n{path}")
        key = path, stamp, row.tag_signature
        if key != self.trace_key:
            trace = load_trace(path, self.cfg.mappings.get(row.tube, {}), self.cfg.log_columns)
            if source_stamp(path) != stamp:
                raise ValueError(f"읽는 중 원본 변경 · 새로 고침 필요\n{path}")
            self.trace, self.trace_key = trace, key
        return self.trace

    def review_window(self):
        i = self.window_choice.currentIndex()
        if self.selected and i >= 0:
            r = self.selected.row
            try:
                show_window_log(self, self.root / r.path, r, self.verified_trace(r), r.windows[i])
            except (OSError, ValueError) as exc:
                self.draw_graph()
                QMessageBox.information(self, "분석에 사용한 로그", str(exc))

    def draw_graph(self, *_):
        if not self.selected:
            return
        if self.graph_tabs.currentIndex() == 0:
            self.draw_trend()
        elif self.graph_tabs.currentIndex() == 1:
            r = self.selected.row
            self.log_button.setEnabled(False)
            try:
                trace = self.verified_trace(r)
                i = self.window_choice.currentIndex()
                window = r.windows[i] if i >= 0 else None
                chart = trace_chart(trace, r, self.cfg.max_gap, window)
                self.reference.setText(reference_duration(trace, r, window, self.cfg))
                self.log_button.setEnabled(window is not None)
            except (OSError, ValueError) as exc:
                chart = QChart()
                chart.setTitle(str(exc))
                self.reference.clear()
            self.set_chart(self.raw, chart)

    @staticmethod
    def set_chart(view, chart):
        old = view.chart()
        view.setChart(chart)
        if old:
            old.deleteLater()

    def draw_trend(self, *_):
        if self.selected:
            self.set_chart(self.trend, trend_chart(self.history, self.metric_choice.currentData(), self.selected))

    def configure(self):
        focus = self.selected
        if focus is None and self.over.currentRow() >= 0:
            focus = self.locations[self.over.currentRow()]
        r = focus.row if focus else None
        dlg = SettingsDialog(
            self.cfg, r.tube if r else "", r.zone if r else "", r.path if r and not r.recipe else "", self
        )
        if dlg.exec():
            self.cfg = dlg.result_cfg
            save_settings(self.root, self.cfg)
            self.load()

    def manage_reference(self, tab):
        if not self.selected:
            return
        focus = self.selected
        if focus.row.level is None:
            QMessageBox.information(self, "기준선", focus.evidence)
            return
        location = [a.row for a in self.items if (a.row.tube, a.row.zone) == (focus.row.tube, focus.row.zone)]
        with closing(connect(self.db_path)) as db:
            dialog = ReferenceDialog(db, self.root, location, focus, self.cfg, tab, self)
            if not dialog.exec():
                return
            if dialog.raw_source:
                match = next(
                    (a for a in self.history if (a.row.start, a.row.path, a.row.stamp) == dialog.raw_source), None
                )
                if match:
                    self.runs.setCurrentCell(self.history.index(match), 0)
                    self.graph_tabs.setCurrentIndex(1)
                return
            scope = (focus.row.group(), focus.epoch)
            replay = assess(dialog.pool.rows, db, self.root, self.cfg, automatic=False, scope=scope)
        updated = {(a.row.path, a.row.group()): a for a in replay if (a.row.group(), a.epoch) == scope}
        previous_items = self.items
        self.items = [updated.get((a.row.path, a.row.group()), a) for a in self.items]
        cached = HeaterScan.snapshot
        if cached and cached[1] is previous_items:
            with closing(connect(self.db_path)) as db:
                old_version, old_epoch = cached[0][3]
                new_count, new_version = db.execute(
                    "SELECT count(*),max(id) FROM spike_baselines WHERE root=? AND id>?",
                    (str(self.root), old_version or 0),
                ).fetchone()
                latest_epoch = db.execute(
                    "SELECT max(id) FROM heater_replacements WHERE root=?", (str(self.root),)
                ).fetchone()[0]
            if new_count == 1 and old_epoch == latest_epoch:
                HeaterScan.snapshot = (*cached[0][:3], (new_version, latest_epoch), cached[0][4]), self.items
        self.overview()
        self.open_details(updated[(focus.row.path, scope[0])])
        self.status.setText(f"기준선 반영 · 해당 비교 조건의 {len(updated)} Run 재평가")

    def replacement(self):
        if not self.selected:
            return
        r = self.selected.row
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{r.tube} · {r.zone} Heater 교체")
        form = QFormLayout(dlg)
        at = QDateTimeEdit(QDateTime.currentDateTime())
        at.setCalendarPopup(True)
        at.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        reason = QLineEdit()
        form.addRow("교체 시각", at)
        form.addRow("교체 사유", reason)
        form.addRow(dialog_actions(dlg))
        if dlg.exec():
            try:
                with closing(connect(self.db_path)) as db:
                    add_replacement(
                        db, self.root, r.tube, r.zone, at.dateTime().toString("yyyy-MM-dd HH:mm:ss"), reason.text()
                    )
            except (ValueError, sqlite3.Error) as exc:
                QMessageBox.warning(self, "교체 기록", str(exc))
                return
            self.load()

    def show_exclusions(self):
        if self.selected:
            self.show_text(
                "Run 제외 구간",
                [
                    f"MV 진입 {sec:g}초 · {level:g}% · {reason}"
                    for sec, level, reason in self.selected.row.exclusions
                ]
                or [self.selected.row.quality or "제외 구간 없음"],
            )

    def show_archive(self):
        if not self.selected:
            return
        r = self.selected.row
        key = str(self.root), r.tube, r.zone
        lines = [f"{r.tube} · {r.zone}  |  교체 기록"]
        with closing(connect(self.db_path)) as db:
            for e in db.execute(
                "SELECT * FROM heater_replacements WHERE root=? AND tube=? AND zone=? ORDER BY at", key
            ):
                lines.append(f"#{e['id']}   {e['at']}   {e['reason']}")
            scope = [a.row for a in self.items if (a.row.tube, a.row.zone) == (r.tube, r.zone)]
            past = next(
                (
                    a
                    for a in replay_at(scope, db, self.root, self.cfg, r.end)
                    if a.row.path == r.path and a.row.group() == r.group()
                ),
                None,
            )
            if past:
                lines.append(f"\n선택 Run 종료 시점 재현 · {r.end}까지의 자료 · 현재 판정 설정")
                lines.append(f"{past.state} · {past.evidence}")
            lines.append("\n선택한 운전 조건의 기준선 · 교체 전후 비교")
            for b in db.execute(
                "SELECT * FROM spike_baselines WHERE root=? AND tube=? AND zone=? AND grp=? ORDER BY effective",
                (*key, r.group()),
            ):
                lines.append(
                    f"\n기준 #{b['id']} {b['label']} · 교체 #{b['epoch']} · {b['effective']} 이후 · n={b['n']}"
                )
                for k, stat in json.loads(b["stats"]).items():
                    lines.append(
                        f"  {METRICS[k]}   {number(stat['center'])} ± {number(stat['spread'])}   n={stat['n']}"
                    )
                lines.extend("  " + v["path"] for v in json.loads(b["sources"]))
            current_groups = {row.group() for row in scope}
            earlier = db.execute(
                "SELECT id,grp,label,n,effective,stats,sources FROM spike_baselines "
                "WHERE root=? AND tube=? AND zone=? ORDER BY id",
                key,
            )
            older_lines = []
            for b in earlier:
                if b["grp"] in current_groups:
                    continue
                s = json.loads(b["sources"])[0]
                rate = json.loads(b["stats"])["rate"]["center"]
                older_lines.append(
                    f"#{b['id']} {b['label']} · MV {s['mv_low']:g}~{s['mv_high']:g}% · "
                    f"시작 Spike {s['tc_low']:g}~{s['tc_high']:g}°C · {rate:.2f}°C/min · "
                    f"{b['n']} Run · {b['effective']} 이후"
                )
            if older_lines:
                lines.extend(["\n이전 비교 조건의 Spike TC 기준선", *older_lines])
            lines.append("\n위치별 판정 이력 (최근 평가 시각순)")
            for h in db.execute(
                "SELECT start,saved,baseline,state,evidence,epoch FROM spike_history WHERE root=? AND tube=? AND zone=? ORDER BY saved DESC,start DESC",
                key,
            ):
                lines.append(
                    f"{h['start']} · 평가 {h['saved']} · 교체 #{h['epoch']} · 기준 {h['baseline'] or '—'} · {h['state']} · {h['evidence']}"
                )
            lines.append("\nv3.20 PV·평균 MV 기준선과 과거 판정")
            for b in db.execute(
                "SELECT * FROM heater_baselines WHERE root=? AND tube=? AND zone=? ORDER BY effective", key
            ):
                stats = json.loads(b["stats"])
                lines.append(
                    f"#{b['id']} {b['label']} · {b['effective']} · n={b['n']} · "
                    f"평균 MV {number(stats.get('mv', {}).get('center'))}% · 도달시간 {number(stats.get('duration', {}).get('center'))}초"
                )
            for h in db.execute(
                "SELECT start,state,evidence FROM heater_history WHERE root=? AND tube=? AND zone=? ORDER BY start DESC",
                key,
            ):
                lines.append(f"{h['start']} · {h['state']} · {h['evidence']}")
        self.show_text("교체·정상 기준선·판정 이력", lines)

    def show_text(self, title, lines):
        dlg = QDialog(self)
        dlg.resize(900, 550)
        dlg.setWindowTitle(title)
        layout = QVBoxLayout(dlg)
        content = QPlainTextEdit()
        content.setReadOnly(True)
        content.setPlainText("\n".join(lines))
        layout.addWidget(content)
        button(layout, "닫기", dlg.accept)
        dlg.exec()

    def show_issues(self):
        self.show_text(
            "파일 진단",
            self.issues
            or ["파일 읽기 오류 없음. 각 Zone의 결측·보류 사유는 위치 현황과 상세 화면에서 확인하세요."],
        )

    def done(self, result):
        if self.worker:
            self.worker.cancelled.set()
        super().done(result)
