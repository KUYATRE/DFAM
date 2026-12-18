"""Tube × Zone overview of the signed change in Run heating rate."""

from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QStyledItemDelegate,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from heater_forecast import performance_delta
from heater_widgets import numbered_name


def delta_text(hpi: float | None) -> str:
    delta = performance_delta(hpi)
    if delta is None:
        return "N/A"
    return "0.00%" if round(delta, 2) == 0 else f"{delta:+.2f}%"


def tint(hpi: float | None) -> QColor:
    """Saturate the visual scale at ±20% without clipping the displayed value."""
    delta = performance_delta(hpi)
    if delta is None:
        return QColor("#e6e9ed")
    if round(delta, 2) == 0:
        return QColor("#f0f5fa")
    return QColor.fromHsv(15 if delta < 0 else 164, int(30 + min(abs(delta), 20) * 5), 248)


class TileDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        if index.data() is None:
            return
        selected = option.state & QStyle.State_Selected
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setBrush(index.data(Qt.BackgroundRole))
        painter.setPen(QPen(QColor("#0067c0"), 2) if selected else Qt.NoPen)
        painter.drawRoundedRect(option.rect.adjusted(2, 2, -2, -2), 5, 5)
        painter.setPen(QColor("#152f41"))
        painter.drawText(option.rect, Qt.AlignCenter, index.data())
        painter.restore()


def tile(index: int, point: dict) -> QTableWidgetItem:
    value = point["hpi"]
    text = delta_text(value)
    item = QTableWidgetItem(("⚠ " if point["abnormal"] else "") + text)
    item.setData(Qt.UserRole, index)
    item.setBackground(tint(value))
    info = [f"{point['recipe']} · {point['end']}", f"기준 대비 {text}"]
    if value is not None:
        info.append(f"HPI {value:.2f}% · 비교 {len(point['ratios'])} Cell · 매칭 {point['match']:.1f}%")
    info.extend([point["baseline"], *point["warnings"]])
    item.setToolTip("\n".join(info))
    return item


class HealthMap(QWidget):
    locationSelected = Signal(int)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(2)
        legend = QLabel(
            '기준 대비 승온 속도 &nbsp; <b style="color:#a33915">■ − 느림</b> &nbsp; '
            '0% 동일 &nbsp; <b style="color:#00795d">■ + 빠름</b> &nbsp; '
            'N/A 비교 불가 &nbsp; ⚠ 승온 정지·냉각 &nbsp; · &nbsp; 셀 선택 시 아래에 Run 상세 표시'
        )
        legend.setWordWrap(True)
        layout.addWidget(legend)
        self.grid = grid = QTableWidget()
        grid.setShowGrid(False)
        grid.setItemDelegate(TileDelegate(grid))
        grid.setEditTriggers(QAbstractItemView.NoEditTriggers)
        grid.setSelectionMode(QAbstractItemView.SingleSelection)
        grid.verticalHeader().setDefaultSectionSize(29)
        grid.horizontalHeader().setMinimumSectionSize(104)
        grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        grid.currentCellChanged.connect(self._changed)
        grid.cellClicked.connect(self._changed)
        layout.addWidget(grid)

    def display(self, locations: list) -> None:
        rows = sorted({loc[:2] for loc, *_ in locations}, key=lambda k: (numbered_name(k[0]), k[1]))
        zones = sorted({loc[2] for loc, *_ in locations}, key=numbered_name)
        tubes = {key: i for i, key in enumerate(rows)}
        columns = {zone: i for i, zone in enumerate(zones)}
        self.positions = []
        grid = self.grid
        with QSignalBlocker(grid):
            grid.clear()
            grid.setRowCount(len(rows))
            grid.setColumnCount(len(zones))
            grid.setVerticalHeaderLabels([f" {eq}  ·  Tube {tube or '?'} " for eq, tube in rows])
            grid.setHorizontalHeaderLabels(zones)
            for index, (loc, _, _, point) in enumerate(locations):
                row, col = tubes[loc[:2]], columns[loc[2]]
                self.positions.append((row, col))
                grid.setItem(row, col, tile(index, point))
            for row in range(len(rows)):
                for col in range(len(zones)):
                    if grid.item(row, col) is None:
                        blank = QTableWidgetItem()
                        blank.setFlags(Qt.NoItemFlags)
                        grid.setItem(row, col, blank)

    def select(self, index: int) -> None:
        with QSignalBlocker(self.grid):
            self.grid.setCurrentCell(*self.positions[index])

    def _changed(self, row, col, *_):
        item = self.grid.item(row, col)
        if item and item.data(Qt.UserRole) is not None:
            self.locationSelected.emit(item.data(Qt.UserRole))
