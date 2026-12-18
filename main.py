import sys
from pathlib import Path
from functools import lru_cache
import re
from dataclasses import dataclass
from threading import Event

import pandas as pd
from process_logs import csv_data
from ui_theme import apply_chrome_input_styles, apply_shadow
from step_statistics import calculate_step_statistics, StepStatisticsDialog
from reference_comparison import ReferenceComparisonDialog
from gas_usage_dialog import GasUsageDialog
from latest_tube_logs import LatestTubeDialog, parse_log_filename, tube_folder_number
from boat_history import parse_history_log_filename
from boat_timeline import BoatTimelineDialog
from heater_life_dialog import HeaterLifeDialog
from heater_monitor import HeaterMonitor

from PySide6.QtGui import (
    QIcon, QAction, QPainter, QColor, QPen, QCursor, QBrush, QPainterPath
)
from PySide6.QtCore import (
    Qt, QDir, QDateTime, QPoint, QPointF, QRect, QRectF,
    QMargins, QTimer, QTimeZone, Signal, QSize, QDate, QSortFilterProxyModel,
    QSettings, QAbstractTableModel, QModelIndex, QObject, QRunnable, QThreadPool, Slot
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QSplitter,
    QTreeView, QFileSystemModel, QVBoxLayout, QHBoxLayout,
    QLabel, QComboBox, QPushButton, QStackedWidget,
    QDateTimeEdit, QDoubleSpinBox, QMessageBox, QCheckBox,
    QDialog, QDialogButtonBox, QFormLayout, QListWidget, QListWidgetItem,
    QAbstractItemView, QGridLayout, QRubberBand,
    QSizePolicy, QLineEdit, QFileDialog, QDateEdit, QMenu,
    QGraphicsLineItem, QGraphicsRectItem, QGraphicsEllipseItem,
    QProxyStyle, QStyle,
    QTableWidget, QTableWidgetItem, QHeaderView
)
from PySide6.QtCharts import (
    QChart, QChartView, QLineSeries, QScatterSeries,
    QValueAxis, QDateTimeAxis,
    QBarSeries, QStackedBarSeries, QBarSet, QBarCategoryAxis,
    QPieSeries
)

from qfluentwidgets import (FluentWindow, FluentIcon as FIF, NavigationItemPosition, DotInfoBadge,
    PushButton as QPushButton, PrimaryPushButton, LineEdit as QLineEdit,
    CheckBox as QCheckBox, TableWidget as QTableWidget, TreeView as QTreeView,
    ListWidget as QListWidget, TableView, DateTimeEdit as QDateTimeEdit, DoubleSpinBox as QDoubleSpinBox,
    TitleLabel, CaptionLabel, CardWidget, TransparentToolButton, DropDownToolButton, DropDownPushButton, RoundMenu)
from fluent_ui import FluentLineEdit as QLineEdit
from fluent_ui import (FluentComboBox as QComboBox, FluentDateEdit as QDateEdit,
    APP_VERSION, configure_fluent, app_stylesheet, SettingsPage)

import ctypes
from ctypes import wintypes

from app.logging_setup import logger
from app.chart_widgets import StickyTip, MenuSelectButton, chart_colors
from app.plot_area import PlotArea, TitleBar
from app.chart_view import PowerChartView
from app.plot_dialogs import YScaleDialog, XRangeDialog, RefLineDialog, FilterableList, YColumnsDialog, CompareDialog
from app.rendering import render_plot, edit_compare_scale
from app.plot_controls import build_plot_controls
from process_logs import plot_data

NONE_ITEM = "(None)"
DEFAULT_PROC_LOG_DIR = r"C:\hmi\System\ProcLog"


@dataclass(frozen=True)
class HistoryLogMeta:
    path: Path
    tube: str
    recipe_from_filename: str
    recipe_name: str
    job_id: str
    date_str: str
    time_str: str
    dt: pd.Timestamp | None
    is_abort: bool


