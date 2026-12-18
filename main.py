import sys
from pathlib import Path
from functools import lru_cache
import re
from dataclasses import dataclass
from threading import Event

import pandas as pd
from process_logs import csv_data, comparison
from process_logs.statistics import load_reference
from process_logs.discovery import scan_logs
from app.rendering import render_comparison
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


from app.history_dialog import DateRangeDialog, HistoryChartView, HistoryDialog, HistoryScan, HistoryTableModel
from process_logs import history
from process_logs.history import HistoryLogMeta, extract_history_meta_from_first_row, scan_history_logs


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

    _load_statistics_for_comparison = staticmethod(load_reference)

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

        tables = history.export_tables(dfh)
        try:
            history.write_excel(tables, save_path)
        except Exception as e:
            QMessageBox.critical(self, "Export failed", str(e))
            return

        QMessageBox.information(self, "Export", f"Saved:\n{save_path}")

    _short_compare_label_from_filename = staticmethod(comparison.short_label)
    _detect_step_no_column_in_df = staticmethod(csv_data.step_number_column)
    _detect_step_name_column_in_df = staticmethod(csv_data.step_name_column)
    _filter_df_by_step_no = staticmethod(comparison.filter_step)
    _common_numeric_columns = staticmethod(comparison.common_numeric_columns)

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

        count = render_comparison(area, paths, x_mode, y_cols, step_txt, tube_labels)
        if not count:
            QMessageBox.information(self, "Compare", "No data to compare")
            return
        self.status.setText(
            f"Compare: plotted {count}/{len(paths)} files | Step={step_txt or 'ALL'} | Y={', '.join(y_cols)}"
        )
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
