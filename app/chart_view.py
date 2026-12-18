"""Chart mouse gestures, axis hit testing, overlays and tooltips."""

from PySide6.QtCharts import QChartView
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
    QGraphicsEllipseItem,
    QGraphicsLineItem,
    QGraphicsRectItem,
    QRubberBand,
    QSizePolicy,
)

from app.chart_widgets import StickyTip
from app.logging_setup import logger
from app.plot_dialogs import RefLineDialog


class PowerChartView(QChartView):
    BAND = 14

    def __init__(self, area, parent=None):
        super().__init__(parent)
        self.area = area
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setMouseTracking(True)
        self.setRubberBand(QChartView.NoRubberBand)

        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setMinimumSize(0, 0)

        logger.debug("[UI][PowerChartView] init")

        self._band_bottom = QGraphicsRectItem()
        self._band_left = QGraphicsRectItem()
        self._band_right = QGraphicsRectItem()
        for it in (self._band_bottom, self._band_left, self._band_right):
            it.setZValue(9)
            it.setPen(QPen(QColor(0, 0, 0, 0), 0))
            it.setBrush(QColor(0, 0, 0, 0))
            it.setVisible(False)

        self._vline = QGraphicsLineItem()
        self._hline = QGraphicsLineItem()
        for ln in (self._vline, self._hline):
            ln.setZValue(10)
            ln.setPen(QPen(QColor("gray"), 1))
            ln.setVisible(False)

        self._ref_vline = QGraphicsLineItem()
        self._ref_hline = QGraphicsLineItem()
        ref_pen = QPen(QColor("red"), 1.3, Qt.DashLine)
        for ln in (self._ref_vline, self._ref_hline):
            ln.setZValue(12)
            ln.setPen(ref_pen)
            ln.setVisible(False)

        self._alarm_halo = QGraphicsEllipseItem()
        self._alarm_halo.setZValue(11)
        self._alarm_halo.setPen(QPen(QColor(255, 0, 0, 0), 0))
        self._alarm_halo.setBrush(QBrush(QColor(255, 0, 0, 60)))
        self._alarm_halo.setVisible(False)

        self._rubber = QRubberBand(QRubberBand.Rectangle, self)
        self._dragging = False
        self._drag_start = QPoint()
        self._hover_kind: str | None = None

        self.tip_cross = StickyTip(self, kind="cross")
        self.tip_alarm = StickyTip(self, kind="alarm")

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)

    def sizeHint(self) -> QSize:
        return QSize(200, 120)

    def _ensure_scene_items(self):
        sc = self.chart().scene()
        for it in (
            self._band_bottom, self._band_left, self._band_right,
            self._vline, self._hline, self._alarm_halo,
            self._ref_vline, self._ref_hline
        ):
            if it.scene() is None:
                sc.addItem(it)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._ensure_scene_items()
        self._layout_bands()
        self.area.update_reference_lines()

    def mouseDoubleClickEvent(self, e):
        if not self._plot_contains(e.position().toPoint()):
            return super().mouseDoubleClickEvent(e)

        pa = self.chart().plotArea()
        p_scene = self.mapToScene(e.position().toPoint())

        x_val = None
        ref = self.area._ref_series_for_mapping()
        if ref is not None:
            try:
                v = self.chart().mapToValue(QPointF(p_scene.x(), pa.center().y()), ref)
                x_val = float(v.x())
            except Exception:
                x_val = None

        y_val = None
        y_side = "left"
        ref_y = self.area._ref_series_for_left()
        if ref_y is not None:
            try:
                v2 = self.chart().mapToValue(QPointF(pa.center().x(), p_scene.y()), ref_y)
                y_val = float(v2.y())
            except Exception:
                y_val = None

        x_is_dt = (self.area.parent_panel.x_is_datetime and (not self.area.compare_active))
        dlg = RefLineDialog(x_is_datetime=x_is_dt, parent=self)

        x_dt_min = None
        x_dt_max = None
        if x_is_dt:
            x_dt_min = self.area.parent_panel._full_x_min_dt
            x_dt_max = self.area.parent_panel._full_x_max_dt

        dlg.set_initial(
            x_value=x_val,
            y_value=y_val,
            y_side=y_side,
            x_dt_min=x_dt_min,
            x_dt_max=x_dt_max
        )

        if dlg.exec() != QDialog.Accepted:
            return

        x_on, x_value, y_on, side, y_value = dlg.values()

        self.area.ref_x_on = bool(x_on)
        self.area.ref_x_value = float(x_value)
        self.area.ref_y_on = bool(y_on)
        self.area.ref_y_side = str(side)
        self.area.ref_y_value = float(y_value)
        self.area.update_reference_lines()

    def _layout_bands(self):
        pa: QRectF = self.chart().plotArea()
        b = self.BAND
        self._band_bottom.setRect(QRectF(pa.left(), pa.bottom(), pa.width(), b))
        self._band_left.setRect(QRectF(pa.left() - b, pa.top(), b, pa.height()))
        self._band_right.setRect(QRectF(pa.right(), pa.top(), b, pa.height()))

    def _set_band_visible(self, which: str | None):
        self._ensure_scene_items()

        def show(it: QGraphicsRectItem, on: bool):
            if not on:
                it.setVisible(False)
                return
            it.setVisible(True)
            it.setBrush(QColor(0, 0, 0, 18))
            it.setPen(QPen(QColor(0, 0, 0, 30), 1))

        show(self._band_bottom, which == "x_axis")
        show(self._band_left, which == "y_left")
        show(self._band_right, which == "y_right")

        if which is None:
            self.unsetCursor()
        else:
            self.setCursor(Qt.PointingHandCursor)

    def _hit_kind(self, pos_view: QPoint) -> str | None:
        pa = self.chart().plotArea()
        p_scene = self.mapToScene(pos_view)
        b = self.BAND

        if QRectF(pa.left(), pa.bottom(), pa.width(), b).contains(p_scene):
            return "x_axis"
        if QRectF(pa.left() - b, pa.top(), b, pa.height()).contains(p_scene):
            return "y_left"
        if QRectF(pa.right(), pa.top(), b, pa.height()).contains(p_scene):
            return "y_right"
        return None

    def _plot_contains(self, pos_view: QPoint) -> bool:
        pa = self.chart().plotArea()
        p_scene = self.mapToScene(pos_view)
        return pa.contains(p_scene)

    def _update_crosshair(self, pos_view: QPoint):
        self._ensure_scene_items()
        if not self._plot_contains(pos_view):
            self._vline.setVisible(False)
            self._hline.setVisible(False)
            return

        pa = self.chart().plotArea()
        p_scene = self.mapToScene(pos_view)

        self._vline.setLine(p_scene.x(), pa.top(), p_scene.x(), pa.bottom())
        self._vline.setVisible(True)

        self._hline.setLine(pa.left(), p_scene.y(), pa.right(), p_scene.y())
        self._hline.setVisible(True)

    def show_alarm_halo_at(self, series, point: QPointF, on: bool):
        self._ensure_scene_items()
        if not on or series is None:
            self._alarm_halo.setVisible(False)
            return
        try:
            pos = self.chart().mapToPosition(point, series)
        except Exception:
            self._alarm_halo.setVisible(False)
            return
        r = 14.0
        self._alarm_halo.setRect(QRectF(pos.x() - r, pos.y() - r, r * 2, r * 2))
        self._alarm_halo.setVisible(True)

    def mouseMoveEvent(self, e):
        self._layout_bands()

        if self._dragging:
            rect = QRect(self._drag_start, e.position().toPoint()).normalized()
            self._rubber.setGeometry(rect)
            self._rubber.show()
        else:
            kind = self._hit_kind(e.position().toPoint())
            if kind != self._hover_kind:
                self._hover_kind = kind
                self._set_band_visible(kind)

        self._update_crosshair(e.position().toPoint())

        if self._plot_contains(e.position().toPoint()):
            self.tip_cross.set_target_hovering(True)
            if self.area._alarm_hovering:
                self.tip_cross.hide_tip()
            else:
                ref = self.area._ref_series_for_mapping()
                if ref is not None:
                    pa = self.chart().plotArea()
                    p_scene = self.mapToScene(e.position().toPoint())
                    v = self.chart().mapToValue(QPointF(p_scene.x(), pa.center().y()), ref)
                    x = float(v.x())
                    text = self.area.build_crosshair_text(x)
                    self.tip_cross.show_text_at(text, e.position().toPoint(), offset=QPoint(16, 16))
                else:
                    self.tip_cross.hide_tip()
        else:
            self.tip_cross.set_target_hovering(False)

        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self.tip_cross.set_target_hovering(False)
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)

        kind = self._hit_kind(e.position().toPoint())
        if kind == "x_axis":
            self.area.parent_panel._open_x_range_dialog()
            return
        if kind == "y_left":
            self.area.parent_panel._open_y_scale_dialog(side="left", area=self.area)
            return
        if kind == "y_right":
            self.area.parent_panel._open_y_scale_dialog(side="right", area=self.area)
            return

        if self._plot_contains(e.position().toPoint()):
            self._dragging = True
            self._drag_start = e.position().toPoint()
            self._rubber.hide()
            return

        return super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self._rubber.hide()

            rect = QRect(self._drag_start, e.position().toPoint()).normalized()
            if rect.width() < 6:
                return

            pa = self.chart().plotArea()
            p0s = self.mapToScene(rect.topLeft())
            p1s = self.mapToScene(rect.bottomRight())

            x0_scene = max(pa.left(), min(pa.right(), p0s.x()))
            x1_scene = max(pa.left(), min(pa.right(), p1s.x()))
            if abs(x1_scene - x0_scene) < 2:
                return

            ref_series = self.area._ref_series_for_mapping()
            if ref_series is None:
                return

            v0 = self.chart().mapToValue(QPointF(x0_scene, pa.center().y()), ref_series)
            v1 = self.chart().mapToValue(QPointF(x1_scene, pa.center().y()), ref_series)

            xmin = float(min(v0.x(), v1.x()))
            xmax = float(max(v0.x(), v1.x()))
            self.area.parent_panel._apply_zoom_from_chart(area=self.area, xmin=xmin, xmax=xmax)
            return

        super().mouseReleaseEvent(e)