class DateRangeDialog(QDialog):
    """History용 날짜 범위 선택 다이얼로그"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Date Range")

        self.date_from = QDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")

        self.date_to = QDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")

        form = QFormLayout()
        form.addRow("From", self.date_from)
        form.addRow("To", self.date_to)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(btns)

        apply_chrome_input_styles(self)

    def set_values(self, d0: QDate, d1: QDate):
        self.date_from.setDate(d0)
        self.date_to.setDate(d1)

    def values(self):
        return self.date_from.date(), self.date_to.date()


class AppSettingsDialog(QDialog):
    def __init__(self, root_dir: str = "", alarm_dir: str = "", history_dir: str = "", parent=None,
                 *, proc_log_dir: str = DEFAULT_PROC_LOG_DIR):
        super().__init__(parent)
        self.setWindowTitle("Log Path Settings")
        self.resize(860, 380)

        self.root_edit = QLineEdit(root_dir)
        self.alarm_edit = QLineEdit(alarm_dir)
        self.history_edit = QLineEdit(history_dir)
        self.proc_log_edit = QLineEdit(proc_log_dir)
        self.proc_log_edit.setPlaceholderText(DEFAULT_PROC_LOG_DIR)
        self.root_edit.setToolTip("RecipeProcLog folder for Process Logs and Heater Life.")
        self.proc_log_edit.setToolTip("ProcLog folder for Gas Usage.")

        self.root_btn = QPushButton("Browse...")
        self.alarm_btn = QPushButton("Browse...")
        self.history_btn = QPushButton("Browse...")
        self.proc_log_btn = QPushButton("Browse...")

        self.root_btn.clicked.connect(lambda: self._pick_dir(self.root_edit))
        self.alarm_btn.clicked.connect(lambda: self._pick_dir(self.alarm_edit))
        self.history_btn.clicked.connect(lambda: self._pick_dir(self.history_edit))
        self.proc_log_btn.clicked.connect(lambda: self._pick_dir(self.proc_log_edit))

        form = QFormLayout()

        row1 = QHBoxLayout()
        row1.addWidget(self.root_edit, 1)
        row1.addWidget(self.root_btn, 0)
        form.addRow("Root dir", row1)

        row2 = QHBoxLayout()
        row2.addWidget(self.alarm_edit, 1)
        row2.addWidget(self.alarm_btn, 0)
        form.addRow("Alarm dir", row2)

        row3 = QHBoxLayout()
        row3.addWidget(self.history_edit, 1)
        row3.addWidget(self.history_btn, 0)
        form.addRow("History dir", row3)

        row4 = QHBoxLayout()
        row4.addWidget(self.proc_log_edit, 1)
        row4.addWidget(self.proc_log_btn, 0)
        form.addRow("ProcLog (Gas Usage)", row4)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(16)
        lay.addWidget(TitleLabel("Log Path Settings", self))
        lay.addLayout(form)
        lay.addWidget(btns)

        apply_chrome_input_styles(self)

    def _pick_dir(self, edit: QLineEdit):
        start = edit.text().strip() or str(Path.cwd())
        path = QFileDialog.getExistingDirectory(self, "Select directory", start)
        if path:
            edit.setText(path)

    def _on_accept(self):
        root_dir = self.root_edit.text().strip()
        alarm_dir = self.alarm_edit.text().strip()
        history_dir = self.history_edit.text().strip()
        proc_log_dir = self.proc_log_edit.text().strip()

        if not root_dir:
            QMessageBox.warning(self, "Settings", "Enter the process log folder (root_dir).")
            return
        if not Path(root_dir).exists():
            QMessageBox.warning(self, "Settings", "The process log folder (root_dir) does not exist.")
            return

        if alarm_dir and not Path(alarm_dir).exists():
            QMessageBox.warning(self, "Settings", "The alarm log folder (alarm_dir) does not exist.")
            return

        if history_dir and not Path(history_dir).exists():
            QMessageBox.warning(self, "Settings", "The run history folder (history_dir) does not exist.")
            return

        if not proc_log_dir:
            QMessageBox.warning(self, "Settings", "Enter the ProcLog folder for Gas Usage.")
            return
        if Path(proc_log_dir).exists() and not Path(proc_log_dir).is_dir():
            QMessageBox.warning(self, "Settings", "Select a folder for the ProcLog path.")
            return

        self.accept()

    def values(self):
        return (
            self.root_edit.text().strip(),
            self.alarm_edit.text().strip(),
            self.history_edit.text().strip(),
            self.proc_log_edit.text().strip(),
        )


def build_app_stylesheet() -> str:
    return app_stylesheet()


def scan_logs(root_dir: Path) -> pd.DataFrame:
    """
    root_dir 하위 모든 csv를 스캔해서 파일명 기반 메타를 DataFrame으로 반환.
    columns: path, tube, recipe, job_id, date, time, dt
    """
    rows = []
    for p in root_dir.rglob("*.csv"):
        meta = parse_log_filename(p)
        if meta is None:
            continue
        rows.append({
            "path": str(meta.path),
            "tube": meta.tube,
            "recipe": meta.recipe,
            "job_id": meta.job_id,
            "date": meta.date_str,
            "time": meta.time_str,
            "dt": meta.dt,
        })

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    df["date_dt"] = pd.to_datetime(df["date"], format="%Y%m%d", errors="coerce")
    df = (
        df.dropna(subset=["date_dt"])
          .sort_values(["date_dt", "tube", "recipe", "job_id"])
          .reset_index(drop=True)
    )
    return df


def extract_history_meta_from_first_row(p: Path) -> dict[str, object]:
    """
    history log CSV 첫 행에서
    'Job ID' ~ 'Recipe Name' 사이(양 끝 포함)의 모든 열을 추출한다.
    """
    try:
        df, _ = csv_data.read_csv_with_fallback(p, nrows=1)
        if df.empty:
            return {}
    except Exception:
        return {}

    df = csv_data.normalize_columns(df)
    cols = list(df.columns)

    norm_map = {c: re.sub(r"[^a-z0-9]", "", str(c).strip().lower()) for c in cols}

    job_idx = None
    recipe_idx = None

    for i, c in enumerate(cols):
        norm = norm_map[c]
        if job_idx is None and norm in ("jobid", "job"):
            job_idx = i
        if recipe_idx is None and norm in ("recipename", "recipe"):
            recipe_idx = i

    if job_idx is None or recipe_idx is None:
        return {}

    if job_idx > recipe_idx:
        job_idx, recipe_idx = recipe_idx, job_idx

    first = df.iloc[0]
    out = {}

    for c in cols[job_idx:recipe_idx + 1]:
        v = first[c]
        if pd.isna(v):
            out[c] = ""
        else:
            out[c] = str(v).strip()

    return out

def scan_history_logs(
    history_dir: Path,
    start_date: pd.Timestamp | None = None,
    end_date: pd.Timestamp | None = None,
    *,
    cancelled: Event | None = None,
) -> pd.DataFrame:
    """
    history_dir 하위 로그를 읽어서 raw/history DataFrame 생성.
    - tube: 상위 폴더명
    - recipe_from_filename: 파일명에서 파싱
    - recipe_name: 파일 내부 첫 행의 'Recipe Name'
    - job_id: 파일 내부 첫 행의 'Job ID'
    - is_abort: 파일명 끝 _AB 여부

    start_date / end_date 가 주어지면
    파일명 날짜(date_str) 기준으로 해당 기간만 스캔한다.
    """
    rows = []

    if not history_dir.exists():
        return pd.DataFrame()

    start_key = pd.Timestamp(start_date).strftime("%Y%m%d") if start_date is not None else None
    end_key = pd.Timestamp(end_date).strftime("%Y%m%d") if end_date is not None else None

    for p in history_dir.rglob("*.csv"):
        if cancelled is not None and cancelled.is_set():
            return pd.DataFrame()
        parsed = parse_history_log_filename(p)
        if parsed is None:
            continue

        recipe_from_filename, date_str, time_str, is_abort = parsed
        tube = p.parent.name.strip()

        if start_key is not None and date_str < start_key:
            continue
        if end_key is not None and date_str > end_key:
            continue

        dt = None
        try:
            fmt = "%Y%m%d%H%M" if len(time_str) == 4 else "%Y%m%d%H%M%S"
            dt = pd.to_datetime(date_str + time_str, format=fmt, errors="coerce")
            if pd.isna(dt):
                dt = None
        except Exception:
            dt = None

        meta_cols = extract_history_meta_from_first_row(p)

        job_id = str(meta_cols.get("Job ID", meta_cols.get("JOB ID", meta_cols.get("job_id", "")))).strip()
        recipe_name = str(
            meta_cols.get(
                "Recipe Name",
                meta_cols.get("RECIPE NAME", meta_cols.get("recipe_name", recipe_from_filename))
            )
        ).strip() or recipe_from_filename

        row = {
            "path": str(p),
            "tube": tube,
            "recipe": recipe_name,
            "recipe_from_filename": recipe_from_filename,
            "job_id": job_id,
            "date": date_str,
            "time": time_str,
            "dt": dt,
            "is_abort": bool(is_abort),
            "abort_flag": 1 if is_abort else 0,
        }
        for column, value in meta_cols.items():
            row.setdefault(column, value)
        rows.append(row)

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    df["date_dt"] = pd.to_datetime(df["date"], format="%Y%m%d", errors="coerce")
    df = (
        df.dropna(subset=["date_dt"])
          .sort_values(["date_dt", "tube", "recipe", "job_id"])
          .reset_index(drop=True)
    )
    return df


class HistoryChartView(QChartView):
    def __init__(self, chart: QChart, parent=None):
        super().__init__(chart, parent)
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setMouseTracking(True)
        self.tip = StickyTip(self, kind="cross")

    def hide_tip(self):
        self.tip.hide_tip()
        self.tip.set_target_hovering(False)

    def leaveEvent(self, e):
        self.hide_tip()
        super().leaveEvent(e)


class HistoryScan(QObject):
    completed = Signal(object, object, str)

    def __init__(self, directory, start, end):
        super().__init__()
        self.directory = directory
        self.start_date = start
        self.end_date = end
        self.cancelled = Event()

    def run(self):
        try:
            if self.cancelled.is_set():
                return
            if not self.directory.is_dir():
                raise OSError(f"History folder is unavailable: {self.directory}")
            logs = scan_history_logs(self.directory, self.start_date, self.end_date,
                                     cancelled=self.cancelled)
            error = ""
        except Exception as exc:
            logger.exception("Run History scan failed")
            logs, error = pd.DataFrame(), str(exc)
        if not self.cancelled.is_set():
            self.completed.emit(self.cancelled, logs, error)


class HistoryTableModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.frame = pd.DataFrame()

    def set_frame(self, frame):
        self.beginResetModel()
        self.frame = frame
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame.columns)

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and index.isValid():
            value = self.frame.iat[index.row(), index.column()]
            return "" if pd.isna(value) else str(value)
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return str(self.frame.columns[section])
        return super().headerData(section, orientation, role)


class HistoryDialog(QDialog):
    """
    날짜별 공정 횟수 표시
    - 최초 오픈 시 최근 7일만 스캔
    - 날짜 범위 변경 시 해당 기간만 다시 스캔
    """
    def __init__(self, history_dir: Path, parent=None):
        super().__init__(parent)

        self.setWindowFlag(Qt.Window, True)
        self.setWindowFlag(Qt.WindowMinMaxButtonsHint, True)
        self.setWindowFlag(Qt.WindowCloseButtonHint, True)

        self.setWindowTitle("History (Runs per day)")
        self.resize(980, 560)

        self.history_dir = Path(history_dir)
        self.df_logs = pd.DataFrame()
        self._scan = None

        self.group_by = MenuSelectButton("Group")
        self.group_by.addItem("Total")
        self.group_by.addItem("tube")
        self.group_by.addItem("recipe")
        self.group_by.setCurrentText("Total")
        self.group_by.selectionChanged.connect(lambda _: self._rebuild_chart())

        self.btn_export = QPushButton("Export raw data (Excel)")
        self.btn_export.setCursor(Qt.PointingHandCursor)

        today = QDate.currentDate()
        default_from = today.addDays(-6)

        self.date_from = QDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_from.setDate(default_from)

        self.date_to = QDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        self.date_to.setDate(today)

        self.btn_date_range = QPushButton("Select date range")
        self.btn_date_range.setCursor(Qt.PointingHandCursor)
        self.btn_date_range.clicked.connect(self._open_date_range_dialog)

        self.sort_mode = MenuSelectButton("Sort")
        self.sort_mode.addItems(["Date asc", "Count desc"])
        self.sort_mode.setCurrentText("Date asc")
        self.sort_mode.selectionChanged.connect(lambda _: self._rebuild_chart())

        self.abort_only_cb = QCheckBox("Abort only")
        self.abort_only_cb.toggled.connect(lambda _: self._rebuild_chart())
        self.abort_only_cb.toggled.connect(self._refresh_raw_table)

        if not self.df_logs.empty and "date_dt" in self.df_logs.columns:
            dmax = pd.to_datetime(self.df_logs["date_dt"].max()).date()
            qmax = QDate(dmax.year, dmax.month, dmax.day)

            self.date_to.setDate(qmax if qmax <= today else today)

            dmin_limit = self.date_to.date().addDays(-6)
            self.date_from.setDate(dmin_limit)
        else:
            self.date_from.setDate(default_from)
            self.date_to.setDate(today)

        # self.date_from.dateChanged.connect(self._rebuild_chart)
        # self.date_to.dateChanged.connect(self._rebuild_chart)

        apply_chrome_input_styles(self)

        top = QHBoxLayout()
        top.addWidget(QLabel("Group by:"), 0)
        top.addWidget(self.group_by, 0)
        top.addSpacing(12)
        top.addWidget(QLabel("Period"), 0)
        top.addWidget(self.btn_date_range, 0)
        top.addStretch(1)
        top.addWidget(self.btn_export, 0)
        top.addSpacing(12)
        top.addWidget(QLabel("Sort"), 0)
        top.addWidget(self.sort_mode, 0)
        top.addSpacing(12)
        top.addWidget(self.abort_only_cb, 0)

        self.chart = QChart()
        self.chart.legend().setVisible(True)
        self.chart.legend().setAlignment(Qt.AlignBottom)
        self.chart.setBackgroundVisible(False)
        self.chart.setPlotAreaBackgroundVisible(False)

        self.view = HistoryChartView(self.chart)
        self.view.setStyleSheet("background:white; border:1px solid #dde3ec; border-radius:16px;")
        apply_shadow(self.view, blur=24, y_offset=4)

        self.pie_chart = QChart()
        self.pie_chart.legend().setVisible(True)
        self.pie_chart.legend().setAlignment(Qt.AlignBottom)
        self.pie_chart.setBackgroundVisible(False)
        self.pie_chart.setPlotAreaBackgroundVisible(False)

        self.pie_view = HistoryChartView(self.pie_chart)
        self.pie_view.setStyleSheet("background:white; border:1px solid #dde3ec; border-radius:16px;")
        apply_shadow(self.pie_view, blur=24, y_offset=4)

        self.raw_table = TableView()
        self.raw_model = HistoryTableModel(self.raw_table)
        self.raw_table.setModel(self.raw_model)
        self.raw_table.setAlternatingRowColors(True)
        self.raw_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.raw_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.raw_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.raw_table.setWordWrap(False)
        self.raw_table.verticalHeader().setVisible(False)
        self.raw_table.horizontalHeader().setStretchLastSection(False)
        self.raw_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.raw_table.horizontalHeader().setResizeContentsPrecision(24)
        charts_row = QHBoxLayout()
        charts_row.setContentsMargins(0, 0, 0, 0)
        charts_row.setSpacing(12)
        charts_row.addWidget(self.view, 3)
        charts_row.addWidget(self.pie_view, 2)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(charts_row, 3)
        lay.addWidget(self.raw_table, 2)

        self._series: QBarSeries | None = None
        self._axis_x: QBarCategoryAxis | None = None
        self._axis_y: QValueAxis | None = None

        self._refresh_date_range_button()
        self.reload_data()

    def _make_pie_data(self) -> tuple[str, dict[str, int]]:
        """
        선택 기간 전체 run을 집계해서 pie chart용 데이터 생성.
        return:
            title_mode: "Total" / "tube" / "recipe" / 기타 group 컬럼명
            counts: {"TUBE01": 12, "TUBE02": 8, ...}
        """
        df = self.filtered_logs().copy()
        if df.empty:
            return "Total", {}

        mode = self.group_by.currentText()

        if mode == "Total":
            gcol = "tube" if "tube" in df.columns else None
            if gcol is None:
                return "Total", {"Total Runs": int(len(df))}
            vc = df[gcol].astype(str).str.strip().replace("", "(blank)").value_counts()
            return "tube", {str(k): int(v) for k, v in vc.items()}

        gcol = mode
        if gcol not in df.columns:
            return mode, {}

        s = df[gcol].astype(str).fillna("").str.strip()
        s = s.replace("", "(blank)")
        vc = s.value_counts(dropna=False)

        return mode, {str(k): int(v) for k, v in vc.items()}

    def _rebuild_pie_chart(self):
        self.pie_chart.removeAllSeries()

        title_mode, counts = self._make_pie_data()

        # recipe일 때만 top4 + Others 처리
        if title_mode == "recipe":
            counts = self._collapse_recipe_top4(counts)

        if not counts:
            self.pie_chart.setTitle("No data for pie chart")
            return

        series = QPieSeries()
        colors = self._unique_colors()
        total = sum(counts.values())

        items = list(counts.items())

        # Total 아닐 때만 bar chart 순서 맞추기
        if title_mode != "Total":
            items.sort(key=lambda x: x[0])  # bar chart와 동일한 key 정렬

        for label, value in items:
            slice_ = series.append(str(label), float(value))
            color = QColor(next(colors))
            slice_.setBrush(QBrush(color))

            pen = QPen(QColor("white"))
            pen.setWidth(1)
            slice_.setPen(pen)

            pct = (value / total * 100.0) if total > 0 else 0.0
            slice_.setLabel(f"{label} ({value}, {pct:.1f}%)")
            slice_.setLabelVisible(True)

        self.pie_chart.addSeries(series)

        # 범례에서는 숫자 제거
        for marker in self.pie_chart.legend().markers(series):
            marker.setLabel(marker.label().split("(")[0].strip())

        abort_tag = " | Abort only" if self.abort_only_cb.isChecked() else ""
        if title_mode == "Total":
            self.pie_chart.setTitle(f"Total runs in selected period{abort_tag}")
        else:
            extra = " (Top 4 + Others)" if title_mode == "recipe" else ""
            self.pie_chart.setTitle(f"Run share by {title_mode}{extra}{abort_tag}")

    def _collapse_recipe_top4(self, counts: dict[str, int]) -> dict[str, int]:
        """
        recipe 기준일 때만 상위 4개를 남기고 나머지는 Others로 합친다.
        """
        items = sorted(counts.items(), key=lambda x: x[1], reverse=True)

        if len(items) <= 4:
            return dict(items)

        top4 = items[:4]
        rest = items[4:]

        out = dict(top4)
        other_sum = sum(v for _, v in rest)
        if other_sum > 0:
            out["Others"] = other_sum

        return out

    def _refresh_raw_table(self):
        df = self.filtered_logs()

        if df.empty:
            self.raw_model.set_frame(pd.DataFrame())
            return

        preferred_front = ["date", "time", "tube", "job_id", "recipe", "recipe_from_filename"]
        preferred_back = ["is_abort", "abort_flag", "path", "dt", "date_dt"]

        cols_front = [c for c in preferred_front if c in df.columns]
        cols_back = [c for c in preferred_back if c in df.columns]
        cols_mid = [c for c in df.columns if c not in cols_front + cols_back]

        cols = cols_front + cols_mid + cols_back
        self.raw_model.set_frame(df.loc[:, cols])
        hdr = self.raw_table.horizontalHeader()
        for i, col_name in enumerate(cols):
            stretch = col_name in ("path", "recipe_from_filename", "recipe")
            hdr.setSectionResizeMode(i, QHeaderView.Stretch if stretch else QHeaderView.ResizeToContents)

    def reload_data(self):
        if self._scan is not None:
            self._scan.cancelled.set()
        start, end = self._selected_date_range()
        self._scan = HistoryScan(self.history_dir, start, end)
        self._scan.completed.connect(self._scan_completed, Qt.QueuedConnection)
        self.df_logs = pd.DataFrame()
        self._refresh_raw_table()
        self._rebuild_chart()
        self.btn_export.setEnabled(False)
        QThreadPool.globalInstance().start(QRunnable.create(self._scan.run))

    @Slot(object, object, str)
    def _scan_completed(self, token, logs, error):
        if self._scan is None or token is not self._scan.cancelled:
            return
        self._scan = None
        self.df_logs = logs
        self._rebuild_group_candidates()
        self._rebuild_chart()
        self._refresh_raw_table()
        self.btn_export.setEnabled(not logs.empty)
        if error:
            self.chart.setTitle("Could not load run history")
            QMessageBox.warning(self, "Run History", error)

    def done(self, result):
        if self._scan is not None:
            self._scan.cancelled.set()
            self._scan = None
        super().done(result)

    def _rebuild_group_candidates(self):
        current = self.group_by.currentText() if hasattr(self, "group_by") else "Total"

        self.group_by.blockSignals(True)
        try:
            self.group_by.clear()
            self.group_by.addItem("Total")
            self.group_by.addItem("tube")
            self.group_by.addItem("recipe")

            if not self.df_logs.empty:
                reserved = {
                    "path", "tube", "recipe", "recipe_from_filename", "job_id",
                    "date", "time", "dt", "date_dt", "is_abort", "abort_flag"
                }

                extra_group_candidates = []
                for c in self.df_logs.columns:
                    if c in reserved:
                        continue
                    s = self.df_logs[c].astype(str).str.strip()
                    if (s != "").any():
                        extra_group_candidates.append(c)

                for c in extra_group_candidates:
                    self.group_by.addItem(c)

            if current and current in self.group_by._items:
                self.group_by.setCurrentText(current)
            else:
                self.group_by.setCurrentText("Total")
        finally:
            self.group_by.blockSignals(False)

    def _refresh_date_range_button(self):
        s = self.date_from.date().toString("yyyy-MM-dd")
        e = self.date_to.date().toString("yyyy-MM-dd")
        self.btn_date_range.setText(f"{s}  ~  {e}")

    def _open_date_range_dialog(self):
        dlg = DateRangeDialog(self)
        dlg.set_values(self.date_from.date(), self.date_to.date())

        if dlg.exec() != QDialog.Accepted:
            return

        d0, d1 = dlg.values()
        if d0 > d1:
            d0, d1 = d1, d0

        self.date_from.setDate(d0)
        self.date_to.setDate(d1)
        self._refresh_date_range_button()
        self.reload_data()

    def _selected_date_range(self) -> tuple[pd.Timestamp, pd.Timestamp]:
        d0 = self.date_from.date()
        d1 = self.date_to.date()

        if d0 > d1:
            d0, d1 = d1, d0

        start = pd.Timestamp(year=d0.year(), month=d0.month(), day=d0.day())
        end = pd.Timestamp(year=d1.year(), month=d1.month(), day=d1.day())
        return start, end

    def filtered_logs(self) -> pd.DataFrame:
        if self.df_logs.empty or "date_dt" not in self.df_logs.columns:
            return self.df_logs

        start, end = self._selected_date_range()
        df = self.df_logs.copy()
        df = df[df["date_dt"].between(start, end, inclusive="both")].copy()

        if self.abort_only_cb.isChecked() and "is_abort" in df.columns:
            df = df[df["is_abort"] == True].copy()

        return df
    _unique_colors = staticmethod(chart_colors)

    def _make_pivot(self) -> tuple[list[str], list[str], dict[str, list[int]]]:
        if self.df_logs.empty:
            return [], [], {}

        df = self.filtered_logs().copy()
        if df.empty:
            return [], [], {}

        df["date_label"] = df["date_dt"].dt.strftime("%Y-%m-%d")

        mode = self.group_by.currentText()
        self.chart.setTitle(f"Runs per day (group by: {mode})")

        if mode == "Total":
            grp = df.groupby("date_label").size().reset_index(name="cnt")
            if self.sort_mode.currentText() == "Count desc":
                grp = grp.sort_values(["cnt", "date_label"], ascending=[False, True])

            dates = grp["date_label"].tolist()
            data = {"Total": grp["cnt"].astype(int).tolist()}
            return dates, ["Total"], data

        gcol = mode
        if gcol not in df.columns:
            return [], [], {}

        df[gcol] = df[gcol].astype(str).fillna("").str.strip()
        df.loc[df[gcol] == "", gcol] = "(blank)"

        pivot = (
            df.pivot_table(
                index="date_label",
                columns=gcol,
                values="path",
                aggfunc="count",
                fill_value=0
            )
            .sort_index()
        )

        if pivot.empty:
            return [], [], {}

        if self.sort_mode.currentText() == "Count desc":
            col_order = pivot.sum(axis=0).sort_values(ascending=False).index.tolist()
            pivot = pivot[col_order]

        dates = pivot.index.tolist()
        groups = list(pivot.columns.astype(str))
        data = {g: pivot[g].astype(int).tolist() for g in groups}
        return dates, groups, data

    def _rebuild_chart(self):
        self.chart.removeAllSeries()
        for ax in list(self.chart.axes()):
            try:
                self.chart.removeAxis(ax)
            except Exception:
                pass

        dates, groups, data = self._make_pivot()
        if not dates:
            self.chart.setTitle("Loading run history…" if self._scan is not None else "No logs found")
            self._rebuild_pie_chart()
            return

        mode = self.group_by.currentText()

        if mode == "Total":
            series = QBarSeries()
        else:
            series = QStackedBarSeries()

        colors = self._unique_colors()

        for g in groups:
            bs = QBarSet(str(g))
            c = QColor(next(colors))
            bs.setBrush(QBrush(c))
            bs.setColor(c)
            bs.append([int(v) for v in data[g]])

            def make_hover_handler(barset: QBarSet):
                def _on_hovered(status: bool, index: int):
                    if not status:
                        self.view.hide_tip()
                        return
                    if index < 0 or index >= len(dates):
                        self.view.hide_tip()
                        return

                    date_label = dates[index]
                    v = float(barset.at(index))
                    cnt = int(v)

                    y_mid = v
                    if isinstance(series, QStackedBarSeries):
                        below = 0.0
                        for bs2 in series.barSets():
                            if bs2 is barset:
                                break
                            below += float(bs2.at(index))
                        y_mid = below + v / 2.0

                    msg = f"{date_label}\n{barset.label()} : {cnt}"

                    try:
                        pos_scene = self.chart.mapToPosition(QPointF(float(index), float(y_mid)), series)
                        pos_view = self.view.mapFromScene(pos_scene.toPoint())
                    except Exception:
                        pos_view = QPoint(self.view.width() // 2, self.view.height() // 2)

                    self.view.tip.set_target_hovering(True)
                    self.view.tip.show_text_at(msg, pos_view, offset=QPoint(16, -10))

                return _on_hovered

            bs.hovered.connect(make_hover_handler(bs))
            series.append(bs)

        axis_x = QBarCategoryAxis()
        axis_x.append([str(d) for d in dates])

        axis_y = QValueAxis()
        axis_y.setLabelFormat("%d")
        axis_y.setTickCount(6)
        axis_y.setMin(0)

        if isinstance(series, QStackedBarSeries) and groups:
            totals = [0] * len(dates)
            for g in groups:
                vals = data.get(g, [])
                for i, v in enumerate(vals):
                    if i < len(totals):
                        totals[i] += int(v)
            maxv = max(totals) if totals else 0
        else:
            maxv = 0
            for g in groups:
                vals = data.get(g, [])
                if vals:
                    maxv = max(maxv, max(vals))

        axis_y.setMax(max(1, int(maxv * 1.15) if maxv > 0 else 1))

        self.chart.addSeries(series)
        self.chart.addAxis(axis_x, Qt.AlignBottom)
        self.chart.addAxis(axis_y, Qt.AlignLeft)
        series.attachAxis(axis_x)
        series.attachAxis(axis_y)

        self._series = series
        self._axis_x = axis_x
        self._axis_y = axis_y

        abort_tag = " | Abort only" if self.abort_only_cb.isChecked() else ""
        self.chart.setTitle(f"Runs per day (group by: {mode}{abort_tag})")
        self._rebuild_pie_chart()


class TreeFilterProxyModel(QSortFilterProxyModel):
    """
    QFileSystemModel용 트리 검색/필터
    - 파일명/경로 기준으로 필터
    - 디렉터리는 하위에 매칭 항목이 있으면 표시
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self._filter_text = ""
        self._utc = QTimeZone.utc()

    def setFilterText(self, text: str):
        text = (text or "").strip().lower()
        if text != self._filter_text:
            self.beginFilterChange()
            self._filter_text = text
            self.endFilterChange(self.Direction.Rows)

    @staticmethod
    @lru_cache(maxsize=8192)
    def _name_key(name):
        parts = tuple(int(part) if part.isdecimal() else part
                      for part in re.split(r"(\d+)", name.casefold()))
        return parts, name

    def lessThan(self, left, right):
        model = self.sourceModel()
        if not isinstance(model, QFileSystemModel):
            return super().lessThan(left, right)

        if (model.isDir(left) or model.isDir(right)) and left.parent() == model.index(model.rootPath()):
            def tube_key(index):
                if model.isDir(index):
                    name = model.fileName(index)
                    number = tube_folder_number(name)
                    if number is not None:
                        return (0, number, self._name_key(name))
                return (1,)

            left_key, right_key = tube_key(left), tube_key(right)
            if left_key != right_key:
                # Qt reverses the comparator for a descending header.
                return left_key > right_key if self.sortOrder() == Qt.DescendingOrder else left_key < right_key

        if left.column() == 3:
            # Sorting by instant avoids a local time conversion for every comparison.
            left_time = model.lastModified(left, self._utc)
            right_time = model.lastModified(right, self._utc)
            if left_time != right_time:
                return left_time < right_time
        elif left.column() != 0:
            return super().lessThan(left, right)

        # Natural filename order also breaks ties between identical timestamps.
        return self._name_key(model.fileName(left)) < self._name_key(model.fileName(right))

    def filterAcceptsRow(self, source_row, source_parent):
        if not self._filter_text:
            return True

        model = self.sourceModel()
        idx = model.index(source_row, 0, source_parent)
        if not idx.isValid():
            return False

        name = str(model.fileName(idx)).lower()
        path = str(model.filePath(idx)).lower()

        if self._filter_text in name or self._filter_text in path:
            return True

        if model.isDir(idx):
            for i in range(model.rowCount(idx)):
                if self.filterAcceptsRow(i, idx):
                    return True

        return False


