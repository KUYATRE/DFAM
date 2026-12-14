"""Interactive Boat and Abort history in equipment time."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, time, timedelta
from html import escape
from math import ceil
from pathlib import Path
from threading import Event

from PySide6.QtCore import (
    QAbstractTableModel, QDate, QEvent, QModelIndex, QObject, QPointF, QRect, QRectF, QRunnable, QSettings, Qt,
    QSignalBlocker, QThreadPool, Signal, Slot,
)
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QDialogButtonBox, QFormLayout, QMessageBox, QSplitter, QSpinBox, QStyleOptionViewItem, QVBoxLayout,
)
from qfluentwidgets import CheckBox, PushButton, SubtitleLabel, TableItemDelegate, TableView

from boat_history import RunIndex, index_history_filenames, load_boat_history
from fluent_ui import FluentComboBox, FluentDateEdit


COLORS = {"NORMAL": "#3976c9", "REWORK": "#a46509", "OTHER": "#687487"}
ABORT_COLORS = ("#d05051", "#b83239", "#922530", "#741e2a", "#571422")
PHASES = (
    ("Boat 이동", 120, "#8795a5"), ("Main cooling", 900, "#73b9e5"),
    ("Automation cooling", 300, "#43b7a2"), ("Loading", 330, "#ab91d2"),
)
EXCESS_COLOR = "#ed6a17"
TUBE_IDLE_COLOR = "#657f9b"
TIMING_KEY = "boatTimeline/standardSeconds"
FIELDS = (
    ("Boat ID", "boat"), ("Tube", "tube"), ("상태", "status"), ("연속 Abort", "streak"),
    ("시작 시각", "start"), ("종료 시각", "end"), ("Recipe", "recipe"), ("Job ID", "job"),
    ("Step", "step"), ("Boat Run Cnt", "count"),
)


def duration(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}분 {seconds:02d}초"


def standard_times(settings):
    defaults = tuple(seconds for _, seconds, _ in PHASES)
    try:
        values = tuple(int(s) for s in settings.value(TIMING_KEY, "", type=str).split(","))
        if len(values) == len(PHASES) and all(0 <= n <= 59999 for n in values):
            return values
    except ValueError:
        pass
    return defaults


class TimingDialog(QDialog):
    def __init__(self, seconds, parent):
        super().__init__(parent)
        self.setWindowTitle("Boat 표준 시간 설정")
        form = QFormLayout(self)
        self.inputs = []
        for (name, _, _), value in zip(PHASES, seconds):
            row = QHBoxLayout()
            minutes, secs = QSpinBox(), QSpinBox()
            for box, limit, suffix, initial in ((minutes, 999, "분", value // 60),
                                                (secs, 59, "초", value % 60)):
                box.setRange(0, limit)
                box.setSuffix(suffix)
                box.setValue(initial)
                row.addWidget(box)
                box.valueChanged.connect(self.update_total)
            form.addRow(name, row)
            self.inputs.append((minutes, secs))
        self.total = QLabel()
        form.addRow("합계", self.total)
        self.update_total()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self):
        return tuple(60 * m.value() + s.value() for m, s in self.inputs)

    def update_total(self):
        self.total.setText(duration(sum(self.values())))


def gap_segments(gap, seconds):
    """Bound each standard phase by the actual start of the next run."""
    cursor = gap.start
    for (name, _, color), length in zip(PHASES, seconds):
        if cursor >= gap.end:
            return
        stop = cursor + min(timedelta(seconds=length), gap.end - cursor)
        if stop > cursor:
            yield cursor, stop, name, color
        cursor = stop
    if cursor < gap.end:
        yield cursor, gap.end, "표준 초과", EXCESS_COLOR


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

    def set_runs(self, runs, start, end, *, by_tube, gaps, first_runs, reset_after, previous_boat_end, seconds):
        # Parallel intervals on the same boat or tube remain individually selectable.
        groups = defaultdict(list)
        for index, run in enumerate(runs):
            tracks = groups[run.tube if by_tube else run.boat]
            for track in tracks:
                if track[-1][1].end <= run.start:
                    break
            else:
                track = []
                tracks.append(track)
            track.append((index, run))
        for name in gaps:
            if name not in groups:
                groups[name].append([])
        self.beginResetModel()
        self.start, self.end = start, end
        self.by_tube, self.seconds, self.reset_after = by_tube, seconds, reset_after
        self.first_runs = first_runs
        self.previous_boat_end = previous_boat_end
        self.lanes = []
        self.lane_gaps = []
        names = sorted(groups, key=lambda v: (len(v), v))
        if not by_tube:
            latest = {name: max((run.end for track in tracks for _, run in track),
                                default=datetime.min) for name, tracks in groups.items()}
            names.sort(key=latest.get, reverse=True)
        for name in names:
            for i, track in enumerate(groups[name]):
                self.lanes.append((name, track))
                self.lane_gaps.append(gaps.get(name, ()) if i == 0 else ())
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.lanes)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 1

    def headerData(self, section, orientation, role):
        if orientation == Qt.Vertical and role == Qt.DisplayRole:
            return f"  {self.lanes[section][0]}  "
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ""  # TimeAxis draws the tick labels.
        return super().headerData(section, orientation, role)

    def data(self, index, role):
        return None

    def fraction(self, moment):
        return (moment - self.start) / (self.end - self.start)

    def wait_label(self, run):
        if not run.boat:
            return "Boat ID 미기록"
        previous_end = self.previous_boat_end.get(run)
        if previous_end is None:
            value = "이전 Run 기록 없음"
        elif previous_end > run.start:
            value = "산정 불가 (Run 중첩)"
        else:
            value = duration((run.start - previous_end).total_seconds())
        return f"Boat {run.boat} 대기시간　{value}"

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
        super().paintSection(painter, rect, index)
        painter.restore()
        painter.save()
        painter.setPen(QColor("#606060"))
        for fraction, label in self.model().ticks(rect.width()):
            x = rect.x() + round(fraction * rect.width())
            painter.drawText(x + 4, rect.center().y() + 5, label)
        painter.restore()


class RunBars(TableItemDelegate):
    chosen = Signal(int)

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.viewport = view.viewport()
        self.hovered_run = None
        self.hovered_gap = None
        self.hover_rect = QRect()
        self.tip = QLabel(view.window())
        self.tip.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.tip.setTextFormat(Qt.RichText)
        self.tip.setWordWrap(True)
        self.tip.setStyleSheet(
            "QLabel { background-color: rgba(16, 19, 24, 232); color: white;"
            " border: 1px solid rgba(255, 255, 255, 65); border-radius: 8px; padding: 8px 12px; }")
        self.tip.hide()
        view.setMouseTracking(True)
        self.viewport.installEventFilter(self)
        view.model().modelAboutToBeReset.connect(self.clear_hover)
        view.horizontalScrollBar().valueChanged.connect(self.clear_hover)
        view.verticalScrollBar().valueChanged.connect(self.clear_hover)
        view.horizontalHeader().sectionResized.connect(self.clear_hover)

    def visible_times(self, model, rect, viewport):
        span = model.end - model.start
        left = max(0., (viewport.left() - 10 - rect.x()) / max(1, rect.width()))
        right = min(1., (viewport.right() + 10 - rect.x()) / max(1, rect.width()))
        return model.start + span * left, model.start + span * right

    def bars(self, index, rect, times=None):
        model = index.model()
        track = model.lanes[index.row()][1]
        if times:
            first = bisect_left(track, times[0], key=lambda entry: entry[1].end)
            last = bisect_right(track, times[1], lo=first, key=lambda entry: entry[1].start)
            track = track[first:last]
        for number, run in track:
            left = max(0, model.fraction(run.start)) * rect.width()
            right = min(1, model.fraction(run.end)) * rect.width()
            yield number, run, QRectF(rect.x() + min(left, rect.width() - 2), rect.y() + 10,
                                      max(2, right - left), rect.height() - 14)

    @staticmethod
    def gap_rect(model, rect, start, end):
        left = max(0., model.fraction(start))
        right = min(1., model.fraction(end))
        return QRectF(rect.x() + left * rect.width(), rect.center().y() + 1,
                      max(0., right - left) * rect.width(), 5)

    def gap_bars(self, index, rect, times=None):
        model = index.model()
        gaps = model.lane_gaps[index.row()]
        if times:
            first = bisect_left(gaps, times[0], key=lambda gap: gap.end)
            last = bisect_right(gaps, times[1], lo=first, key=lambda gap: gap.start)
            gaps = gaps[first:last]
        for gap in gaps:
            segments = (((gap.start, gap.end, "Tube 유휴", TUBE_IDLE_COLOR),) if model.by_tube
                        else gap_segments(gap, model.seconds))
            for start, end, name, color in segments:
                bar = self.gap_rect(model, rect, start, end)
                if bar.width() > 0:
                    yield gap, name, color, bar

    @staticmethod
    def label(run, by_tube):
        if by_tube:
            return run.boat or "ID 미기록"
        if run.kind == "NORMAL":
            return run.count or "—"
        return f"A{run.streak}" if run.streak > 1 else run.kind[0]

    def paint(self, painter, option, index):
        # Paint the same row background and hover state as the other Fluent tables.
        # The delegate adjusts its option margins; keep the original rectangle for hit testing.
        super().paint(painter, QStyleOptionViewItem(option), index)
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        painter.setPen(QColor("#dce4ed"))
        for fraction, _ in index.model().ticks(rect.width()):
            x = rect.x() + round(fraction * rect.width())
            painter.drawLine(x, rect.top(), x, rect.bottom())
        model = index.model()
        times = self.visible_times(model, rect, option.widget.viewport().rect())
        for gap, _, color, bar in self.gap_bars(index, rect, times):
            if gap is self.hovered_gap:
                painter.fillRect(bar.adjusted(0, -3, 0, 3), QColor("#172c42"))
                bar = bar.adjusted(0, -1, 0, 1)
            painter.fillRect(bar, QColor(color))
        painter.setRenderHint(QPainter.Antialiasing)
        for _, run, bar in self.bars(index, rect, times):
            color = (ABORT_COLORS[max(1, min(run.streak, 5)) - 1] if run.kind == "ABORT"
                     else COLORS[run.kind])
            hovered = run is self.hovered_run
            painter.setPen(QPen(QColor("#172c42"), 2) if hovered else Qt.NoPen)
            painter.setBrush(QColor(color).lighter(115) if hovered else QColor(color))
            painter.drawRoundedRect(bar, 2, 2)
            label = self.label(run, model.by_tube)
            if bar.width() >= painter.fontMetrics().horizontalAdvance(label) + 4:
                painter.setPen(Qt.white)
                painter.drawText(bar, Qt.AlignCenter, label)
            y = bar.top() - 4
            if run in model.first_runs and run.start >= model.start:
                x = max(rect.left() + 6, bar.left())
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#15803d"))
                painter.drawPolygon(QPolygonF([QPointF(x - 6, y - 4), QPointF(x, y), QPointF(x - 6, y + 4)]))
            if run in model.reset_after and run.end <= model.end:
                x = min(bar.right() + 3, rect.right() - 3)
                painter.setPen(QPen(QColor("#cf2039"), 2))
                painter.drawLine(QPointF(x - 3, y - 3), QPointF(x + 3, y + 3))
                painter.drawLine(QPointF(x - 3, y + 3), QPointF(x + 3, y - 3))
        painter.restore()

    def hit(self, index, rect, point):
        times = self.visible_times(index.model(), rect, QRectF(point, point))
        return next((entry for entry in self.bars(index, rect, times) if entry[2].contains(point)), None)

    def clear_hover(self):
        if self.hovered_run is not None or self.hovered_gap is not None:
            self.viewport.update(self.hover_rect)
            self.hovered_run = None
            self.hovered_gap = None
        self.tip.hide()

    def set_hover(self, bar, *, run=None, gap=None):
        if self.hovered_run is run and self.hovered_gap is gap:
            return
        self.clear_hover()
        self.hovered_run, self.hovered_gap = run, gap
        self.hover_rect = bar.toAlignedRect().adjusted(-2, -4, 2, 4)
        self.viewport.update(self.hover_rect)

    def show_tip(self, lines, point):
        text = f"<b>{escape(lines[0])}</b><br>" + "<br>".join(map(escape, lines[1:]))
        panel = self.tip.parentWidget()
        if self.tip.text() != text or not self.tip.isVisible():
            self.tip.setMaximumWidth(min(480, panel.width()))
            self.tip.setText(text)
            self.tip.adjustSize()
        origin = self.viewport.mapTo(panel, point)
        x, y = origin.x() + 14, origin.y() + 16
        if x + self.tip.width() > panel.width():
            x = origin.x() - self.tip.width() - 12
        if y + self.tip.height() > panel.height():
            y = origin.y() - self.tip.height() - 12
        self.tip.move(max(0, x), max(0, y))
        self.tip.show()
        self.tip.raise_()

    def update_hover(self, point):
        index = self.view.indexAt(point)
        if not index.isValid():
            self.clear_hover()
            return
        rect = self.view.visualRect(index)
        hit = self.hit(index, rect, point)
        if hit:
            _, run, bar = hit
            self.set_hover(bar, run=run)
            lines = [f"Boat {run.boat or '미기록'} · {run.tube} · Run count {run.count or '—'}", f"{run.status} · {run.recipe}",
                     f"{run.start} ~ {run.end}", f"Job {run.job} · Step {run.step}", index.model().wait_label(run)]
            if run.streak:
                lines.append(f"연속 Abort {run.streak}회")
            self.show_tip(lines, point)
            return
        model = index.model()
        times = self.visible_times(model, rect, QRect(point, point))
        for gap, phase, _, bar in self.gap_bars(index, rect, times):
            if bar.adjusted(0, -3, 0, 3).contains(point):
                self.set_hover(self.gap_rect(model, rect, gap.start, gap.end), gap=gap)
                elapsed = (gap.end - gap.start).total_seconds()
                if model.by_tube:
                    lines = [f"{gap.following.tube} · Tube 유휴시간 {duration(elapsed)}",
                             f"Boat {gap.previous.boat or '미기록'} → Boat {gap.following.boat or '미기록'}"]
                else:
                    standard = sum(model.seconds)
                    lines = [f"Boat {gap.following.boat} · {phase}",
                             f"표준 {duration(standard)} · 초과 {duration(max(0, elapsed - standard))}"]
                lines.extend([f"{gap.start} ~ {gap.end}", model.wait_label(gap.following)])
                self.show_tip(lines, point)
                return
        self.clear_hover()

    def eventFilter(self, watched, event):
        if watched is self.viewport:
            if event.type() == QEvent.MouseMove:
                self.update_hover(event.position().toPoint())
            elif event.type() in (QEvent.Leave, QEvent.Hide, QEvent.Resize):
                self.clear_hover()
            elif event.type() == QEvent.ToolTip:
                return True
            return False
        return super().eventFilter(watched, event)

    def editorEvent(self, event, model, option, index):
        if event.type() == event.Type.MouseButtonRelease and event.button() == Qt.LeftButton:
            hit = self.hit(index, option.rect, event.position())
            if hit:
                self.chosen.emit(hit[0])
                return True
        return super().editorEvent(event, model, option, index)


class BoatScan(QObject):
    completed = Signal(object, object, object)

    def __init__(self, directory, history_dir, catalog, cache, period, recent_days):
        super().__init__()
        self.directory = directory
        self.history_dir = history_dir
        self.catalog = catalog
        self.cache = cache
        self.period = period
        self.recent_days = recent_days
        self.cancelled = Event()

    def run(self):
        issues = []
        runs = []
        try:
            folders = [self.directory]
            fallback = self.history_dir
            if fallback is None and self.directory.name.casefold() == "recipedailyhistorylog":
                fallback = self.directory.with_name("RecipeHistoryLog")
            if fallback is not None and fallback != self.directory:
                folders.append(fallback)
            for folder in folders:
                if self.cancelled.is_set():
                    return
                self.directory = folder
                if not folder.is_dir():
                    if folder == folders[-1]:
                        issues.append(f"로그 폴더를 찾을 수 없습니다. {folder}")
                    continue
                if folder not in self.catalog:
                    listing = index_history_filenames(folder, self.cancelled.is_set)
                    if self.cancelled.is_set():
                        return
                    self.catalog[folder] = listing
                by_day, undated = self.catalog[folder]
                if undated:
                    issues.append(f"{folder} · 파일명에서 날짜를 확인할 수 없는 CSV {undated}개 제외")
                if self.recent_days and by_day:
                    latest = max(by_day)
                    self.period = latest - timedelta(days=self.recent_days - 1), latest
                    self.recent_days = None
                first, last = self.period
                paths = [p for day, files in by_day.items() if first <= day <= last for p in files]
                runs, errors = load_boat_history(folder, self.cancelled.is_set, paths=paths, cache=self.cache)
                issues.extend(errors)
                if runs:
                    break
        except Exception as exc:
            issues.append(str(exc))
        if not self.cancelled.is_set():
            self.completed.emit(self.cancelled, RunIndex(runs), issues)


class BoatTimelineDialog(QDialog):
    folderChanged = Signal(str)

    def __init__(self, directory, parent=None, *, history_dir=None):
        super().__init__(parent)
        self.setWindowTitle("Boat 이력 타임라인")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(1150, 760)
        self.directory = directory
        self.history_dir = history_dir
        self.file_cache = {}
        self.catalog = {}
        self.period_pending = False
        self.index = RunIndex([])
        self.issues = []
        self.scan = None
        self.loaded_directory = None
        self.settings = QSettings("DFAM", "LogPlotter")
        self.seconds = standard_times(self.settings)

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
        self.first.setDate(QDate.currentDate().addDays(-1))
        self.last.setDate(QDate.currentDate())
        self.tube = FluentComboBox()
        self.boat = FluentComboBox()
        self.abort_only = CheckBox("Abort만 보기")
        for label, widget in (("기간", self.first), ("~", self.last)):
            filters.addWidget(QLabel(label))
            filters.addWidget(widget)
        self.query_button = PushButton("기간 조회")
        self.query_button.setToolTip("파일명 날짜 기준으로 조회합니다. 대기시간과 연속 Abort는 조회한 이력에서 계산합니다.")
        self.query_button.clicked.connect(lambda: self.query_period())
        filters.addWidget(self.query_button)
        for label, widget in (("Tube", self.tube), ("Boat ID", self.boat)):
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
        display = QHBoxLayout()
        self.view_mode = FluentComboBox()
        self.view_mode.addItems(["Boat 기준", "Tube 기준"])
        self.scale = FluentComboBox()
        self.scale.addItems(["자동", "폭 맞춤", "시간당 240 px"])
        for label, widget in (("보기", self.view_mode), ("시간축", self.scale)):
            display.addWidget(QLabel(label))
            display.addWidget(widget)
        display.addStretch()
        self.timing_button = PushButton()
        self.timing_button.clicked.connect(self.edit_timing)
        display.addWidget(self.timing_button)
        layout.addLayout(display)
        legend = QLabel('  '.join(f'<span style="color:{color}">■</span> {label}'
                                  for label, color in (("Normal", COLORS["NORMAL"]),
                                                       ("Rework", COLORS["REWORK"]),
                                                       ("Abort", ABORT_COLORS[0]),
                                                       ("연속 Abort (A2 이상)", ABORT_COLORS[3]),
                                                       ("기타", COLORS["OTHER"]))))
        layout.addWidget(legend)
        self.boat_gap_legend = "　".join(f'<span style="color:{color}">━</span> {name}'
                                       for name, _, color in PHASES) + f'　<span style="color:{EXCESS_COLOR}">━</span> 표준 초과'
        self.gap_legend = QLabel()
        legend.setText(legend.text() + '　<span style="color:#15803d">▶</span> 첫 Run'
                       + '　<span style="color:#cf2039">✕</span> 다음 Run에서 count 초기화')
        layout.addWidget(self.gap_legend)

        split = QSplitter(Qt.Vertical)
        self.timeline = TableView(self)
        self.timeline.setHorizontalHeader(TimeAxis(Qt.Horizontal, self.timeline))
        self.timeline_model = TimelineModel(self.timeline)
        self.timeline.setModel(self.timeline_model)
        self.timeline.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.timeline.setSelectionMode(QAbstractItemView.NoSelection)
        self.timeline.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.timeline.setShowGrid(False)
        bars = RunBars(self.timeline)
        self.timeline.setItemDelegate(bars)
        split.addWidget(self.timeline)
        self.table = TableView()
        self.table.setWordWrap(False)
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
            self.table.setColumnWidth(column, metrics.horizontalAdvance(example) + 40)
        bars.chosen.connect(self.table.selectRow)
        split.addWidget(self.table)
        split.setSizes([400, 200])
        layout.addWidget(split, 1)
        for signal in (self.first.dateChanged, self.last.dateChanged):
            signal.connect(self.period_edited)
        for signal in (self.tube.currentIndexChanged,
                       self.boat.currentIndexChanged, self.abort_only.toggled, self.view_mode.currentIndexChanged):
            signal.connect(self.apply_filters)
        self.scale.currentIndexChanged.connect(self.update_scale)
        self.recent_days(2)

    def edit_timing(self):
        editor = TimingDialog(self.seconds, self)
        if editor.exec() == QDialog.Accepted:
            self.seconds = editor.values()
            self.settings.setValue(TIMING_KEY, ",".join(map(str, self.seconds)))
            self.apply_filters()
        editor.deleteLater()

    def update_scale(self):
        model = self.timeline_model
        pixels = (100 if model.by_tube else 50, 0, 240)[self.scale.currentIndex()]
        hours = (model.end - model.start).total_seconds() / 3600
        self.timeline.horizontalHeader().setMinimumSectionSize(max(16, min(120000, ceil(pixels * hours))))

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "RecipeDailyHistoryLog 또는 RecipeHistoryLog 폴더 선택",
                                                str(self.loaded_directory or self.directory))
        if path:
            self.directory = Path(path)
            self.file_cache = {}
            self.catalog = {}
            self.loaded_directory = None
            self.folderChanged.emit(path)
            self.query_period()

    def reload(self):
        self.catalog = {}
        self.query_period()

    def period_edited(self):
        if self.scan:
            self.scan.cancelled.set()
            self.scan = None
        self.period_pending = True
        self.index, self.issues = RunIndex([]), []
        self.apply_filters()
        self.issue_button.hide()

    def query_period(self, recent_days=None):
        self.period_edited()
        period = self.first.date().toPython(), self.last.date().toPython()
        if recent_days is not None:
            today = datetime.today().date()
            period = today - timedelta(days=recent_days - 1), today
        if recent_days is None and period[0] > period[1]:
            return
        self.period_pending = False
        self.scan = BoatScan(self.directory, self.history_dir, self.catalog, self.file_cache, period, recent_days)
        self.scan.completed.connect(self.loaded, Qt.QueuedConnection)
        self.apply_filters()
        QThreadPool.globalInstance().start(QRunnable.create(self.scan.run))

    @Slot(object, object, object)
    def loaded(self, token, index, issues):
        if not self.scan or token is not self.scan.cancelled:
            return
        self.index, self.issues = index, issues or []
        source = self.scan.directory
        self.path_label.setText(str(source))
        keep_filters = source == self.loaded_directory
        for box, values in ((self.tube, index.tubes), (self.boat, index.boats)):
            selected = box.currentText() if keep_filters else None
            with QSignalBlocker(box):
                box.clear()
                box.addItem("전체")
                for value in sorted(values, key=lambda v: (len(v), v)):
                    box.addItem(value)
                if selected in values:
                    box.setCurrentText(selected)
        with QSignalBlocker(self.first), QSignalBlocker(self.last):
            first, last = self.scan.period
            self.first.setDate(QDate(first))
            self.last.setDate(QDate(last))
        self.loaded_directory = source
        self.scan = None
        self.issue_button.setVisible(bool(self.issues))
        self.issue_button.setText(f"로그 확인 ({len(self.issues)})")
        self.apply_filters()

    def recent_days(self, days):
        self.query_period(recent_days=days)

    def show_issues(self):
        box = QMessageBox(QMessageBox.Information, "로그 확인", self.issues[0], parent=self)
        box.setDetailedText("\n".join(self.issues))
        box.exec()

    def apply_filters(self):
        start = datetime.combine(self.first.date().toPython(), time.min)
        end = datetime.combine(self.last.date().toPython() + timedelta(days=1), time.min)
        matches = []
        by_tube = self.view_mode.currentIndex() == 1
        gaps = defaultdict(list)
        if start < end:
            tube = self.tube.currentText() if self.tube.currentIndex() > 0 else None
            boat = self.boat.currentText() if self.boat.currentIndex() > 0 else None
            matches = [r for r in self.index.between(start, end)
                       if (by_tube or r.boat) and (not tube or tube == r.tube) and (not boat or boat == r.boat)]
            for gap in self.index.gaps_between(start, end, boat, by_tube=by_tube, tube=tube):
                if self.abort_only.isChecked() and (gap.previous.kind != "ABORT" or gap.following.kind != "ABORT"):
                    continue
                gaps[gap.previous.tube if by_tube else gap.previous.boat].append(gap)
        aborts = sum(r.kind == "ABORT" for r in matches)
        visible = [r for r in matches if r.kind == "ABORT"] if self.abort_only.isChecked() else matches
        self.details.set_runs(visible)
        self.timeline_model.set_runs(visible, start, max(end, start + timedelta(days=1)),
                                     by_tube=by_tube, gaps=gaps, reset_after=self.index.reset_after,
                                     first_runs=self.index.first_runs if self.scan is None else (),
                                     previous_boat_end=self.index.previous_boat_end, seconds=self.seconds)
        self.timing_button.setText(f"표준 시간 설정 · {duration(sum(self.seconds))}")
        self.gap_legend.setText(f'<span style="color:{TUBE_IDLE_COLOR}">━</span> Tube 유휴시간'
                                if by_tube else self.boat_gap_legend)
        self.timing_button.setVisible(not by_tube)
        self.update_scale()
        self.timeline.horizontalHeader().viewport().update()
        if self.scan and not self.index.runs:
            message = "운전 이력을 읽는 중…"
        elif start >= end:
            message = "종료일을 시작일 이후로 선택하세요."
        elif self.period_pending:
            message = "선택한 날짜의 로그를 읽으려면 기간 조회를 누르세요."
        elif matches:
            total = len(matches)
            if by_tube and any(r.step_history for r in matches):
                # The two boat tracks in one tube cycle share a single history file.
                cycles = {r.source if r.step_history else r: r.kind for r in matches}
                total = len(cycles)
                aborts = sum(kind == "ABORT" for kind in cycles.values())
            message = (f"운전 {total:,}건   ·   Abort {aborts:,}건 ({aborts / total:.1%})"
                       f"   ·   표시 {len(visible):,}건")
        elif gaps:
            message = "조회 기간에 Run 사이 대기 구간만 있습니다."
        elif self.index.runs:
            message = "선택한 조건에 해당하는 운전 이력이 없습니다."
        else:
            message = "선택한 기간에 운전 이력이 없습니다. RecipeDailyHistoryLog 또는 RecipeHistoryLog 폴더를 확인하세요."
        self.summary.setText(message)

    def done(self, result):
        if self.scan:
            self.scan.cancelled.set()
            self.scan = None
        super().done(result)
