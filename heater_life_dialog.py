"""Run-by-run heater temperature and heating-rate trends."""

from pathlib import Path
from threading import Event

import pandas as pd
from PySide6.QtCharts import QChart, QChartView, QLineSeries, QScatterSeries, QValueAxis
from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QSplitter, QVBoxLayout
from qfluentwidgets import DoubleSpinBox, PushButton

from background_work import background_resources
from fluent_ui import FluentComboBox
from heater_life import WINDOW, analyze_folder, forecast
from step_statistics import StepStatisticsDialog


class HeaterScan(QObject):
    progress = Signal(str)
    finished = Signal(object, object, str)

    def __init__(self, root, tolerance):
        super().__init__()
        self.root, self.tolerance = root, tolerance
        self.cancelled = Event()

    def run(self):
        try:
            with background_resources():
                histories, issues = analyze_folder(self.root, self.tolerance, self.cancelled.is_set,
                                                   self.progress.emit)
            error = ""
        except Exception as exc:
            histories, issues, error = {}, [], str(exc)
        if not self.cancelled.is_set():
            self.finished.emit(histories, issues, error)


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


class HeaterLifeDialog(QDialog):
    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.worker = None
        self.histories, self.issues = {}, []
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
        self.tolerance.setValue(2.0)
        self.tolerance.setSuffix(" °C")
        source.addWidget(self.tolerance)
        self.reload = PushButton("분석")
        self.reload.clicked.connect(self.load)
        source.addWidget(self.reload)
        layout.addLayout(source)
        selectors = QHBoxLayout()
        self.group, self.channel, self.metric_picker = FluentComboBox(), FluentComboBox(), FluentComboBox()
        self.group.currentIndexChanged.connect(self.select_group)
        self.channel.currentIndexChanged.connect(self.refresh_chart)
        self.metric_picker.addItems(["승온 속도", "설정·실측 온도", "예상 잔여 Run"])
        self.metric_picker.currentIndexChanged.connect(self.refresh_chart)
        for name, box in (("Tube · 레시피", self.group), ("가열 구간 · TC", self.channel), ("그래프", self.metric_picker)):
            selectors.addWidget(QLabel(name))
            selectors.addWidget(box, 1)
        layout.addLayout(selectors)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-weight:600;")
        layout.addWidget(self.summary)
        self.chart_view = QChartView()
        self.chart_view.setRenderHint(QPainter.Antialiasing)
        self.table = StepStatisticsDialog._table()
        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self.chart_view)
        splitter.addWidget(self.table)
        splitter.setSizes([390, 190])
        layout.addWidget(splitter, 1)
        guide = QLabel("실측 속도는 시작 온도에서 목표 허용범위에 3샘플 연속 도달하기까지의 평균입니다. "
                       "미도달 시에는 구간 내 지속된 최고 상승폭을 사용합니다. 필요 속도는 목표까지의 온도차를 "
                       "가열 가능 시간으로 나눈 값입니다. 잔여 Run은 최근 운전 조건이 유지될 때의 추정치입니다.")
        guide.setWordWrap(True)
        layout.addWidget(guide)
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
        self.worker = HeaterScan(self.root, self.used_tolerance)
        self.worker.progress.connect(self.status.setText, Qt.QueuedConnection)
        self.worker.finished.connect(self.loaded, Qt.QueuedConnection)
        for widget in (self.folder, self.reload, self.tolerance):
            widget.setEnabled(False)
        self.histories = {}
        self.group.clear()
        self.select_group()
        self.issue_button.hide()
        self.status.setText("RecipeProcLog 확인 중…")
        QThreadPool.globalInstance().start(QRunnable.create(self.worker.run))

    @Slot(object, object, str)
    def loaded(self, histories, issues, error):
        self.worker = None
        self.histories, self.issues = histories, issues
        for widget in (self.folder, self.reload, self.tolerance):
            widget.setEnabled(True)
        with QSignalBlocker(self.group):
            for tube, recipe in sorted({(k.tube, k.recipe) for k in histories}):
                self.group.addItem(f"{tube} · {recipe}", (tube, recipe))
        self.select_group()
        self.issue_button.setVisible(bool(issues))
        self.issue_button.setText(f"로그 확인 ({len(issues)})")
        self.status.setText(error or (f"도달 허용오차 {self.used_tolerance:g} °C · {len(histories)}개 분석 계열"
                            if histories else "완료된 Run에서 비교 가능한 승온 데이터가 없습니다."))

    def select_group(self):
        group = self.group.currentData()
        with QSignalBlocker(self.channel):
            self.channel.clear()
            for k in sorted(self.histories):
                if (k.tube, k.recipe) == group:
                    self.channel.addItem(f"{k.step} ({k.occurrence}) · SP {k.program} · {k.zone} {k.tc}", k)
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