# =========================================================
# Main Panel
# =========================================================
class CsvPlotPanel(QWidget):
    compareRequested = Signal(object)
    latestCompareRequested = Signal(object)
    historyRequested = Signal(object)
    exportRequested = Signal(object)

    def __init__(self, alarm_dir: Path, history_dir: Path | None = None, parent=None,
                 *, proc_log_dir: str | Path = DEFAULT_PROC_LOG_DIR):
        super().__init__(parent)

        self.root_dir: Path | None = None
        self.proc_log_dir = Path(proc_log_dir).resolve()
        self.history_dir: Path | None = Path(history_dir).resolve() if history_dir else None

        self._history_df_cache: pd.DataFrame | None = None
        self._history_cache_root: Path | None = None
        self._history_cache_history_dir: Path | None = None

        self.alarm_dir = Path(alarm_dir)

        self.df: pd.DataFrame | None = None
        self.csv_path: Path | None = None
        self.x_col: str | None = None
        self.x_is_datetime: bool = False

        self._y_candidates: list[str] = []
        self._step_no_col: str | None = None
        self._step_times: pd.Series | None = None
        self._step_name_col: str | None = None

        self._areas: list[PlotArea] = []
        self._last_cols: int | None = None

        self._min_zoom_span: float = 0.0
        self._full_x_min_dt: QDateTime | None = None
        self._full_x_max_dt: QDateTime | None = None
        self._full_x_min_num: float | None = None
        self._full_x_max_num: float | None = None

        self._mode: str = "single"

        self._compare_active: bool = False
        self._compare_full_xmin: float | None = None
        self._compare_full_xmax: float | None = None

        build_plot_controls(self)

    def show_gas_usage(self):
        dlg = GasUsageDialog(self.proc_log_dir, self)
        apply_chrome_input_styles(dlg)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def show_step_statistics(self):
        if self.df is None or self.csv_path is None:
            return
        try:
            result = calculate_step_statistics(
                self.df, self.df.columns[0], self._step_no_col, self._step_name_col,
            )
        except Exception as exc:
            QMessageBox.information(self, "Step Statistics", str(exc))
            return
        dlg = StepStatisticsDialog(result, self.csv_path, self)
        dlg.compareRequested.connect(lambda: self.show_reference_comparison(result, dlg))
        apply_chrome_input_styles(dlg)
        dlg.exec()

    @staticmethod
    def _load_statistics_for_comparison(path):
        df, _ = CsvPlotPanel.read_csv_with_fallback(path)
        df = csv_data.normalize_columns(df)
        if df.empty:
            raise ValueError('The log contains no data to analyze.')
        step_col = CsvPlotPanel._detect_step_no_column_in_df(df)
        name_col = CsvPlotPanel._detect_step_name_column_in_df(df)
        if step_col is None or step_col == name_col:
            raise ValueError('The reference log has no step number column.')
        return calculate_step_statistics(df, df.columns[0], step_col, name_col)

    def show_reference_comparison(self, target_statistics, parent=None):
        dlg = ReferenceComparisonDialog(target_statistics, self.csv_path,
                                        self._load_statistics_for_comparison, parent or self)
        apply_chrome_input_styles(dlg)
        dlg.exec()

    def request_history_for_area(self, area: PlotArea):
        self.historyRequested.emit(area)

    def request_export_for_area(self, area: PlotArea):
        self.exportRequested.emit(area)

    def request_compare_for_area(self, area: PlotArea):
        self.compareRequested.emit(area)

    def _get_history_df(self, force: bool = False) -> pd.DataFrame:
        hd = self.history_dir
        if hd is None:
            return pd.DataFrame()

        if (
                (not force)
                and self._history_df_cache is not None
                and self._history_cache_history_dir == hd
        ):
            return self._history_df_cache

        dfh = scan_history_logs(hd)
        self._history_df_cache = dfh
        self._history_cache_history_dir = hd
        return dfh

    def show_history_dialog(self, area: PlotArea | None = None):
        if self.history_dir is None:
            QMessageBox.information(self, "History", "history_dir is not set.")
            return

        dlg = HistoryDialog(Path(self.history_dir), parent=self)

        def _export_from_dialog():
            self.export_history_to_excel(dlg.filtered_logs())

        dlg.btn_export.clicked.connect(_export_from_dialog)
        dlg.exec()
        dlg.deleteLater()

    def export_history_to_excel(self, dfh: pd.DataFrame | None = None):
        if dfh is None:
            dfh = self._get_history_df()
        if dfh is None or dfh.empty:
            QMessageBox.information(self, "Export", "No history data to export.")
            return

        default_name = "Process_history_data.xlsx"
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Excel",
            str((self.history_dir or self.root_dir or Path.cwd()) / default_name),
            "Excel Files (*.xlsx)"
        )
        if not save_path:
            return

        df = dfh.copy()
        df["date_label"] = df["date_dt"].dt.strftime("%Y-%m-%d")

        daily_total = (
            df.groupby("date_label")
            .agg(
                runs=("path", "count"),
                abort_runs=("abort_flag", "sum"),
            )
            .reset_index()
            .sort_values("date_label")
        )

        daily_by_tube = (
            df.pivot_table(index="date_label", columns="tube", values="path", aggfunc="count", fill_value=0)
            .reset_index()
        )

        daily_by_recipe = (
            df.pivot_table(index="date_label", columns="recipe", values="path", aggfunc="count", fill_value=0)
            .reset_index()
        )

        abort_by_tube = (
            df.pivot_table(index="date_label", columns="tube", values="abort_flag", aggfunc="sum", fill_value=0)
            .reset_index()
        )

        abort_by_recipe = (
            df.pivot_table(index="date_label", columns="recipe", values="abort_flag", aggfunc="sum", fill_value=0)
            .reset_index()
        )

        try:
            with pd.ExcelWriter(save_path, engine="openpyxl") as w:
                base_front = ["path", "tube", "recipe", "recipe_from_filename"]
                base_back = ["job_id", "date", "time", "dt", "is_abort", "abort_flag"]

                meta_dynamic = [
                    c for c in df.columns
                    if c not in (base_front + base_back + ["date_label", "date_dt"])
                ]

                out_cols = base_front + meta_dynamic + base_back

                for c in out_cols:
                    if c not in df.columns:
                        df[c] = ""

                df[out_cols].to_excel(w, index=False, sheet_name="raw_files")
                daily_total.to_excel(w, index=False, sheet_name="daily_total")
                daily_by_tube.to_excel(w, index=False, sheet_name="daily_by_tube")
                daily_by_recipe.to_excel(w, index=False, sheet_name="daily_by_recipe")
                abort_by_tube.to_excel(w, index=False, sheet_name="abort_by_tube")
                abort_by_recipe.to_excel(w, index=False, sheet_name="abort_by_recipe")
        except Exception as e:
            QMessageBox.critical(self, "Export failed", str(e))
            return

        QMessageBox.information(self, "Export", f"Saved:\n{save_path}")

    @staticmethod
    def _short_compare_label_from_filename(filename: str) -> str:
        stem = Path(filename).stem
        parts = stem.split("_")
        if len(parts) >= 5:
            parts = parts[:-2]
        return "_".join(parts) if parts else stem

    _detect_step_no_column_in_df = staticmethod(csv_data.step_number_column)
    _detect_step_name_column_in_df = staticmethod(csv_data.step_name_column)

    @staticmethod
    def _filter_df_by_step_no(df: pd.DataFrame, step_col: str, step_txt: str) -> pd.DataFrame:
        if not step_txt:
            return df

        s = df[step_col]
        try:
            target = int(step_txt)
            sn = pd.to_numeric(s, errors="coerce")
            m = sn.notna() & (sn.astype("int64") == target)
            return df.loc[m].copy()
        except Exception:
            m = s.astype(str).str.strip() == step_txt
            return df.loc[m].copy()

    def _common_numeric_columns(self, paths: list[Path]) -> list[str]:
        common: set[str] | None = None
        for p in paths:
            try:
                df, _ = CsvPlotPanel.read_csv_with_fallback(p, nrows=200)
                df = self._normalize_columns(df)
            except Exception:
                continue

            cols = []
            for c in df.columns[1:]:
                s = pd.to_numeric(df[c], errors="coerce")
                if s.notna().any():
                    cols.append(c)

            if common is None:
                common = set(cols)
            else:
                common &= set(cols)

        return sorted(common) if common else []

    def compare_files(self, paths: list[Path], target_area: PlotArea | None = None, *, tube_labels=None):
        if not paths:
            return

        self._mode = "compare"

        common_cols = self._common_numeric_columns(paths)
        if not common_cols:
            QMessageBox.information(self, "Compare", "Can't find common numeric columns.")
            return

        dlg = CompareDialog(common_cols, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return

        x_mode, y_cols, step_txt = dlg.values()
        if not y_cols:
            QMessageBox.information(self, "Compare", "Select Y columns to compare.")
            return

        if not self._areas:
            a0 = PlotArea(self)
            self._areas.append(a0)
            self._rebuild_plot_layout(force=True)

        area = target_area if target_area is not None else self._areas[0]
        if area not in self._areas:
            area = self._areas[0]
        area.clear()

        area.compare_x_mode = x_mode

        chart = area.chart
        chart.legend().setVisible(True)

        ax_x = QValueAxis()
        ax_x.setTickCount(6)
        ax_x.setTitleText("Elapsed (s)" if "Elapsed" in x_mode else "Index")
        area.axis_x_num = ax_x
        chart.addAxis(ax_x, Qt.AlignBottom)

        ax_l = QValueAxis()
        ax_l.setTickCount(6)
        area.axis_y_left = ax_l
        chart.addAxis(ax_l, Qt.AlignLeft)

        used_colors = set()
        color_gen = self._unique_color_generator()

        def pick_color():
            while True:
                c = next(color_gen)
                if c not in used_colors:
                    used_colors.add(c)
                    return QColor(c)

        global_xmin, global_xmax = None, None
        global_ymin, global_ymax = None, None

        plotted_files = set()
        step_names: set[str] = set()

        for p in paths:
            try:
                df, _ = CsvPlotPanel.read_csv_with_fallback(p)
                if df.empty:
                    continue
                df = self._normalize_columns(df)
            except Exception:
                continue

            step_col = self._detect_step_no_column_in_df(df)
            step_name_col = self._detect_step_name_column_in_df(df)

            if step_txt:
                if not step_col or step_col not in df.columns:
                    continue
                df = self._filter_df_by_step_no(df, step_col, step_txt)
                if df.empty:
                    continue

                if step_name_col and step_name_col in df.columns:
                    sn_series = df[step_name_col].astype(str).str.strip()
                    sn_series = sn_series[
                        sn_series.notna() & (sn_series != "") & (sn_series.str.lower() != "nan")
                    ]
                    if not sn_series.empty:
                        step_names.add(sn_series.iloc[0])

            x_raw = df[df.columns[0]]
            x_dt = pd.to_datetime(x_raw, errors="coerce")
            is_dt = x_dt.notna().sum() >= int(len(x_raw) * 0.8)

            if "Elapsed" in x_mode:
                if not is_dt:
                    continue
                tmp = df.copy()
                tmp["_xdt"] = x_dt
                tmp = tmp.dropna(subset=["_xdt"])
                if tmp.empty:
                    continue
                tmp = tmp.sort_values("_xdt").reset_index(drop=True)

                t0 = tmp["_xdt"].iloc[0]
                x_vals = (tmp["_xdt"] - t0).dt.total_seconds().astype("float64")
                df_use = tmp
            else:
                df_use = df.copy()
                if is_dt:
                    df_use["_xdt"] = x_dt
                    df_use = df_use.sort_values("_xdt").reset_index(drop=True)
                else:
                    df_use = df_use.reset_index(drop=True)
                x_vals = pd.Series(range(len(df_use)), dtype="float64")

            for yc in y_cols:
                if yc not in df_use.columns:
                    continue
                y_vals = pd.to_numeric(df_use[yc], errors="coerce")

                m = x_vals.notna() & y_vals.notna()
                if m.sum() == 0:
                    continue

                xs = x_vals[m].astype("float64")
                ys = y_vals[m].astype("float64")

                xmin, xmax = float(xs.min()), float(xs.max())
                ymin, ymax = float(ys.min()), float(ys.max())

                global_xmin = xmin if global_xmin is None else min(global_xmin, xmin)
                global_xmax = xmax if global_xmax is None else max(global_xmax, xmax)
                global_ymin = ymin if global_ymin is None else min(global_ymin, ymin)
                global_ymax = ymax if global_ymax is None else max(global_ymax, ymax)

                s = QLineSeries()
                step_tag = f" | Step={step_txt}" if step_txt else ""
                short_name = tube_labels[p] if tube_labels else self._short_compare_label_from_filename(p.name)
                s.setName(f"{short_name}{step_tag} | {yc}")

                pen = s.pen()
                pen.setWidthF(1.6)
                pen.setColor(pick_color())
                s.setPen(pen)

                s.replaceNp(xs.to_numpy(), ys.to_numpy())

                chart.addSeries(s)
                s.attachAxis(ax_x)
                s.attachAxis(ax_l)
                area.left_series.append(s)

                plotted_files.add(p)

        if not plotted_files or global_xmin is None:
            QMessageBox.information(self, "Compare", "No data to compare")
            return

        ax_x.setRange(global_xmin, global_xmax)
        if global_ymin is None or global_ymax is None:
            global_ymin, global_ymax = 0.0, 1.0
        if global_ymin == global_ymax:
            global_ymax = global_ymin + 1.0
        ax_l.setRange(global_ymin, global_ymax)
        ax_l.applyNiceNumbers()

        step_name_tag = ""
        if step_txt and step_names:
            if len(step_names) == 1:
                step_name_tag = f" | {next(iter(step_names))}"
            else:
                step_name_tag = " | (multiple step names)"

        area.titlebar.setText(
            f"COMPARE ({'Δt' if 'Elapsed' in x_mode else 'Index'})"
            + (f" | Step={step_txt}" if step_txt else "")
            + step_name_tag
        )
        self.status.setText(
            f"Compare: plotted {len(plotted_files)}/{len(paths)} files | Step={step_txt or 'ALL'} | Y={', '.join(y_cols)}"
        )
        area.view._layout_bands()

        area.compare_active = True
        area.compare_full_xmin = float(global_xmin)
        area.compare_full_xmax = float(global_xmax)

        self.btn_reset_zoom.setEnabled(True)
        self.btn_add_graph.setEnabled(True)

    def reset_zoom(self):
        any_compare = any(a.compare_active for a in self._areas)
        if any_compare:
            did = False
            for a in self._areas:
                if not a.compare_active:
                    continue
                if a.axis_x_num is None:
                    continue
                if a.compare_full_xmin is None or a.compare_full_xmax is None:
                    continue
                a.axis_x_num.setRange(a.compare_full_xmin, a.compare_full_xmax)
                did = True
            if did:
                self.status.setText("Compare zoom reset completed (full scale)")
            return

        if self.df is None or "_x" not in self.df.columns:
            return

        if self.x_is_datetime:
            if self._full_x_min_dt is None or self._full_x_max_dt is None:
                return
            self.dt_start.setDateTime(self._full_x_min_dt)
            self.dt_end.setDateTime(self._full_x_max_dt)
        else:
            if self._full_x_min_num is None or self._full_x_max_num is None:
                return
            self.num_start.setValue(float(self._full_x_min_num))
            self.num_end.setValue(float(self._full_x_max_num))

        self.status.setText("Zoom reset completed (full scale)")
        self._refresh_x_range_buttons()
        self.plot()

    def _desired_cols(self) -> int:
        n = len(self._areas)
        if n <= 1:
            return 1
        return 1 if self.width() < 1100 else 2

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cols = self._desired_cols()
        if cols != self._last_cols:
            self._rebuild_plot_layout(force=True)

    def _clear_grid_layout(self):
        while self.plot_grid_layout.count():
            item = self.plot_grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                self.plot_grid_layout.removeWidget(w)
                w.setParent(None)

    def _rebuild_plot_layout(self, force: bool = False):
        n = len(self._areas)
        cols = self._desired_cols()

        if not force and self._last_cols == cols:
            return
        self._last_cols = cols

        self._clear_grid_layout()
        if n == 0:
            return

        for r in range(50):
            self.plot_grid_layout.setRowStretch(r, 0)
        for c in range(5):
            self.plot_grid_layout.setColumnStretch(c, 0)

        rows = (n + cols - 1) // cols
        for i, area in enumerate(self._areas):
            r = i // cols
            c = i % cols
            self.plot_grid_layout.addWidget(area.widget, r, c)

        for r in range(rows):
            self.plot_grid_layout.setRowStretch(r, 1)
        for c in range(cols):
            self.plot_grid_layout.setColumnStretch(c, 1)

    def add_graph(self):
        area = PlotArea(self)
        area.left_cols = self._selected_cols(self.y_combos)
        area.right_cols = self._selected_cols(self.y2_combos)
        self._areas.append(area)
        self._rebuild_plot_layout(force=True)
        self.plot()

    def delete_graph(self, area: PlotArea):
        if area not in self._areas:
            return
        if len(self._areas) <= 1:
            QMessageBox.information(self, "Delete aborted", "At least one graph must remain.")
            return
        try:
            area.clear()
        except Exception:
            logger.exception("[UI][Graph] area.clear failed")
        self._areas.remove(area)
        area.widget.setParent(None)
        area.widget.deleteLater()
        self._rebuild_plot_layout(force=True)
        self.plot()

    _normalize_columns = staticmethod(csv_data.normalize_columns)
    read_csv_with_fallback = staticmethod(csv_data.read_csv_with_fallback)

    def _set_combos_items(self, combos, items: list[str]):
        for cb in combos:
            cb.clear()
            cb.addItem(NONE_ITEM)
            cb.addItems(items)
            cb.setCurrentText(NONE_ITEM)

    def _selected_cols(self, combos: list[QComboBox]) -> list[str]:
        cols: list[str] = []
        for cb in combos:
            t = cb.currentText().strip()
            if not t or t == NONE_ITEM:
                continue
            cols.append(t)
        seen = set()
        uniq = []
        for c in cols:
            if c not in seen:
                uniq.append(c)
                seen.add(c)
        return uniq

    def _update_scale_enable_state(self):
        left_manual = (self.left_scale_mode.currentText() == "Manual")
        self.left_ymin.setEnabled(left_manual and self.left_scale_mode.isEnabled())
        self.left_ymax.setEnabled(left_manual and self.left_scale_mode.isEnabled())

        right_manual = (self.right_scale_mode.currentText() == "Manual")
        self.right_ymin.setEnabled(right_manual and self.right_scale_mode.isEnabled())
        self.right_ymax.setEnabled(right_manual and self.right_scale_mode.isEnabled())

    def reset_left_scale(self):
        self.left_scale_mode.setCurrentText("Auto")
        self.left_log.setChecked(False)
        self.left_ymin.setValue(0.0)
        self.left_ymax.setValue(0.0)
        self._update_scale_enable_state()
        self.plot()

    def reset_right_scale(self):
        self.right_scale_mode.setCurrentText("Auto")
        self.right_log.setChecked(False)
        self.right_ymin.setValue(0.0)
        self.right_ymax.setValue(0.0)
        self._update_scale_enable_state()
        self.plot()

    def clear_left(self):
        for cb in self.y_combos:
            cb.setCurrentText(NONE_ITEM)
        self.status.setText("Left(Y) deselect")
        self.plot()

    def clear_right(self):
        for cb in self.y2_combos:
            cb.setCurrentText(NONE_ITEM)
        self.status.setText("Right(Y2) deselect")
        self.plot()

    def _detect_step_columns(self):
        self._step_no_col = None
        self._step_name_col = None
        if self.df is None:
            return

        self._step_no_col = csv_data.step_number_column(self.df)
        self._step_name_col = csv_data.step_name_column(self.df)

    def _step_info_at(self, t: pd.Timestamp) -> tuple[str | None, str | None]:
        return csv_data.step_at(self.df, self._step_times, t, self._step_no_col, self._step_name_col)

    def _step_info_at_x_value(self, x_value: float) -> tuple[str | None, str | None]:
        if not self.x_is_datetime:
            return None, None
        try:
            t = pd.Timestamp.fromtimestamp(float(x_value) / 1000.0)
        except Exception:
            return None, None
        return self._step_info_at(t)

    def load_csv(self, path: str | Path):
        path = Path(path)
        try:
            df = csv_data.load_frame(path)
        except Exception as e:
            QMessageBox.critical(
                self,
                "CSV file load aborted",
                f"Could not open {path.name}.\n\n"
                "Tried UTF-8, UTF-8-SIG, CP949, and EUC-KR.\n\n"
                f"{e}"
            )
            return

        self.csv_path = path
        self.df = df
        self._mode = "single"
        for area in self._areas:
            area.compare_active = False
            area.compare_full_xmin = None
            area.compare_full_xmax = None
        self.title.setText(f"Selected CSV: {path.name}")
        self._detect_step_columns()
        self.btn_step_stats.setEnabled(self._step_no_col is not None)

        axis = csv_data.prepare_axis(df, bool(self._step_no_col or self._step_name_col))
        self._set_axis(axis)
        candidates = (c for c in df.columns if c not in [self.x_col, "_x"])
        self._set_sensor_options(csv_data.numeric_columns(df, candidates))

    def _set_axis(self, axis: csv_data.TimeAxis):
        self.x_col = axis.column
        self.x_is_datetime = axis.is_datetime
        self._step_times = axis.step_times
        self._min_zoom_span = axis.min_zoom_span
        self._full_x_min_dt = self._full_x_max_dt = None
        self._full_x_min_num, self._full_x_max_num = axis.minimum, axis.maximum
        if axis.is_datetime:
            self._setup_x_range_datetime(self.df["_x"])
            self.range_stack.setCurrentWidget(self.dt_widget)
        else:
            self._setup_x_range_numeric(axis.minimum, axis.maximum)
            self.range_stack.setCurrentWidget(self.num_widget)

    def _set_sensor_options(self, y_candidates: list[str]):
        self._y_candidates = y_candidates[:]
        self._set_combos_items(self.y_combos, y_candidates)
        self._set_combos_items(self.y2_combos, y_candidates)

        enabled = len(y_candidates) > 0
        for cb in self.y_combos + self.y2_combos:
            cb.setEnabled(enabled)

        self.plot_btn.setEnabled(enabled)
        self.btn_clear_left.setEnabled(enabled)
        self.btn_clear_right.setEnabled(enabled)

        self.left_scale_mode.setEnabled(enabled)
        self.right_scale_mode.setEnabled(enabled)
        self.left_log.setEnabled(enabled)
        self.right_log.setEnabled(enabled)
        self.btn_reset_left_scale.setEnabled(enabled)
        self.btn_reset_right_scale.setEnabled(enabled)
        self.btn_add_graph.setEnabled(enabled)
        self.btn_reset_zoom.setEnabled(enabled)

        self.left_scale_mode.setCurrentText("Auto")
        self.right_scale_mode.setCurrentText("Auto")
        self._update_scale_enable_state()

        if not enabled:
            self.status.setText("No numeric columns found")
            self._clear_plot_all()
            return

        self.y_combos[0].setCurrentText(y_candidates[0])

        default_left = self._selected_cols(self.y_combos)
        for a in self._areas:
            if not a.left_cols and not a.right_cols:
                a.left_cols = default_left[:]

        self.plot()

    def _setup_x_range_datetime(self, x_dt: pd.Series):
        qmin = QDateTime(x_dt.min().floor("ms").to_pydatetime())
        qmax = QDateTime(x_dt.max().ceil("ms").to_pydatetime())
        self._full_x_min_dt, self._full_x_max_dt = qmin, qmax
        self.dt_start.setDateTimeRange(qmin, qmax)
        self.dt_end.setDateTimeRange(qmin, qmax)
        self.dt_start.setDateTime(qmin)
        self.dt_end.setDateTime(qmax)

        self._refresh_x_range_buttons()

    def _setup_x_range_numeric(self, xmin: float, xmax: float):
        self.num_start.setRange(xmin, xmax)
        self.num_end.setRange(xmin, xmax)
        self.num_start.setValue(xmin)
        self.num_end.setValue(xmax)

        self._refresh_x_range_buttons()

    def _refresh_x_range_buttons(self):
        if self.x_is_datetime:
            s = self.dt_start.dateTime().toString("yyyy-MM-dd HH:mm:ss")
            e = self.dt_end.dateTime().toString("yyyy-MM-dd HH:mm:ss")
            self.btn_dt_range.setText(f"{s}  ~  {e}")
        else:
            s = f"{self.num_start.value():.6g}"
            e = f"{self.num_end.value():.6g}"
            self.btn_num_range.setText(f"{s}  ~  {e}")

    def _clear_plot_all(self):
        for a in self._areas:
            a.clear()

    def _load_alarm_events(self) -> pd.DataFrame | None:
        return plot_data.load_alarm_events(self.alarm_dir, self.df, self.x_is_datetime)

    def _open_y_scale_dialog(self, side: str, area: PlotArea | None = None):
        if area is not None and area.compare_active:
            edit_compare_scale(self, area, side)
            return

        if side == "left":
            dlg = YScaleDialog(
                title="Left Y Scale",
                mode=self.left_scale_mode.currentText(),
                ymin=float(self.left_ymin.value()),
                ymax=float(self.left_ymax.value()),
                is_log=self.left_log.isChecked(),
                parent=self,
            )
        else:
            dlg = YScaleDialog(
                title="Right Y2 Scale",
                mode=self.right_scale_mode.currentText(),
                ymin=float(self.right_ymin.value()),
                ymax=float(self.right_ymax.value()),
                is_log=self.right_log.isChecked(),
                parent=self,
            )

        if dlg.exec() != QDialog.Accepted:
            return

        mode, ymin, ymax, is_log = dlg.values()

        if side == "left":
            self.left_scale_mode.setCurrentText(mode)
            self.left_log.setChecked(is_log)
            if mode == "Manual":
                self.left_ymin.setValue(ymin)
                self.left_ymax.setValue(ymax)
        else:
            self.right_scale_mode.setCurrentText(mode)
            self.right_log.setChecked(is_log)
            if mode == "Manual":
                self.right_ymin.setValue(ymin)
                self.right_ymax.setValue(ymax)

        self._update_scale_enable_state()
        self._refresh_x_range_buttons()
        self.plot()

    def _open_x_range_dialog(self):
        if self.df is None or "_x" not in self.df.columns:
            return

        dlg = XRangeDialog(is_datetime=self.x_is_datetime, parent=self)

        if self.x_is_datetime:
            dlg.set_dt_values(self._full_x_min_dt, self._full_x_max_dt,
                              self.dt_start.dateTime(), self.dt_end.dateTime())
        else:
            x_valid = pd.to_numeric(self.df["_x"], errors="coerce").dropna()
            if x_valid.empty:
                return
            xmin = float(x_valid.min())
            xmax = float(x_valid.max())
            dlg.set_num_values(xmin, xmax, float(self.num_start.value()), float(self.num_end.value()))

        if dlg.exec() != QDialog.Accepted:
            return

        v0, v1 = dlg.values()

        if self.x_is_datetime:
            ms0 = float(v0.toMSecsSinceEpoch())
            ms1 = float(v1.toMSecsSinceEpoch())
            if abs(ms1 - ms0) < max(2000.0, self._min_zoom_span):
                self.status.setText("X Axis minimum span is too small(>2000ms)")
                return
            self.dt_start.setDateTime(v0)
            self.dt_end.setDateTime(v1)
        else:
            x0 = float(v0)
            x1 = float(v1)
            if self._min_zoom_span > 0 and abs(x1 - x0) < self._min_zoom_span:
                self.status.setText("Can't zoom in too much(>2000ms)")
                return
            self.num_start.setValue(x0)
            self.num_end.setValue(x1)

        self.plot()

    def _open_y_columns_dialog(self, side: str, area: PlotArea | None = None):
        items = self._y_candidates[:] if self._y_candidates else []
        if not items:
            return

        if area is not None:
            cur = area.left_cols[:] if side == "left" else area.right_cols[:]
        else:
            cur = self._selected_cols(self.y_combos if side == "left" else self.y2_combos)

        dlg = YColumnsDialog(
            title=f"{side.upper()} Y Columns",
            items=items,
            selected=cur,
            parent=self,
        )
        if dlg.exec() != QDialog.Accepted:
            return

        selected = dlg.selected_items()

        if area is not None:
            if side == "left":
                area.left_cols = selected
            else:
                area.right_cols = selected
        else:
            combos = self.y_combos if side == "left" else self.y2_combos
            for i, cb in enumerate(combos):
                cb.setCurrentText(selected[i] if i < len(selected) else NONE_ITEM)

        self.plot()

    _unique_color_generator = staticmethod(chart_colors)

    def _apply_zoom_from_chart(self, area: PlotArea, xmin: float, xmax: float):
        if xmin > xmax:
            xmin, xmax = xmax, xmin

        if area.compare_active:
            if area.axis_x_num is None:
                return

            min_span = 2.0
            if (xmax - xmin) < min_span:
                self.status.setText("Can't Zoom in more than minimum range (Compare X Axis)")
                return

            area.axis_x_num.setRange(float(xmin), float(xmax))
            self.status.setText("Compare zoom applied")
            return

        if self.x_is_datetime:
            min_span = max(2000.0, self._min_zoom_span)
            if (xmax - xmin) < min_span:
                self.status.setText("Can't Zoom in more than minimum range (X Axis)")
                return
            q0 = QDateTime.fromMSecsSinceEpoch(int(xmin))
            q1 = QDateTime.fromMSecsSinceEpoch(int(xmax))
            self.dt_start.setDateTime(q0)
            self.dt_end.setDateTime(q1)
        else:
            if self._min_zoom_span > 0 and (xmax - xmin) < self._min_zoom_span:
                self.status.setText("Can't Zoom in more than minimum range (X Axis)")
                return
            self.num_start.setValue(float(xmin))
            self.num_end.setValue(float(xmax))

        area.update_reference_lines()
        self.plot()

    @staticmethod
    def _manual_range(mode, low, high) -> tuple[float, float] | None:
        if mode.currentText() == "Manual":
            return float(low.value()), float(high.value())
        return None

    def plot(self):
        if self.df is None or self.csv_path is None:
            return
        df0 = self.df
        if "_x" not in df0.columns:
            self.status.setText("No internal X Axis columns, please load CSV file again")
            return

        if self.x_is_datetime:
            start = pd.Timestamp(self.dt_start.dateTime().toPython())
            end = pd.Timestamp(self.dt_end.dateTime().toPython())
        else:
            start = float(self.num_start.value())
            end = float(self.num_end.value())
            if start > end:
                start, end = end, start

        in_range = df0["_x"].between(start, end, inclusive="both")
        if not in_range.any():
            self.status.setText("No data in selected range (X Axis)")
            self._clear_plot_all()
            return

        columns = {"_x"}
        for area in self._areas:
            if not area.left_cols and not area.right_cols:
                area.left_cols = self._selected_cols(self.y_combos)
                area.right_cols = self._selected_cols(self.y2_combos)
            columns.update(c for c in area.left_cols + area.right_cols if c)

        frame = plot_data.plot_frame(df0, in_range, columns, self.x_is_datetime)
        events = self._load_alarm_events()
        alarms = {}
        if events is not None and not events.empty and self.x_is_datetime:
            events = events[events["_t"].between(start, end, inclusive="both")]
            alarms = plot_data.alarm_details(events, self._step_info_at)
        if self.x_is_datetime:
            start, end = self.dt_start.dateTime(), self.dt_end.dateTime()
        left = self._manual_range(self.left_scale_mode, self.left_ymin, self.left_ymax)
        right = self._manual_range(self.right_scale_mode, self.right_ymin, self.right_ymax)
        for area in self._areas:
            if area.compare_active:
                try:
                    area.view._layout_bands()
                except Exception:
                    logger.debug("Could not update comparison bands", exc_info=True)
                continue
            render_plot(area, self.csv_path.name, frame, start, end, left, right, alarms)

        self.status.setText(
            f"Showing {len(frame)} rows | Graphs: {len(self._areas)} | "
            f"Reset Zoom for full view · Click X axis to set range · Drag X axis to zoom (≥2 s) · Click Y band to set scale"
        )


# =========================================================
# MainWindow
# =========================================================
class MainWindow(FluentWindow):
    def __init__(self, root_dir: str | Path, alarm_dir: str | Path, history_dir: str | Path,
                 proc_log_dir: str | Path = DEFAULT_PROC_LOG_DIR):
        super().__init__()
        self.root_dir = Path(root_dir).resolve()
        self.alarm_dir = Path(alarm_dir).resolve()
        self.history_dir = Path(history_dir).resolve()
        self.proc_log_dir = Path(proc_log_dir).resolve()

        self._load_app_settings()

        self.setWindowTitle(f"Log Plotter {APP_VERSION}")

        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()
        w = int(geo.width() * 0.90)
        h = int(geo.height() * 0.85)
        self.resize(w, h)
        self.move(geo.x() + int(geo.width() * 0.05), geo.y() + int(geo.height() * 0.05))

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        splitter.setHandleWidth(10)

        self.model = QFileSystemModel()
        self.model.setRootPath(str(self.root_dir))
        self.model.setFilter(QDir.AllDirs | QDir.Files | QDir.NoDotAndDotDot)
        self.model.setNameFilters(["*.csv"])
        self.model.setNameFilterDisables(False)

        self.proxy_model = TreeFilterProxyModel(self)
        self.proxy_model.setSourceModel(self.model)

        self.tree_search = QLineEdit()
        self.tree_search.setPlaceholderText("Search files and folders")
        self.tree_search.setClearButtonEnabled(True)
        self.tree_search.textChanged.connect(self.on_tree_search_changed)
        self.tree_search.setStyleSheet(
            "QLineEdit{"
            "background:white;"
            "border:1px solid #d9dee7;"
            "border-radius:12px;"
            "padding:8px 10px;"
            "font-size:12px;"
            "}"
            "QLineEdit:focus{border:1px solid #60a5fa;}"
        )

        self.tree = QTreeView()
        self.tree.setModel(self.proxy_model)
        self.tree.setRootIndex(self.proxy_model.mapFromSource(self.model.index(str(self.root_dir))))
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setStyleSheet(
            "QTreeView{"
            "background:white;"
            "border:1px solid #d9dee7;"
            "padding:6px;"
            "alternate-background-color:#f8fafc;"
            "}"
            "QTreeView::item{padding: 4px 2px;}"
            "QTreeView::item:hover{background: #e6f4f7;}"
            "QTreeView::item:selected{background: #cfe8f0; color: #111827;}"
            "QHeaderView::section{"
            "background:#f8fafc;"
            "border:none;"
            "border-bottom:1px solid #e5e7eb;"
            "padding:8px;"
            "font-weight:600;"
            "color:#6b7280;"
            "}"
        )

        for col in range(self.model.columnCount()):
            if col not in (0, 3):
                self.tree.hideColumn(col)

        self.tree.setAnimated(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(3, Qt.DescendingOrder)
        self.tree.doubleClicked.connect(self.on_tree_double_clicked)
        self.tree.setMinimumWidth(210)
        self.tree.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)

        left_panel = QWidget()
        left_panel.setStyleSheet("background: transparent;")
        left_lay = QVBoxLayout(left_panel)
        left_lay.setContentsMargins(6, 6, 6, 6)
        left_lay.setSpacing(0)

        self.tree_card = CardWidget()
        self.tree_card.setBorderRadius(8)
        self.tree_card.setObjectName("treeCard")
        apply_shadow(self.tree_card, blur=14, y_offset=2)

        tree_card_lay = QVBoxLayout(self.tree_card)
        tree_card_lay.setContentsMargins(10, 10, 10, 10)
        tree_card_lay.setSpacing(0)
        tree_card_lay.addWidget(self.tree_search, 0)
        tree_card_lay.addWidget(self.tree, 1)

        left_lay.addWidget(self.tree_card, 1)
        splitter.addWidget(left_panel)

        self.plot_panel = CsvPlotPanel(
            alarm_dir=self.alarm_dir,
            history_dir=self.history_dir,
            proc_log_dir=self.proc_log_dir,
        )
        self.plot_panel.root_dir = self.root_dir
        self.plot_panel.historyRequested.connect(self.on_history_requested)
        self.plot_panel.exportRequested.connect(self.on_export_requested)
        self.plot_panel.setMinimumWidth(0)
        self.plot_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.plot_panel.latestCompareRequested.connect(self.on_latest_compare_requested)
        self.plot_panel.compareRequested.connect(self.on_compare_requested)
        splitter.addWidget(self.plot_panel)

        splitter.setSizes([260, 900])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 6)
        self.workspace = QWidget()
        self.workspace.setObjectName("logWorkspace")
        page_layout = QVBoxLayout(self.workspace)
        page_layout.setContentsMargins(20, 20, 20, 12)
        page_layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.addWidget(TitleLabel("Process Logs", self.workspace))
        heading.addStretch()
        heading.addWidget(CaptionLabel("PROCESS ANALYTICS", self.workspace))
        page_layout.addLayout(heading)
        page_layout.addWidget(splitter, 1)
        self.addSubInterface(self.workspace, FIF.DOCUMENT, "Process Logs")

        self.gas_page = GasUsageDialog(self.proc_log_dir, self, embedded=True)
        self.gas_page.setObjectName("gasUsageDialog")
        self.addSubInterface(self.gas_page, FIF.IOT, "Gas Usage")
        self.settings_page = SettingsPage(self.open_settings_dialog, self)
        self.settings_page.refresh_paths(self)
        self.addSubInterface(self.settings_page, FIF.SETTING, "Settings", NavigationItemPosition.BOTTOM)
        self.navigationInterface.addItem("history", FIF.HISTORY, "Run History",
                                         onClick=self.plot_panel.show_history_dialog, selectable=False)
        self.navigationInterface.addItem("boatTimeline", FIF.HISTORY, "Boat Timeline",
                                         onClick=self.show_boat_timeline, selectable=False)
        heater_item = self.navigationInterface.addItem("heaterLife", FIF.IOT, "Heater Life",
                                                      onClick=self.show_heater_life, selectable=False)
        self.heater_button = heater_item.itemWidget
        self.heater_badge = DotInfoBadge.error(parent=self.heater_button)
        self.heater_badge.setFixedSize(9, 9)
        badge_layout = QHBoxLayout(self.heater_button)
        badge_layout.setContentsMargins(0, 3, 4, 0)
        badge_layout.addWidget(self.heater_badge, 0, Qt.AlignRight | Qt.AlignTop)
        self.heater_monitor = HeaterMonitor(self)
        self.heater_monitor.alertsChanged.connect(self.set_heater_badge)
        self.set_heater_badge(0, 0)
        self.setMinimumSize(1000, 680)
        self.navigationInterface.setMinimumExpandWidth(850)
        self.navigationInterface.setExpandWidth(188)
        self.navigationInterface.setReturnButtonVisible(False)
        self.navigationInterface.expand(useAni=False)
        self.plot_panel.btn_gas_usage.clicked.disconnect()
        self.plot_panel.btn_gas_usage.clicked.connect(lambda: self.switchTo(self.gas_page))
        self.plot_panel.btn_gas_usage.hide()
        self.plot_panel.btn_history.hide()
        if QApplication.platformName() == "offscreen":
            self.setMicaEffectEnabled(False)
        apply_chrome_input_styles(self)


    def set_heater_badge(self, suspected, held):
        self.heater_badge.setVisible(bool(suspected or held))
        text = f"Heater Life · 이상 의심 {suspected}개 · 판정 보류 {held}개" if suspected or held else "Heater Life"
        self.heater_button.setToolTip(text)
        self.heater_button.setAccessibleDescription(text)

    def show_heater_life(self):
        dialog = HeaterLifeDialog(self.root_dir, self)
        dialog.exec()
        dialog.deleteLater()

    def show_boat_timeline(self):
        settings = QSettings("DFAM", "LogPlotter")
        daily = "RecipeDailyHistoryLog"
        default = self.history_dir.parent / daily
        if not default.is_dir() and not self.history_dir.is_dir() and (Path.cwd() / daily).is_dir():
            default = Path.cwd() / daily
        directory = Path(settings.value("paths/boat_history_dir", str(default), type=str))
        dialog = BoatTimelineDialog(directory, self, history_dir=self.history_dir)
        dialog.folderChanged.connect(lambda path: settings.setValue("paths/boat_history_dir", path))
        dialog.exec()
        dialog.deleteLater()

    def _load_app_settings(self):
        settings = QSettings("DFAM", "LogPlotter")

        root_dir = settings.value("paths/root_dir", str(self.root_dir), type=str)
        alarm_dir = settings.value("paths/alarm_dir", str(self.alarm_dir), type=str)
        history_dir = settings.value("paths/history_dir", str(self.history_dir), type=str)
        proc_log_dir = settings.value("paths/proc_log_dir", str(self.proc_log_dir), type=str).strip()

        if root_dir and Path(root_dir).exists():
            self.root_dir = Path(root_dir).resolve()

        if alarm_dir and Path(alarm_dir).exists():
            self.alarm_dir = Path(alarm_dir).resolve()

        if history_dir and Path(history_dir).exists():
            self.history_dir = Path(history_dir).resolve()

        # Keep the user's gas source even while its drive/folder is unavailable.
        # Never silently substitute the recipe log folder for gas accounting.
        if proc_log_dir:
            self.proc_log_dir = Path(proc_log_dir).resolve()

    def _save_app_settings(self):
        settings = QSettings("DFAM", "LogPlotter")
        settings.setValue("paths/root_dir", str(self.root_dir))
        settings.setValue("paths/alarm_dir", str(self.alarm_dir))
        settings.setValue("paths/history_dir", str(self.history_dir))
        settings.setValue("paths/proc_log_dir", str(self.proc_log_dir))
        settings.sync()

    def reload_tree_root(self):
        self.model.setRootPath(str(self.root_dir))
        src_root = self.model.index(str(self.root_dir))
        proxy_root = self.proxy_model.mapFromSource(src_root) if hasattr(self, "proxy_model") else src_root

        if hasattr(self, "proxy_model"):
            self.tree.setModel(self.proxy_model)
            self.tree.setRootIndex(proxy_root)
        else:
            self.tree.setModel(self.model)
            self.tree.setRootIndex(src_root)

        self.tree.collapseAll()
        self.plot_panel.root_dir = self.root_dir
        self.plot_panel.alarm_dir = self.alarm_dir
        self.plot_panel.history_dir = self.history_dir
        self.plot_panel.proc_log_dir = self.proc_log_dir

        if hasattr(self, "gas_page"):
            self.gas_page.root_edit.setText(str(self.proc_log_dir))
            self.settings_page.refresh_paths(self)
        self.plot_panel._history_df_cache = None
        self.plot_panel._history_cache_root = None
        self.plot_panel._history_cache_history_dir = None
        self.heater_monitor.set_sources(self.root_dir, self.history_dir)

    def open_settings_dialog(self):
        if self.gas_page.worker is not None:
            QMessageBox.information(self, "Calculation in Progress", "Wait for the gas usage calculation to finish or cancel it before changing log paths.")
            return
        dlg = AppSettingsDialog(
            root_dir=str(self.root_dir),
            alarm_dir=str(self.alarm_dir),
            history_dir=str(self.history_dir),
            proc_log_dir=str(self.proc_log_dir),
            parent=self,
        )
        if dlg.exec() != QDialog.Accepted:
            return

        root_dir, alarm_dir, history_dir, proc_log_dir = dlg.values()

        self.root_dir = Path(root_dir).resolve()
        self.alarm_dir = Path(alarm_dir).resolve() if alarm_dir else Path(".").resolve()
        self.history_dir = Path(history_dir).resolve() if history_dir else Path(".").resolve()
        self.proc_log_dir = Path(proc_log_dir).resolve()

        self._save_app_settings()
        self.reload_tree_root()

    def _install_system_menu(self):
        # Settings now has a permanent navigation entry.
        pass

    def closeEvent(self, event):
        if hasattr(self, "gas_page") and self.gas_page.worker is not None:
            self.gas_page.cancel_calculation()
            event.ignore()
            QTimer.singleShot(100, self.close)
            return
        self.heater_monitor.stop()
        super().closeEvent(event)

    def on_tree_search_changed(self, text: str):
        self.proxy_model.setFilterText(text)
        if text.strip():
            self.tree.expandAll()
        else:
            self.tree.collapseAll()
            self.tree.setRootIndex(self.proxy_model.mapFromSource(self.model.index(str(self.root_dir))))

    def on_history_requested(self, area):
        self.plot_panel.show_history_dialog(area)

    def on_export_requested(self, area):
        self.plot_panel.export_history_to_excel()

    def on_compare_requested(self, area):
        idxs = self.tree.selectionModel().selectedRows()
        paths = []
        for idx in idxs:
            src_idx = self.proxy_model.mapToSource(idx)
            p = Path(self.model.filePath(src_idx))
            if p.is_file() and p.suffix.lower() == ".csv":
                paths.append(p)

        if paths:
            self.plot_panel.compare_files(paths, target_area=area)
        else:
            QMessageBox.information(self, "Compare", "Please select CSV files from tree view.")

    def on_latest_compare_requested(self, area):
        dialog = LatestTubeDialog(self.root_dir, self,
                                  excluded=(self.history_dir, self.alarm_dir, self.proc_log_dir))
        try:
            if dialog.exec() == QDialog.Accepted:
                labels = dialog.selected_runs()
                self.plot_panel.compare_files(list(labels), target_area=area, tube_labels=labels)
        finally:
            dialog.deleteLater()

    def on_tree_double_clicked(self, index):
        src_index = self.proxy_model.mapToSource(index)
        path = Path(self.model.filePath(src_index))

        if path.is_dir():
            if self.tree.isExpanded(index):
                self.tree.collapse(index)
            else:
                self.tree.expand(index)
            return

        self.plot_panel.load_csv(path)


