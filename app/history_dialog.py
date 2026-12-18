"""Run history widgets and cancellable scan delivery."""

from pathlib import Path
from threading import Event

import pandas as pd
from PySide6.QtCharts import (
    QBarCategoryAxis,
    QBarSeries,
    QBarSet,
    QChart,
    QChartView,
    QPieSeries,
    QStackedBarSeries,
    QValueAxis,
)
from PySide6.QtCore import (
    QAbstractTableModel,
    QDate,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QVBoxLayout,
)
from qfluentwidgets import CheckBox as QCheckBox
from qfluentwidgets import PushButton as QPushButton
from qfluentwidgets import TableView

from app.chart_widgets import MenuSelectButton, StickyTip, chart_colors
from app.logging_setup import logger
from fluent_ui import FluentDateEdit as QDateEdit
from process_logs import history
from ui_theme import apply_chrome_input_styles, apply_shadow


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
            logs = history.scan_history_logs(self.directory, self.start_date, self.end_date,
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
        return history.pie_data(self.filtered_logs(), self.group_by.currentText())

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

    _collapse_recipe_top4 = staticmethod(history.collapse_recipe_top4)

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
        df = self.df_logs
        df = df[df["date_dt"].between(start, end, inclusive="both")].copy()

        if self.abort_only_cb.isChecked() and "is_abort" in df.columns:
            df = df[df["is_abort"] == True].copy()

        return df

    _unique_colors = staticmethod(chart_colors)

    def _make_pivot(self) -> tuple[list[str], list[str], dict[str, list[int]]]:
        if self.df_logs.empty:
            return [], [], {}

        df = self.filtered_logs()
        if df.empty:
            return [], [], {}
        mode = self.group_by.currentText()
        self.chart.setTitle(f"Runs per day (group by: {mode})")
        return history.daily_pivot(df, mode, self.sort_mode.currentText())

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
