"""State, series ownership and annotations for a single graph."""

from PySide6.QtCharts import (
    QChart,
    QDateTimeAxis,
    QLineSeries,
    QScatterSeries,
    QValueAxis,
)
from PySide6.QtCore import QDateTime, QMargins, QPoint, QPointF, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    CardWidget,
    DropDownToolButton,
    RoundMenu,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from app.chart_view import PowerChartView
from ui_theme import apply_shadow


class TitleBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 6)
        lay.setSpacing(8)

        self.lbl = QLabel("—")
        self.lbl.setStyleSheet("font-weight:700; font-size:13px; color:#111827;")
        self.lbl.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)

        hint = QLabel("X: click=range / drag=zoom · Y band=scale")
        hint.setStyleSheet("color:#9ca3af; font-size:11px;")
        hint.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        lay.addWidget(self.lbl, 1)
        lay.addWidget(hint, 0)

    def setText(self, t: str):
        self.lbl.setText(t)


class PlotArea:
    def __init__(self, parent_panel):
        self.parent_panel = parent_panel

        self.chart = QChart()
        self.chart.legend().setAlignment(Qt.AlignBottom)
        self.chart.legend().setVisible(True)
        self.chart.setBackgroundRoundness(10)
        self.chart.setMargins(QMargins(0, 0, 0, 0))
        self.chart.setBackgroundVisible(False)
        self.chart.setPlotAreaBackgroundVisible(False)

        try:
            self.chart.layout().setContentsMargins(0, 0, 0, 0)
        except Exception:
            pass

        self.view = PowerChartView(self)
        self.view.setChart(self.chart)
        self.view.setStyleSheet("background: transparent; border: none;")

        self.container = QWidget()
        self.container.setObjectName("plotShadowWrap")
        self.container.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.container.setMinimumSize(0, 0)
        self.container.setStyleSheet("""
        QWidget#plotShadowWrap {
            background: transparent;
            border: none;
        }
        """)

        self.widget = CardWidget()
        self.widget.setBorderRadius(8)
        self.widget.setObjectName("plotCard")
        self.widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.widget.setMinimumSize(0, 0)
        apply_shadow(self.widget, blur=14, y_offset=2)

        container_lay = QVBoxLayout(self.container)
        container_lay.setContentsMargins(14, 14, 14, 14)  # <- shadow 여유 공간
        container_lay.setSpacing(0)
        container_lay.addWidget(self.widget)

        wlay = QVBoxLayout(self.widget)
        wlay.setContentsMargins(0, 0, 0, 0)
        wlay.setSpacing(0)

        topbar = QHBoxLayout()
        topbar.setContentsMargins(10, 8, 10, 6)
        topbar.setSpacing(8)

        self.btn_delete = TransparentToolButton(FIF.CLOSE)
        self.btn_delete.setToolTip("Delete this graph")
        self.btn_delete.setFixedSize(35, 30)
        self.btn_delete.setCursor(Qt.PointingHandCursor)
        self.btn_delete.clicked.connect(lambda: self.parent_panel.delete_graph(self))

        self.btn_menu = DropDownToolButton(FIF.MORE)
        self.btn_menu.setToolTip("Graph menu")
        self.btn_menu.setFixedSize(35, 30)
        self.btn_menu.setCursor(Qt.PointingHandCursor)
        self.menu = RoundMenu(parent=self.btn_menu)
        self.act_left_cols = QAction("Main Y components", self.menu)
        self.act_right_cols = QAction("Sub Y components", self.menu)
        self.act_compare = QAction("Compare selected logs", self.menu)
        self.act_latest = QAction("Compare latest logs by tube", self.menu)

        self.menu.addAction(self.act_left_cols)
        self.menu.addAction(self.act_right_cols)
        self.menu.addSeparator()
        self.menu.addAction(self.act_compare)
        self.menu.addAction(self.act_latest)
        self.act_latest.triggered.connect(lambda: self.parent_panel.latestCompareRequested.emit(self))

        self.act_left_cols.triggered.connect(
            lambda: self.parent_panel._open_y_columns_dialog(side="left", area=self)
        )
        self.act_right_cols.triggered.connect(
            lambda: self.parent_panel._open_y_columns_dialog(side="right", area=self)
        )
        self.act_compare.triggered.connect(
            lambda: self.parent_panel.request_compare_for_area(self)
        )

        self.btn_menu.setMenu(self.menu)

        self.titlebar = TitleBar()

        topbar.addWidget(self.titlebar, 1)
        topbar.addWidget(self.btn_menu, 0, Qt.AlignRight)
        topbar.addWidget(self.btn_delete, 0, Qt.AlignRight)

        wlay.addLayout(topbar)
        wlay.addWidget(self.view, 1)

        self.left_cols: list[str] = []
        self.right_cols: list[str] = []

        self.axis_x_dt: QDateTimeAxis | None = None
        self.axis_x_num: QValueAxis | None = None
        self.axis_y_left: QValueAxis | None = None
        self.axis_y_right: QValueAxis | None = None

        self.left_series: list[QLineSeries] = []
        self.right_series: list[QLineSeries] = []

        self._alarm_hovering: bool = False
        self.alarm_series: QScatterSeries | None = None
        self._alarm_map: dict[int, list[tuple[str, str, str, str]]] = {}

        self.compare_active: bool = False
        self.compare_full_xmin: float | None = None
        self.compare_full_xmax: float | None = None
        self.compare_x_mode: str = ""

        self.ref_x_on: bool = False
        self.ref_y_on: bool = False
        self.ref_x_value: float = 0.0
        self.ref_y_value: float = 0.0
        self.ref_y_side: str = "left"

    def _ref_series_for_left(self):
        if self.left_series:
            return self.left_series[0]
        if self.right_series:
            return self.right_series[0]
        if self.alarm_series:
            return self.alarm_series
        return None

    def _ref_series_for_right(self):
        if self.right_series:
            return self.right_series[0]
        if self.left_series:
            return self.left_series[0]
        if self.alarm_series:
            return self.alarm_series
        return None

    def update_reference_lines(self):
        v = self.view
        v._ensure_scene_items()

        pa = self.chart.plotArea()

        if self.ref_x_on:
            ref_series = self._ref_series_for_mapping()
            if ref_series is not None:
                try:
                    pos = self.chart.mapToPosition(QPointF(float(self.ref_x_value), 0.0), ref_series)
                    x_scene = pos.x()
                    x_scene = max(pa.left(), min(pa.right(), x_scene))
                    v._ref_vline.setLine(x_scene, pa.top(), x_scene, pa.bottom())
                    v._ref_vline.setVisible(True)
                except Exception:
                    v._ref_vline.setVisible(False)
            else:
                v._ref_vline.setVisible(False)
        else:
            v._ref_vline.setVisible(False)

        if self.ref_y_on:
            ref_series_y = self._ref_series_for_left() if self.ref_y_side == "left" else self._ref_series_for_right()
            if ref_series_y is not None:
                try:
                    pos = self.chart.mapToPosition(QPointF(0.0, float(self.ref_y_value)), ref_series_y)
                    y_scene = pos.y()
                    y_scene = max(pa.top(), min(pa.bottom(), y_scene))
                    v._ref_hline.setLine(pa.left(), y_scene, pa.right(), y_scene)
                    v._ref_hline.setVisible(True)
                except Exception:
                    v._ref_hline.setVisible(False)
            else:
                v._ref_hline.setVisible(False)
        else:
            v._ref_hline.setVisible(False)

    def _find_nearest_y(self, series: QLineSeries, x: float) -> float | None:
        n = series.count()
        if n == 0:
            return None

        lo, hi = 0, n - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if series.at(mid).x() < x:
                lo = mid + 1
            else:
                hi = mid

        best = series.at(lo)
        if lo > 0:
            previous = series.at(lo - 1)
            if abs(previous.x() - x) <= abs(best.x() - x):
                best = previous
        return best.y()

    def build_crosshair_text(self, x: float) -> str:
        if self._alarm_hovering:
            return ""

        lines: list[str] = []

        if self.compare_active:
            xm = (self.compare_x_mode or "").lower()
            if "elapsed" in xm or "Δt" in self.compare_x_mode:
                lines.append(f"Elapsed : {int(x)} s")
            else:
                idx = int(round(x))
                lines.append(f"Index : {idx}")
        else:
            if self.parent_panel.x_is_datetime:
                qdt = QDateTime.fromMSecsSinceEpoch(int(x))
                lines.append(qdt.toString("yyyy-MM-dd HH:mm:ss"))

                sn, sname = self.parent_panel._step_info_at_x_value(x)
                if sn or sname:
                    if sn and sname:
                        lines.append(f"Step: {sn} | {sname}")
                    elif sn:
                        lines.append(f"Step: {sn}")
                    else:
                        lines.append(f"Step: {sname}")
            else:
                lines.append(f"X = {x:.6g}")

        if self.left_series:
            lines.append("")
            lines.append("[Left]")
            for s in self.left_series:
                y = self._find_nearest_y(s, x)
                if y is None:
                    continue
                lines.append(f"{s.name()} = {y:.6g}")

        if self.right_series:
            lines.append("")
            lines.append("[Right]")
            for s in self.right_series:
                y = self._find_nearest_y(s, x)
                if y is None:
                    continue
                lines.append(f"{s.name()} = {y:.6g}")

        return "\n".join(lines).strip()

    def _ref_series_for_mapping(self):
        if self.left_series:
            return self.left_series[0]
        if self.right_series:
            return self.right_series[0]
        if self.alarm_series:
            return self.alarm_series
        return None

    def clear(self):
        try:
            self.view.tip_cross.hide_tip()
            self.view.tip_alarm.hide_tip()
            self.view.tip_cross.set_target_hovering(False)
            self.view.tip_alarm.set_target_hovering(False)
        except Exception:
            pass

        try:
            self.view.show_alarm_halo_at(self.alarm_series, QPointF(), False)
        except Exception:
            pass

        try:
            if self.alarm_series is not None:
                try:
                    self.alarm_series.hovered.disconnect(self.on_alarm_hovered)
                except Exception:
                    pass
        except Exception:
            pass

        self.chart.removeAllSeries()
        self.left_series.clear()
        self.right_series.clear()

        for ax in (self.axis_x_dt, self.axis_x_num, self.axis_y_left, self.axis_y_right):
            if ax is not None:
                try:
                    self.chart.removeAxis(ax)
                except Exception:
                    pass

        self.axis_x_dt = None
        self.axis_x_num = None
        self.axis_y_left = None
        self.axis_y_right = None

        self.alarm_series = None
        self._alarm_map.clear()
        self._alarm_hovering = False

        self.titlebar.setText("—")

        self.compare_active = False
        self.compare_full_xmin = None
        self.compare_full_xmax = None
        self.compare_x_mode = ""

        self.ref_x_on = False
        self.ref_y_on = False
        self.ref_x_value = 0.0
        self.ref_y_value = 0.0
        self.ref_y_side = "left"
        try:
            self.view._ref_vline.setVisible(False)
            self.view._ref_hline.setVisible(False)
        except Exception:
            pass

    def _alarm_text_from_key(self, key_ms: int) -> str:
        infos = self._alarm_map.get(key_ms)
        if not infos:
            return ""

        time_str = infos[0][0]
        step_no = infos[0][2] or ""
        step_name = infos[0][3] or ""

        lines = [time_str]
        if step_no or step_name:
            if step_no and step_name:
                lines.append(f"Step: {step_no} | {step_name}")
            elif step_no:
                lines.append(f"Step: {step_no}")
            else:
                lines.append(f"Step: {step_name}")

        if len(infos) > 1:
            lines.append(f"Alarms: {len(infos)}")
        for i, (_, txt, _, _) in enumerate(infos, start=1):
            t = (txt or "").strip()
            if not t:
                continue
            prefix = f"{i}. " if len(infos) > 1 else ""
            lines.append(prefix + t)

        return "\n".join(lines).strip()

    def on_alarm_hovered(self, point: QPointF, state: bool):
        if self.alarm_series is None:
            return

        self._alarm_hovering = bool(state)
        self.view.show_alarm_halo_at(self.alarm_series, point, state)

        if state:
            self.view.tip_cross.hide_tip()

            key = int(round(point.x()))
            msg = self._alarm_text_from_key(key)
            if msg:
                try:
                    pos_scene = self.view.chart().mapToPosition(point, self.alarm_series)
                    pos_view = self.view.mapFromScene(pos_scene.toPoint())
                except Exception:
                    pos_view = QPoint(self.view.width() // 2, self.view.height() // 2)

                self.view.tip_alarm.set_target_hovering(True)
                self.view.tip_alarm.show_text_at(msg, pos_view, offset=QPoint(18, -10))
            else:
                self.view.tip_alarm.hide_tip()
                self.view.tip_alarm.set_target_hovering(False)
        else:
            self.view.tip_alarm.set_target_hovering(False)
