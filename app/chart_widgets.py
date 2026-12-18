"""Controls, tooltips and the shared chart palette."""

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from fluent_ui import FluentComboBox as QComboBox


class MenuSelectButton(QComboBox):
    selectionChanged = Signal(str)

    def __init__(self, placeholder="Select", parent=None):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setMinimumWidth(120)
        self.currentTextChanged.connect(self.selectionChanged.emit)

    @property
    def _items(self):
        return [self.itemText(i) for i in range(self.count())]


class StickyTip(QWidget):
    """
    QToolTip 대신 사용하는 커스텀 패널.
    - 부모(view) 위에 떠있는 QLabel 패널
    - target_hovering=True 이거나, tip 자체 hover 중이면 유지
    - target_hovering=False 되고 tip도 hover 아님이면 hide(약간 딜레이)
    """
    def __init__(self, parent: QWidget, *, kind: str):
        super().__init__(parent)
        self.kind = kind

        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setMouseTracking(True)
        self.setVisible(False)

        self._hovering_tip = False
        self._target_hovering = False

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._maybe_hide)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        self.lbl.setTextFormat(Qt.PlainText)
        self.lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        if kind == "alarm":
            self.lbl.setStyleSheet(
                "QLabel{"
                "background: rgba(90,20,20,230);"
                "color: white;"
                "border: 1px solid rgba(255,255,255,40);"
                "border-radius: 10px;"
                "padding: 8px 10px;"
                "font-size: 11px;"
                "}"
            )
        else:
            self.lbl.setStyleSheet(
                "QLabel{"
                "background: rgba(25,25,25,220);"
                "color: white;"
                "border: 1px solid rgba(255,255,255,40);"
                "border-radius: 10px;"
                "padding: 8px 10px;"
                "font-size: 11px;"
                "}"
            )

        lay.addWidget(self.lbl)

    def set_target_hovering(self, on: bool):
        self._target_hovering = bool(on)
        if on:
            self._hide_timer.stop()
        else:
            self._hide_timer.start(120)

    def show_text_at(self, text: str, pos_in_parent: QPoint, *, offset: QPoint = QPoint(16, 16)):
        if not text:
            self.hide_tip()
            return

        self.lbl.setText(text)
        self.lbl.adjustSize()
        self.adjustSize()

        x = pos_in_parent.x() + offset.x()
        y = pos_in_parent.y() + offset.y()

        pw = self.parentWidget().width()
        ph = self.parentWidget().height()
        w = self.width()
        h = self.height()

        if x + w > pw:
            x = max(0, pw - w)
        if y + h > ph:
            y = max(0, ph - h)
        if x < 0:
            x = 0
        if y < 0:
            y = 0

        self.move(x, y)
        self.setVisible(True)
        self.raise_()

    def hide_tip(self):
        self._hide_timer.stop()
        self.setVisible(False)

    def _maybe_hide(self):
        if (not self._target_hovering) and (not self._hovering_tip):
            self.setVisible(False)

    def enterEvent(self, e):
        self._hovering_tip = True
        self._hide_timer.stop()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovering_tip = False
        if not self._target_hovering:
            self._hide_timer.start(120)
        super().leaveEvent(e)


def chart_colors():
    base = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
            "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf"]
    i = 0
    while True:
        if i < len(base):
            yield base[i]
        else:
            k = i - len(base)
            hue = (k * 0.61803398875) % 1.0
            yield QColor.fromHsvF(hue, 0.55, 0.85).name()
        i += 1