def resource_path(rel: str) -> str:
    if hasattr(sys, "_MEIPASS"):
        return str(Path(sys._MEIPASS) / rel)
    return str(Path(__file__).resolve().parent / rel)


def set_appusermodel_id(app_id: str):
    if sys.platform.startswith("win"):
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)


def main():
    logger.info("[APP] starting")

    set_appusermodel_id("com.dfam.logplotter")

    icon_path = resource_path("icons/LP_icon_big.ico")

    app = QApplication(sys.argv)
    configure_fluent(app)
    app.setWindowIcon(QIcon(icon_path))
    app.setStyleSheet(build_app_stylesheet())

    # root_dir = r"D:\01. 업무자료\01. PROJECT\00. 개인PJT\02. 공정로그 및 알람 분석\02. 테스트로그"
    root_dir = r"C:\hmi\System\RecipeProcLog"
    # alarm_dir = r"D:\01. 업무자료\01. PROJECT\00. 개인PJT\02. 공정로그 및 알람 분석\02. 테스트로그\AlarmHistoryLog"
    alarm_dir = r"C:\hmi\System\AlarmHistoryLog"
    # history_dir = r"D:\01. 업무자료\01. PROJECT\00. 개인PJT\02. 공정로그 및 알람 분석\02. 테스트로그\RecipeHistoryLog"
    history_dir = r"C:\hmi\System\RecipeHistoryLog"
    proc_log_dir = DEFAULT_PROC_LOG_DIR

    win = MainWindow(
        root_dir=root_dir,
        alarm_dir=alarm_dir,
        history_dir=history_dir,
        proc_log_dir=proc_log_dir,
    )
    win.setWindowIcon(QIcon(icon_path))
    win.show()

    win.setWindowIcon(QIcon(icon_path))

    rc = app.exec()
    logger.info(f"[APP] exit code={rc}")
    sys.exit(rc)


if __name__ == "__main__":
    main()
