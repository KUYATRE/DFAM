"""Coordinate log selection, graph state and commands from the plot workspace."""

from pathlib import Path

import pandas as pd
from PySide6.QtCore import QDateTime, Signal
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QWidget

from app.chart_widgets import chart_colors
from app.history_dialog import HistoryDialog
from app.logging_setup import logger
from app.paths import DEFAULT_PROC_LOG_DIR
from app.plot_area import PlotArea
from app.plot_controls import arrange_graphs, build_plot_controls
from app.plot_dialogs import CompareDialog, XRangeDialog, YColumnsDialog, YScaleDialog
from app.rendering import edit_compare_scale, render_comparison, render_plot
from fluent_ui import FluentComboBox as QComboBox
from gas_usage_dialog import GasUsageDialog
from process_logs import comparison, csv_data, history, plot_data
from process_logs.statistics import load_reference
from reference_comparison import ReferenceComparisonDialog
from step_statistics import StepStatisticsDialog, calculate_step_statistics
from ui_theme import apply_chrome_input_styles

NONE_ITEM = "(None)"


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

        self._history = history.HistoryCache()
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

    def set_sources(self, root: Path, alarm: Path, history_dir: Path, proc: Path):
        self.root_dir, self.alarm_dir = root, alarm
        self.history_dir, self.proc_log_dir = history_dir, proc
        self._history = history.HistoryCache()

    def _get_history_df(self, force: bool = False) -> pd.DataFrame:
        return self._history.get(self.history_dir, force)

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

    def _rebuild_plot_layout(self, force: bool = False):
        cols = self._desired_cols()
        if force or self._last_cols != cols:
            self._last_cols = cols
            arrange_graphs(self.plot_grid_layout, self._areas, cols)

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
            title = "Left Y Scale"
            scale, low, high, log = self.left_scale_mode, self.left_ymin, self.left_ymax, self.left_log
        else:
            title = "Right Y2 Scale"
            scale, low, high, log = self.right_scale_mode, self.right_ymin, self.right_ymax, self.right_log
        dlg = YScaleDialog(title, scale.currentText(), float(low.value()), float(high.value()),
                           log.isChecked(), parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        mode, ymin, ymax, is_log = dlg.values()
        scale.setCurrentText(mode)
        log.setChecked(is_log)
        if mode == "Manual":
            low.setValue(ymin)
            high.setValue(ymax)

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
