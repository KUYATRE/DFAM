"""Interactive Boat and Abort history in equipment time."""

from collections import defaultdict
from datetime import datetime, time, timedelta
from html import escape
from math import ceil
from pathlib import Path
from threading import Event

from PySide6.QtCore import (
    QAbstractTableModel, QDate, QModelIndex, QObject, QRectF, QRunnable, Qt,
    QSignalBlocker, QThreadPool, Signal, Slot,
)
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QSplitter, QStyledItemDelegate, QTableView, QToolTip, QVBoxLayout,
)
from qfluentwidgets import CheckBox, PushButton, SubtitleLabel

from boat_history import RunIndex, load_boat_history
from fluent_ui import FluentComboBox, FluentDateEdit


COLORS = {"NORMAL": "#3976c9", "REWORK": "#a46509", "OTHER": "#687487"}
ABORT_COLORS = ("#d05051", "#b83239", "#922530", "#741e2a", "#571422")
FIELDS = (
    ("Boat ID", "boat"), ("Tube", "tube"), ("상태", "status"), ("연속 Abort", "streak"),
    ("시작 시각", "start"), ("종료 시각", "end"), ("Recipe", "recipe"), ("Job ID", "job"),
    ("Step", "step"), ("Boat Run Cnt", "count"),
)


class RunsModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.runs = []

    def set_runs(self, runs):
        self.beginResetModel()
        self.runs = runs
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.runs)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(FIELDS)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return FIELDS[section][0]
        return super().headerData(section, orientation, role)

    def data(self, index, role):
        if not index.isValid():
            return None
        run = self.runs[index.row()]
        if role == Qt.ToolTipRole:
            return str(run.source)
        if role == Qt.DisplayRole:
            value = getattr(run, FIELDS[index.column()][1])
            return str(value) if value else "—"
        return None


class TimelineModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.lanes = []
        self.start = datetime.combine(datetime.today(), time.min)
        self.end = self.start + timedelta(days=1)

    def set_runs(self, runs, start, end):
        # Parallel intervals on the same boat need separate, individually selectable bars.
        by_boat = defaultdict(list)
        for index, run in enumerate(runs):
            tracks = by_boat[run.boat]
            for track in tracks:
                if track[-1][1].end <= run.start:
                    break
            else:
                track = []
                tracks.append(track)
            track.append((index, run))
        self.beginResetModel()
        self.start, self.end = start, end
        self.lanes = [(boat, track) for boat in sorted(by_boat, key=lambda b: (len(b), b))
                      for track in by_boat[boat]]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.lanes)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 1

    def headerData(self, section, orientation, role):
        if orientation == Qt.Vertical and role == Qt.DisplayRole:
            return f"  {self.lanes[section][0]}  "
        return super().headerData(section, orientation, role)

    def data(self, index, role):
        return None

    def fraction(self, moment):
        return (moment - self.start) / (self.end - self.start)

    def ticks(self, width):
        hours = (self.end - self.start).total_seconds() / 3600
        minimum = hours / max(1, width // 100)
        step = next((n for n in (1, 2, 3, 6, 12, 24, 48, 96, 168) if n >= minimum),
                    24 * ceil(minimum / 24))
        for hour in range(0, ceil(hours), step):
            value = self.start + timedelta(hours=hour)
            yield hour / hours, value.strftime("%m/%d %H:%M" if step < 24 else "%Y-%m-%d")


class TimeAxis(QHeaderView):
    def paintSection(self, painter, rect, index):
        painter.save()
        painter.fillRect(rect, QColor("#eaf0f7"))
        painter.setPen(QColor("#394d63"))
        for fraction, label in self.model().ticks(rect.width()):
            x = rect.x() + round(fraction * rect.width())
            painter.drawText(x + 4, rect.center().y() + 5, label)
        painter.restore()


class RunBars(QStyledItemDelegate):
    chosen = Signal(int)

    def bars(self, index, rect):
        model = index.model()
        for number, run in model.lanes[index.row()][1]:
            left = max(0, model.fraction(run.start)) * rect.width()
            right = min(1, model.fraction(run.end)) * rect.width()
            yield number, run, QRectF(rect.x() + min(left, rect.width() - 2), rect.y() + 5,
                                      max(2, right - left), rect.height() - 10)

    def paint(self, painter, option, index):
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        painter.fillRect(rect, QColor("#f4f7fb" if index.row() % 2 else "white"))
        painter.setPen(QColor("#dce4ed"))
        for fraction, _ in index.model().ticks(rect.width()):
            x = rect.x() + round(fraction * rect.width())
            painter.drawLine(x, rect.top(), x, rect.bottom())
        painter.setRenderHint(QPainter.Antialiasing)
        for _, run, bar in self.bars(index, rect):
            color = (ABORT_COLORS[max(1, min(run.streak, 5)) - 1] if run.kind == "ABORT"
                     else COLORS[run.kind])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(bar, 2, 2)
            label = f"A{run.streak}" if run.streak > 1 else run.kind[0]
            if bar.width() >= painter.fontMetrics().horizontalAdvance(label) + 4:
                painter.setPen(Qt.white)
                painter.drawText(bar, Qt.AlignCenter, label)
        painter.restore()

    def hit(self, index, rect, point):
        return next(((n, run) for n, run, bar in self.bars(index, rect) if bar.contains(point)), None)

    def helpEvent(self, event, view, option, index):
        hit = self.hit(index, option.rect, event.pos())
        if hit:
            run = hit[1]
            lines = [f"Boat {run.boat} · {run.tube}", f"{run.status} · {run.recipe}",
                     f"{run.start} ~ {run.end}", f"Job {run.job} · Step {run.step}"]
            if run.streak:
                lines.append(f"연속 Abort {run.streak}회")
            QToolTip.showText(event.globalPos(), "<br>".join(map(escape, lines)), view)
            return True
        QToolTip.hideText()
        return False

    def editorEvent(self, event, model, option, index):
        if event.type() == event.Type.MouseButtonRelease and event.button() == Qt.LeftButton:
            hit = self.hit(index, option.rect, event.position())
            if hit:
                self.chosen.emit(hit[0])
                return True
        return super().editorEvent(event, model, option, index)


class BoatScan(QObject):
    completed = Signal(object, object, object)
    preview = Signal(object, object, object)

    def __init__(self, directory, *, preview):
        super().__init__()
        self.directory = directory
        self.show_preview = preview
        self.cancelled = Event()

    def run(self):
        try:
            runs, issues = load_boat_history(self.directory, self.cancelled.is_set,
                                            self.publish_recent if self.show_preview else None)
        except Exception as exc:
            runs, issues = [], [str(exc)]
        if not self.cancelled.is_set():
            self.completed.emit(self.cancelled, RunIndex(runs), issues)

    def publish_recent(self, recent):
        self.preview.emit(self.cancelled, RunIndex(recent), None)


class BoatTimelineDialog(QDialog):
    folderChanged = Signal(str)

    def __init__(self, directory, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Boat 이력 타임라인")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(1150, 760)
        self.directory = directory
        self.index = RunIndex([])
        self.issues = []
        self.scan = None
        self.loaded_directory = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        source = QHBoxLayout()
        source.addWidget(SubtitleLabel("Boat 이력 타임라인", self))
        self.path_label = QLabel()
        self.path_label.setWordWrap(True)
        source.addWidget(self.path_label, 1, Qt.AlignRight | Qt.AlignVCenter)
        browse = PushButton("로그 폴더 선택")
        browse.clicked.connect(self.browse)
        source.addWidget(browse)
        refresh = PushButton("새로고침")
        refresh.clicked.connect(self.reload)
        source.addWidget(refresh)
        layout.addLayout(source)

        filters = QHBoxLayout()
        self.first = FluentDateEdit()
        self.last = FluentDateEdit()
        self.tube = FluentComboBox()
        self.boat = FluentComboBox()
        self.abort_only = CheckBox("Abort만 보기")
        for label, widget in (("기간", self.first), ("~", self.last), ("Tube", self.tube),
                              ("Boat ID", self.boat)):
            filters.addWidget(QLabel(label))
            filters.addWidget(widget)
        filters.addWidget(self.abort_only)
        filters.addStretch()
        layout.addLayout(filters)

        info = QHBoxLayout()
        for days in (1, 2, 7):
            button = PushButton(f"최근 {days}일")
            button.clicked.connect(lambda checked=False, n=days: self.recent_days(n))
            info.addWidget(button)
        self.summary = QLabel()
        info.addWidget(self.summary, 1)
        self.issue_button = PushButton("로그 확인")
        self.issue_button.clicked.connect(self.show_issues)
        info.addWidget(self.issue_button)
        layout.addLayout(info)
        legend = QLabel('  '.join(f'<span style="color:{color}">■</span> {label}'
                                  for label, color in (("Normal", COLORS["NORMAL"]),
                                                       ("Rework", COLORS["REWORK"]),
                                                       ("Abort", ABORT_COLORS[0]),
                                                       ("연속 Abort (A2 이상)", ABORT_COLORS[3]),
                                                       ("기타", COLORS["OTHER"]))))
        layout.addWidget(legend)

        split = QSplitter(Qt.Vertical)
        self.timeline = QTableView()
        self.timeline.setHorizontalHeader(TimeAxis(Qt.Horizontal, self.timeline))
        self.timeline_model = TimelineModel(self.timeline)
        self.timeline.setModel(self.timeline_model)
        self.timeline.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.timeline.verticalHeader().setDefaultSectionSize(30)
        self.timeline.setSelectionMode(QAbstractItemView.NoSelection)
        self.timeline.setShowGrid(False)
        bars = RunBars(self.timeline)
        self.timeline.setItemDelegate(bars)
        split.addWidget(self.timeline)
        self.table = QTableView()
        self.details = RunsModel(self.table)
        self.table.setModel(self.details)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        # Explicit initial widths keep a date change from measuring every visible cell.
        metrics = self.table.fontMetrics()
        for column, example in enumerate(("Boat 000000", "RPCVD01-06", "R_REWORK[99]", "연속 Abort",
                                          "2026-12-31 23:59:59", "2026-12-31 23:59:59", "Recipe Name 0000",
                                          "Job 000000", "09~99", "Boat Run Cnt")):
            self.table.setColumnWidth(column, metrics.horizontalAdvance(example) + 22)
        bars.chosen.connect(self.table.selectRow)
        split.addWidget(self.table)
        split.setSizes([400, 200])
        layout.addWidget(split, 1)
        for signal in (self.first.dateChanged, self.last.dateChanged, self.tube.currentIndexChanged,
                       self.boat.currentIndexChanged, self.abort_only.toggled):
            signal.connect(self.apply_filters)
        self.reload()

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "RecipeDailyHistoryLog 폴더 선택", str(self.directory))
        if path:
            self.directory = Path(path)
            self.folderChanged.emit(path)
            self.reload()

    def reload(self):
        if self.scan:
            self.scan.cancelled.set()
        self.scan = BoatScan(self.directory, preview=self.directory != self.loaded_directory)
        self.preview_dates = None
        self.scan.completed.connect(self.loaded, Qt.QueuedConnection)
        self.scan.preview.connect(self.loaded, Qt.QueuedConnection)
        self.index, self.issues = RunIndex([]), []
        self.apply_filters()
        self.path_label.setText(str(self.directory))
        self.issue_button.hide()
        QThreadPool.globalInstance().start(QRunnable.create(self.scan.run))

    @Slot(object, object, object)
    def loaded(self, token, index, issues):
        if not self.scan or token is not self.scan.cancelled:
            return
        self.index, self.issues = index, issues or []
        keep_filters = self.directory == self.loaded_directory
        for box, values in ((self.tube, index.tubes), (self.boat, index.boats)):
            selected = box.currentText() if keep_filters else None
            with QSignalBlocker(box):
                box.clear()
                box.addItem("전체")
                for value in sorted(values, key=lambda v: (len(v), v)):
                    box.addItem(value)
                if selected in values:
                    box.setCurrentText(selected)
        dates = (self.first.date(), self.last.date())
        if index.runs and (not keep_filters or dates == self.preview_dates):
            self.set_recent_dates(2)
            if issues is None:
                self.preview_dates = (self.first.date(), self.last.date())
        self.loaded_directory = self.directory if index.runs else None
        if issues is not None:
            self.scan = None
        self.issue_button.setVisible(bool(self.issues))
        self.issue_button.setText(f"로그 확인 ({len(self.issues)})")
        self.apply_filters()

    def set_recent_dates(self, days):
        latest = self.index.latest_ends[-1].date()
        last = QDate(latest.year, latest.month, latest.day)
        with QSignalBlocker(self.first), QSignalBlocker(self.last):
            self.first.setDate(last.addDays(1 - days))
            self.last.setDate(last)

    def recent_days(self, days):
        if self.index.runs:
            self.set_recent_dates(days)
            self.apply_filters()

    def show_issues(self):
        box = QMessageBox(QMessageBox.Information, "로그 확인", self.issues[0], parent=self)
        box.setDetailedText("\n".join(self.issues))
        box.exec()

    def apply_filters(self):
        start = datetime.combine(self.first.date().toPython(), time.min)
        end = datetime.combine(self.last.date().toPython() + timedelta(days=1), time.min)
        matches = []
        if start < end:
            tube = self.tube.currentText() if self.tube.currentIndex() > 0 else None
            boat = self.boat.currentText() if self.boat.currentIndex() > 0 else None
            matches = [r for r in self.index.between(start, end)
                       if (not tube or tube == r.tube) and (not boat or boat == r.boat)]
        aborts = sum(r.kind == "ABORT" for r in matches)
        visible = [r for r in matches if r.kind == "ABORT"] if self.abort_only.isChecked() else matches
        self.details.set_runs(visible)
        self.timeline_model.set_runs(visible, start, max(end, start + timedelta(days=1)))
        self.timeline.horizontalHeader().viewport().update()
        if self.scan and not self.index.runs:
            message = "운전 이력을 읽는 중…"
        elif start >= end:
            message = "종료일을 시작일 이후로 선택하세요."
        elif matches:
            message = (f"운전 {len(matches):,}건   ·   Abort {aborts:,}건 ({aborts / len(matches):.1%})"
                       f"   ·   표시 {len(visible):,}건")
        elif self.index.runs:
            message = "선택한 조건에 해당하는 운전 이력이 없습니다."
        else:
            message = "운전 이력이 없습니다. RecipeDailyHistoryLog 폴더를 확인하세요."
        if self.scan and self.index.runs:
            message += "   ·   최근 파일 우선 표시 (전체 이력 확인 중)"
        self.summary.setText(message)

    def done(self, result):
        if self.scan:
            self.scan.cancelled.set()
            self.scan = None
        super().done(result)
