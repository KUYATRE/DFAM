"""Shared Fluent controls for heater diagnostic dialogs."""

import re
from collections import Counter, defaultdict
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, CaptionLabel, CardWidget, ScrollArea, StrongBodyLabel, isDarkTheme
from qfluentwidgets import PushButton as QPushButton
from qfluentwidgets import TableWidget as QTableWidget

from heater_baseline import HOLD, NORMAL, SUSPECT

STATE_COLORS = {
    HOLD: ("#865600", "#ffd580"),
    SUSPECT: ("#a4262c", "#ff9a9e"),
    NORMAL: ("#14663c", "#85dfad"),
    "이상 의심 없음": ("#175e91", "#8fcbff"),
}


def state_color(state):
    return STATE_COLORS[state][int(isDarkTheme())]


def status_counts(counts, states):
    return " · ".join(f'<span style="color:{state_color(s)}">{s} {counts[s]}개</span>' for s in states)


def numbered_name(text):
    return [int(part) if part.isdecimal() else part.casefold() for part in re.split(r"(\d+)", text)]


class TubeStatusCards(ScrollArea):
    zoneActivated = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.enableTransparentBackground()
        self.setWidgetResizable(True)
        self.hide()

    def set_locations(self, locations):
        groups = defaultdict(list)
        for assessment in locations:
            groups[assessment.row.tube].append(assessment)
        content = QWidget()
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 10, 0)
        grid.setAlignment(Qt.AlignTop)
        for column in range(3):
            grid.setColumnStretch(column, 1)
        for index, tube in enumerate(sorted(groups, key=numbered_name)):
            zones = groups[tube]
            counts = Counter(a.state for a in zones)
            suspects = sorted((a for a in zones if a.state == SUSPECT), key=lambda a: numbered_name(a.row.zone))
            card = CardWidget(content)
            layout = QVBoxLayout(card)
            layout.setContentsMargins(12, 8, 12, 8)
            layout.setSpacing(2)
            title = StrongBodyLabel(card)
            title.setTextFormat(Qt.PlainText)
            title.setText(tube or "Tube 미확인")
            title.setWordWrap(True)
            layout.addWidget(title)
            status = BodyLabel(card)
            status.setWordWrap(True)
            if suspects:
                links = [
                    f'<a style="color:{state_color(SUSPECT)}" href="{i}">{escape(a.row.zone)}</a>'
                    for i, a in enumerate(suspects)
                ]
                status.setText("이상 의심 · " + ", ".join(links))
                status.setTextInteractionFlags(Qt.TextBrowserInteraction)
                status.linkActivated.connect(lambda link, rows=suspects: self.zoneActivated.emit(rows[int(link)]))
            else:
                status.setText("전체 판정 보류" if counts[HOLD] == len(zones) else "이상 의심 없음")
            state = SUSPECT if suspects else HOLD if counts[HOLD] == len(zones) else "이상 의심 없음"
            status.setTextColor(*(QColor(c) for c in STATE_COLORS[state]))
            layout.addWidget(status)
            layout.addWidget(CaptionLabel(status_counts(counts, (NORMAL, HOLD)), card))
            grid.addWidget(card, index // 3, index % 3)
        self.setWidget(content)
        self.setFixedHeight(min(220, grid.sizeHint().height() + 4))
        self.setVisible(bool(groups))


def number(value):
    return "—" if value is None else f"{value:.2f}"


def table(headers, multi=False):
    t = QTableWidget()
    t.setColumnCount(len(headers))
    t.setAlternatingRowColors(True)
    t.setWordWrap(False)
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.ExtendedSelection if multi else QAbstractItemView.SingleSelection)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    t.verticalHeader().hide()
    return t


def populate(widget, records):
    widget.setRowCount(len(records))
    for i, values in enumerate(records):
        for j, value in enumerate(values):
            cell = QTableWidgetItem(str(value))
            cell.setToolTip(str(value))
            widget.setItem(i, j, cell)


def button(layout, title, fn):
    b = QPushButton(title)
    b.clicked.connect(fn)
    layout.addWidget(b)
    return b
