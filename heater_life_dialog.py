"""Run-by-run heater temperature and heating-rate trends."""

from pathlib import Path
from dataclasses import dataclass
from threading import Event

import pandas as pd
from PySide6.QtCharts import QChart, QChartView, QLineSeries, QScatterSeries, QValueAxis
from PySide6.QtCore import QObject, QRunnable, QSettings, QSignalBlocker, QStandardPaths, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QSplitter, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import CardWidget, CheckBox, DoubleSpinBox, PrimaryPushButton, PushButton, SubtitleLabel, TitleLabel

from background_work import background_resources
from fluent_ui import FluentComboBox
from heater_life import WINDOW, Channel, Forecast, HeaterCache, Reading, analyze_folder, forecast
from step_statistics import StepStatisticsDialog


class HeaterScan(QObject):
    progress = Signal(str)
    finished = Signal(object, object, object, str)
    cache = None
    overview_snapshot = None

    def __init__(self, root, tolerance):
        super().__init__()
        self.root, self.tolerance = root, tolerance
        if HeaterScan.cache is None:
            directory = Path(QStandardPaths.writableLocation(QStandardPaths.GenericCacheLocation))
            HeaterScan.cache = HeaterCache(directory / "DFAM" / "HeaterLife" / "steps.sqlite3")
        self.cancelled = Event()

    def run(self):
        try:
            with background_resources():
                histories, issues = analyze_folder(self.root, self.tolerance, self.cancelled.is_set,
                                                   self.progress.emit, cache=self.cache)
            error = ""
            snapshot = HeaterScan.overview_snapshot
            if snapshot is not None and snapshot[0] is histories:
                locations = snapshot[1]
            else:
                locations = location_overview(histories)
                if not self.cancelled.is_set():
                    HeaterScan.overview_snapshot = histories, locations
        except Exception as exc:
            histories, issues, locations, error = {}, [], [], str(exc)
        if not self.cancelled.is_set():
            self.finished.emit(histories, issues, locations, error)


