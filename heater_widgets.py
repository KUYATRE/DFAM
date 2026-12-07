"""Shared Fluent controls for heater diagnostic dialogs."""

from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidgetItem
from qfluentwidgets import PushButton as QPushButton
from qfluentwidgets import TableWidget as QTableWidget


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