def trend_chart(history, estimate, metric, tolerance):
    chart = QChart()
    chart.legend().setAlignment(Qt.AlignBottom)
    x, y = QValueAxis(), QValueAxis()
    x.setTitleText("해당 Tube · 레시피의 Run 순서")
    x.setLabelFormat("%.0f")
    temperature = metric == "설정·실측 온도"
    remaining_runs = metric == "예상 잔여 Run"
    y.setTitleText({"설정·실측 온도": "온도 (°C)", "예상 잔여 Run": "목표 미도달까지 남은 Run"}.get(
        metric, "승온 속도 (°C/min)"))
    chart.addAxis(x, Qt.AlignBottom)
    chart.addAxis(y, Qt.AlignLeft)
    ys = []

    def line(name, values, color, *, dashed=False, markers=False):
        if not values:
            return
        series = QScatterSeries() if markers else QLineSeries()
        series.setName(name)
        series.setColor(QColor(color))
        if markers:
            series.setMarkerSize(11)
        else:
            pen = QPen(QColor(color), 2)
            if dashed:
                pen.setStyle(Qt.DashLine)
            series.setPen(pen)
            series.setPointsVisible(True)
        for run, value in values:
            series.append(run, value)
            ys.append(value)
        chart.addSeries(series)
        series.attachAxis(x)
        series.attachAxis(y)

    if not history:
        chart.setTitle("분석할 승온 구간이 없습니다")
        return chart
    last = history[-1]
    end = last.run
    if remaining_runs:
        estimates = []
        for i, reading in enumerate(history):
            if reading.reach_minutes is not None:
                # Only information already available at that run can enter its estimate.
                predicted = forecast(history[max(0, i + 1 - WINDOW):i + 1]).remaining
                if predicted is not None:
                    estimates.append((reading.run, predicted))
        line("당시 예상 잔여 Run", estimates, "#8152a4", markers=True)
        if not estimates:
            chart.setTitle("잔여 Run을 추정할 만큼 일관된 승온 속도 저하 이력이 없습니다")
    elif temperature:
        line("설정 온도", [(r.run, r.target) for r in history], "#966319", dashed=True)
        line("최고 실측 (3샘플 유지)", [(r.run, r.peak) for r in history], "#126dbc")
        line("도달 기준", [(r.run, r.target - tolerance) for r in history], "#607384", dashed=True)
    else:
        line("실측 승온 속도", [(r.run, r.rate) for r in history], "#126dbc")
        line("필요 속도", [(r.run, r.required) for r in history], "#966319", dashed=True)
        if estimate.remaining is not None:
            # Keep observations readable for far-off extrapolations.
            horizon = min(estimate.remaining, max(4, end - history[0].run + 1))
            end += horizon
            line("추세 연장", [(last.run, last.rate),
                            (end, max(0, last.rate + estimate.slope * horizon))], "#8152a4", dashed=True)
            line("최근 필요 속도", [(last.run, last.required), (end, last.required)], "#966319", dashed=True)
            if horizon == estimate.remaining:
                line("예상 미도달", [(end, max(0, last.rate + estimate.slope * horizon))],
                     "#8152a4", markers=True)
    line("목표 미도달", [(r.run, 0 if remaining_runs else (r.peak if temperature else r.rate)) for r in history
                     if r.reach_minutes is None], "#c63f48", markers=True)
    first = history[0].run
    x.setRange(first if first < end else first - 1, max(first + 1, end))
    x.setTickType(QValueAxis.TicksDynamic)
    x.setTickAnchor(first)
    x.setTickInterval(max(1, (end - first + 6) // 7))
    if not ys:
        y.setRange(0, 1)
        return chart
    padding = max((max(ys) - min(ys)) * 0.1, 1 if temperature or remaining_runs else 0.1)
    lower = min(ys) - padding
    y.setRange(lower if temperature else max(0, lower), max(ys) + padding)
    return chart


@dataclass(frozen=True)
class LocationFinding:
    channel: Channel
    last: Reading
    estimate: Forecast

    @property
    def priority(self):
        return (self.estimate.suspect, self.estimate.status == "반복 미도달 · 수명 종료 의심",
                self.last.reach_minutes is None, self.estimate.count, self.channel)


def location_overview(histories):
    """One physical zone, using the strongest evidence from its most recent eligible run."""
    latest = {}
    for channel, history in histories.items():
        location = channel.tube, channel.zone
        start = history[-1].start
        latest[location] = max(start, latest.get(location, start))
    findings = {}
    for channel, history in histories.items():
        location = channel.tube, channel.zone
        last = history[-1]
        if last.start != latest[location]:
            continue
        candidate = LocationFinding(channel, last, forecast(history))
        if location not in findings or candidate.priority > findings[location].priority:
            findings[location] = candidate
    return sorted(findings.values(), key=lambda f: (not f.estimate.suspect, f.channel.tube, f.channel.zone))


class HeaterLifeDialog(QDialog):
    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.worker = None
        self.histories, self.issues = {}, []
        self.locations = []
        self.location_channels = []
        self.settings = QSettings("DFAM", "LogPlotter")
        self.setWindowTitle("Heater Life · Heater 수명 추이")
        self.resize(1080, 740)
        layout = QVBoxLayout(self)
        source = QHBoxLayout()
        self.folder = PushButton("RecipeProcLog 선택")
        self.folder.clicked.connect(self.choose_folder)
        source.addWidget(self.folder)
        self.path_label = QLabel(str(self.root))
        self.path_label.setWordWrap(True)
        source.addWidget(self.path_label, 1)
        source.addWidget(QLabel("도달 허용오차"))
        self.tolerance = DoubleSpinBox()
        self.tolerance.setRange(0, 50)
        self.tolerance.setValue(self.settings.value("heater/tolerance", 2.0, type=float))
        self.tolerance.setSuffix(" °C")
        source.addWidget(self.tolerance)
        self.reload = PushButton("결과 갱신")
        self.reload.clicked.connect(self.load)
        source.addWidget(self.reload)
        layout.addLayout(source)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        dashboard = QWidget()
        self.pages.addWidget(dashboard)
        overview = QVBoxLayout(dashboard)
        overview.addWidget(SubtitleLabel("Heater 성능 현황"))
        cards = QHBoxLayout()
        self.counts = []
        for title in ("성능 저하 의심 Heater", "분석된 Heater 위치"):
            card = CardWidget()
            card_layout = QVBoxLayout(card)
            card_layout.addWidget(QLabel(title))
            value = TitleLabel("—")
            card_layout.addWidget(value)
            self.counts.append(value)
            cards.addWidget(card)
        overview.addLayout(cards)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("위치별 최근 승온 Run"))
        toolbar.addStretch()
        self.suspects_only = CheckBox("의심 위치만")
        self.suspects_only.toggled.connect(self.show_locations)
        toolbar.addWidget(self.suspects_only)
        self.detail_button = PrimaryPushButton("상세보기")
        self.detail_button.clicked.connect(self.open_location)
        toolbar.addWidget(self.detail_button)
        overview.addLayout(toolbar)
        self.location_table = StepStatisticsDialog._table()
        self.location_table.doubleClicked.connect(self.open_location)
        self.location_table.itemSelectionChanged.connect(
            lambda: self.detail_button.setEnabled(self.location_table.currentRow() >= 0))
        overview.addWidget(self.location_table, 1)
        details = QWidget()
        self.pages.addWidget(details)
        detail_layout = QVBoxLayout(details)
        back = PushButton("‹  위치 현황")
        back.clicked.connect(lambda: self.pages.setCurrentIndex(0))
        detail_layout.addWidget(back, alignment=Qt.AlignLeft)
        selectors = QHBoxLayout()
        self.group, self.channel, self.metric_picker = FluentComboBox(), FluentComboBox(), FluentComboBox()
        self.group.currentIndexChanged.connect(self.select_group)
        self.channel.currentIndexChanged.connect(self.refresh_chart)
        self.metric_picker.addItems(["승온 속도", "설정·실측 온도", "예상 잔여 Run"])
        self.metric_picker.currentIndexChanged.connect(self.refresh_chart)
        for name, box in (("Tube · 레시피", self.group), ("가열 구간 · TC", self.channel), ("그래프", self.metric_picker)):
            selectors.addWidget(QLabel(name))
            selectors.addWidget(box, 1)
        detail_layout.addLayout(selectors)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-weight:600;")
        detail_layout.addWidget(self.summary)
        self.chart_view = QChartView()
        self.chart_view.setRenderHint(QPainter.Antialiasing)
        self.table = StepStatisticsDialog._table()
        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self.chart_view)
        splitter.addWidget(self.table)
        splitter.setSizes([390, 190])
        detail_layout.addWidget(splitter, 1)
        guide = QLabel("실측 속도는 시작 온도에서 목표 허용범위에 3샘플 연속 도달하기까지의 평균입니다. "
                       "미도달 시에는 구간 내 지속된 최고 상승폭을 사용합니다. 필요 속도는 목표까지의 온도차를 "
                       "가열 가능 시간으로 나눈 값입니다. 잔여 Run은 최근 운전 조건이 유지될 때의 추정치입니다.")
        guide.setWordWrap(True)
        detail_layout.addWidget(guide)
        bottom = QHBoxLayout()
        self.status = QLabel()
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.issue_button = PushButton("로그 확인")
        self.issue_button.clicked.connect(self.show_issues)
        bottom.addWidget(self.issue_button)
        layout.addLayout(bottom)
        self.load()

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "RecipeProcLog 폴더", str(self.root))
        if path:
            self.root = Path(path)
            self.path_label.setText(str(self.root))
            self.load()

    def load(self):
        if self.worker:
            return
        self.used_tolerance = self.tolerance.value()
        self.settings.setValue("heater/tolerance", self.used_tolerance)
        self.pages.setCurrentIndex(0)
        self.locations = []
        self.show_locations()
        for label in self.counts:
            label.setText("—")
        self.worker = HeaterScan(self.root, self.used_tolerance)
        self.worker.progress.connect(self.status.setText, Qt.QueuedConnection)
        self.worker.finished.connect(self.loaded, Qt.QueuedConnection)
        for widget in (self.folder, self.reload, self.tolerance):
            widget.setEnabled(False)
        self.histories = {}
        self.group.clear()
        self.channel.clear()
        self.issue_button.hide()
        self.status.setText("RecipeProcLog 확인 중…")
        QThreadPool.globalInstance().start(QRunnable.create(self.worker.run))

    @Slot(object, object, object, str)
    def loaded(self, histories, issues, locations, error):
        self.worker = None
        self.histories, self.issues = histories, issues
        for widget in (self.folder, self.reload, self.tolerance):
            widget.setEnabled(True)
        with QSignalBlocker(self.group):
            for tube, recipe in sorted({(k.tube, k.recipe) for k in histories}):
                self.group.addItem(f"{tube} · {recipe}", (tube, recipe))
        self.locations = locations
        if not error:
            self.counts[0].setText(str(sum(f.estimate.suspect for f in locations)))
            self.counts[1].setText(str(len(locations)))
        self.show_locations()
        self.issue_button.setVisible(bool(issues))
        self.issue_button.setText(f"로그 확인 ({len(issues)})")
        self.status.setText(error or (f"도달 허용오차 {self.used_tolerance:g} °C · {len(histories)}개 분석 계열"
                            if histories else "지속적으로 승온한 Step의 데이터가 없습니다."))

    def show_locations(self):
        locations = [f for f in self.locations if not self.suspects_only.isChecked() or f.estimate.suspect]
        self.location_channels = [f.channel for f in locations]
        rows = [(f.channel.tube, f.channel.zone, f.estimate.status, f.channel.recipe, f.channel.step,
                 f.channel.tc, f.estimate.count, f.last.start) for f in locations]
        StepStatisticsDialog._fill(self.location_table, pd.DataFrame(rows, columns=[
            "장비 / Tube", "Heater 위치", "상태", "레시피", "Step", "근거 TC", "비교 Run", "최근 승온 Run"]))
        if locations:
            self.location_table.selectRow(0)
        self.detail_button.setEnabled(bool(locations))

    def open_location(self):
        row = self.location_table.currentRow()
        if not 0 <= row < len(self.location_channels):
            return
        channel = self.location_channels[row]
        with QSignalBlocker(self.group), QSignalBlocker(self.metric_picker):
            self.group.setCurrentIndex(self.group.findData((channel.tube, channel.recipe)))
            self.metric_picker.setCurrentIndex(0)
        self.select_group(channel)
        self.pages.setCurrentIndex(1)

    def select_group(self, selected=None):
        group = self.group.currentData()
        with QSignalBlocker(self.channel):
            self.channel.clear()
            for k in sorted(self.histories):
                if (k.tube, k.recipe) == group:
                    self.channel.addItem(f"{k.step} ({k.occurrence}) · SP {k.program} · {k.zone} {k.tc}", k)
            if isinstance(selected, Channel):
                self.channel.setCurrentIndex(self.channel.findData(selected))
        self.refresh_chart()

    def refresh_chart(self):
        history = self.histories.get(self.channel.currentData(), [])
        estimate = forecast(history) if history else None
        summary = ""
        if estimate:
            summary = f"{estimate.status}　·　최근 비교 {estimate.count} Run　·　최종 기록 {history[-1].start}"
            if estimate.remaining is not None:
                summary += f"　·　같은 조건에서 약 {estimate.remaining} Run 후 목표 미도달 예상"
        self.summary.setText(summary)
        chart = trend_chart(history, estimate, self.metric_picker.currentText(), self.used_tolerance)
        old = self.chart_view.chart()
        self.chart_view.setChart(chart)
        old.deleteLater()
        rows = [(r.run, r.start, r.initial, r.target, r.peak, r.minutes, r.reach_minutes,
                 r.rate, r.required, "도달" if r.reach_minutes is not None else "미도달", str(r.source))
                for r in reversed(history)]
        StepStatisticsDialog._fill(self.table, pd.DataFrame(rows, columns=[
            "Run", "Run 시작", "시작 °C", "목표 °C", "지속 최고 °C", "가열 구간 (분)", "도달 (분)",
            "실측 °C/min", "필요 °C/min", "결과", "Run 파일"]))

    def show_issues(self):
        box = QMessageBox(QMessageBox.Information, "Heater 로그 확인", self.issues[0], parent=self)
        box.setDetailedText("\n".join(self.issues))
        box.exec()

    def done(self, result):
        if self.worker:
            self.worker.cancelled.set()
        super().done(result)
