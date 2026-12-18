"""User inputs for axes, reference lines and sensor selection."""

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox as QCheckBox
from qfluentwidgets import DateTimeEdit as QDateTimeEdit
from qfluentwidgets import DoubleSpinBox as QDoubleSpinBox
from qfluentwidgets import ListWidget as QListWidget
from qfluentwidgets import PushButton as QPushButton

from app.chart_widgets import MenuSelectButton
from fluent_ui import FluentLineEdit as QLineEdit
from ui_theme import apply_chrome_input_styles


class YScaleDialog(QDialog):
    """Left/Right Y 축 스케일 설정 다이얼로그 (Auto/Manual + Min/Max)."""
    def __init__(self, title: str, mode: str, ymin: float, ymax: float, is_log: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)

        self.mode_cb = MenuSelectButton("Mode")
        self.mode_cb.addItems(["Auto", "Manual"])
        self.mode_cb.setCurrentText(mode if mode in ("Auto", "Manual") else "Auto")

        self.ymin_sb = QDoubleSpinBox()
        self.ymin_sb.setDecimals(6)
        self.ymin_sb.setRange(-1e30, 1e30)
        self.ymin_sb.setValue(float(ymin))

        self.ymax_sb = QDoubleSpinBox()
        self.ymax_sb.setDecimals(6)
        self.ymax_sb.setRange(-1e30, 1e30)
        self.ymax_sb.setValue(float(ymax))

        self.log_cb = MenuSelectButton("Scale")
        self.log_cb.addItems(["Linear", "Log"])
        self.log_cb.setCurrentText("Log" if is_log else "Linear")

        form = QFormLayout()
        form.addRow("Mode", self.mode_cb)
        form.addRow("Scale", self.log_cb)
        form.addRow("Min", self.ymin_sb)
        form.addRow("Max", self.ymax_sb)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(btns)

        self.mode_cb.selectionChanged.connect(self._sync_enabled)
        self._sync_enabled()
        apply_chrome_input_styles(self)

    def _sync_enabled(self):
        manual = (self.mode_cb.currentText() == "Manual")
        self.ymin_sb.setEnabled(manual)
        self.ymax_sb.setEnabled(manual)

    def values(self):
        return (
            self.mode_cb.currentText(),
            float(self.ymin_sb.value()),
            float(self.ymax_sb.value()),
            self.log_cb.currentText() == "Log",
        )


class XRangeDialog(QDialog):
    """X 범위 설정 다이얼로그. datetime/numeric 둘 다 지원."""
    def __init__(self, is_datetime: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle("X Range")
        self.is_datetime = is_datetime

        self.dt_start = QDateTimeEdit()
        self.dt_start.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.dt_start.setCalendarPopup(True)

        self.dt_end = QDateTimeEdit()
        self.dt_end.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.dt_end.setCalendarPopup(True)

        self.num_start = QDoubleSpinBox()
        self.num_start.setDecimals(6)
        self.num_start.setRange(-1e30, 1e30)

        self.num_end = QDoubleSpinBox()
        self.num_end.setDecimals(6)
        self.num_end.setRange(-1e30, 1e30)

        form = QFormLayout()
        if self.is_datetime:
            form.addRow("Start", self.dt_start)
            form.addRow("End", self.dt_end)
        else:
            form.addRow("Start", self.num_start)
            form.addRow("End", self.num_end)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(btns)

        apply_chrome_input_styles(self)

    def set_dt_values(self, qmin: QDateTime, qmax: QDateTime, cur_start: QDateTime, cur_end: QDateTime):
        self.dt_start.setMinimumDateTime(qmin)
        self.dt_start.setMaximumDateTime(qmax)
        self.dt_end.setMinimumDateTime(qmin)
        self.dt_end.setMaximumDateTime(qmax)
        self.dt_start.setDateTime(cur_start)
        self.dt_end.setDateTime(cur_end)

    def set_num_values(self, xmin: float, xmax: float, cur_start: float, cur_end: float):
        self.num_start.setRange(xmin, xmax)
        self.num_end.setRange(xmin, xmax)
        self.num_start.setValue(cur_start)
        self.num_end.setValue(cur_end)

    def values(self):
        if self.is_datetime:
            return self.dt_start.dateTime(), self.dt_end.dateTime()
        return float(self.num_start.value()), float(self.num_end.value())


class RefLineDialog(QDialog):
    """
    기준선 설정:
      - X 기준선(세로선)
      - Y 기준선(가로선) + 어느 Y축(Left/Right) 기준인지 선택
    """
    def __init__(self, *, x_is_datetime: bool, parent=None):
        super().__init__(parent)

        self.setStyleSheet("""
        QDialog {
            background: #f8fafc;
            color: #1f2937;
        }
        QLabel, QCheckBox {
            background: transparent;
            color: #1f2937;
        }
        QCheckBox {
            spacing: 10px;
            padding: 6px 8px;
        }
        QCheckBox::indicator {
            width: 18px;
            height: 18px;
        }
        QCheckBox::indicator:unchecked {
            border: 1px solid #cbd5e1;
            border-radius: 5px;
            background: white;
        }
        QCheckBox::indicator:checked {
            border: 1px solid #2563eb;
            border-radius: 5px;
            background: #2563eb;
        }
        QComboBox, QDateTimeEdit, QDoubleSpinBox {
            background: white;
            color: #1f2937;
            border: 1px solid #d9dee7;
            border-radius: 10px;
            padding: 6px 8px;
        }
        QComboBox:focus, QDateTimeEdit:focus, QDoubleSpinBox:focus {
            border: 1px solid #60a5fa;
        }
        QPushButton {
            background: white;
            color: #1f2937;
            border: 1px solid #d9dee7;
            border-radius: 10px;
            padding: 7px 12px;
            font-weight: 600;
        }
        QPushButton:hover {
            background: #f8fafc;
        }
        """)

        self.setWindowTitle("Reference Lines")

        self.x_is_datetime = x_is_datetime

        self.cb_x = QCheckBox("Show X reference line")
        self.cb_y = QCheckBox("Show Y reference line")
        self.cb_x.setChecked(True)
        self.cb_y.setChecked(False)

        self.x_dt = QDateTimeEdit()
        self.x_dt.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.x_dt.setCalendarPopup(True)

        self.x_num = QDoubleSpinBox()
        self.x_num.setDecimals(6)
        self.x_num.setRange(-1e30, 1e30)

        self.y_val = QDoubleSpinBox()
        self.y_val.setDecimals(6)
        self.y_val.setRange(-1e30, 1e30)

        self.y_axis_side = MenuSelectButton("Y axis")
        self.y_axis_side.addItems(["Left", "Right"])
        self.y_axis_side.setCurrentText("Left")

        form = QFormLayout()
        form.addRow(self.cb_x)
        if self.x_is_datetime:
            form.addRow("X value", self.x_dt)
        else:
            form.addRow("X value", self.x_num)

        form.addRow(self.cb_y)
        form.addRow("Y axis", self.y_axis_side)
        form.addRow("Y value", self.y_val)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(btns)

        self.cb_x.toggled.connect(self._sync_enabled)
        self.cb_y.toggled.connect(self._sync_enabled)
        self._sync_enabled()
        apply_chrome_input_styles(self)

    def _sync_enabled(self):
        x_on = self.cb_x.isChecked()
        y_on = self.cb_y.isChecked()

        self.x_dt.setEnabled(x_on and self.x_is_datetime)
        self.x_num.setEnabled(x_on and (not self.x_is_datetime))
        self.y_axis_side.setEnabled(y_on)
        self.y_val.setEnabled(y_on)

    def set_initial(
        self,
        *,
        x_value: float | None,
        y_value: float | None,
        y_side: str | None,
        x_dt_min: QDateTime | None = None,
        x_dt_max: QDateTime | None = None
    ):
        if x_value is not None:
            if self.x_is_datetime:
                q = QDateTime.fromMSecsSinceEpoch(int(x_value))
                self.x_dt.setDateTime(q)
                if x_dt_min is not None:
                    self.x_dt.setMinimumDateTime(x_dt_min)
                if x_dt_max is not None:
                    self.x_dt.setMaximumDateTime(x_dt_max)
            else:
                self.x_num.setValue(float(x_value))

        if y_value is not None:
            self.y_val.setValue(float(y_value))

        if y_side:
            self.y_axis_side.setCurrentText("Left" if y_side.lower().startswith("l") else "Right")

    def values(self):
        x_on = self.cb_x.isChecked()
        y_on = self.cb_y.isChecked()

        if self.x_is_datetime:
            x_val = float(self.x_dt.dateTime().toMSecsSinceEpoch())
        else:
            x_val = float(self.x_num.value())

        y_val = float(self.y_val.value())
        side = self.y_axis_side.currentText().lower()
        return x_on, x_val, y_on, side, y_val


class FilterableList(QWidget):
    """
    QListWidget + 검색창(QLineEdit)
    - 타이핑 시 매칭 안되는 항목 숨김
    - 선택 상태는 유지됨(숨겨져도 선택은 유지될 수 있음)
    """
    def __init__(self, items: list[str], *, placeholder: str = "Search...", parent=None):
        super().__init__(parent)

        self.search = QLineEdit()
        self.search.setPlaceholderText(placeholder)
        self.search.setClearButtonEnabled(True)

        self.listw = QListWidget()
        self.listw.setSelectionMode(QAbstractItemView.MultiSelection)

        for t in items:
            self.listw.addItem(QListWidgetItem(t))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.search, 0)
        lay.addWidget(self.listw, 1)

        self.search.textChanged.connect(self._apply_filter)

    def _apply_filter(self, text: str):
        q = (text or "").strip().lower()
        for i in range(self.listw.count()):
            it = self.listw.item(i)
            if not q:
                it.setHidden(False)
            else:
                it.setHidden(q not in it.text().lower())

    def set_selected(self, selected: list[str]):
        sel = set(selected)
        for i in range(self.listw.count()):
            it = self.listw.item(i)
            it.setSelected(it.text() in sel)

    def selected_texts(self) -> list[str]:
        return [i.text() for i in self.listw.selectedItems()]

    def clear_selection(self):
        self.listw.blockSignals(True)
        try:
            for i in range(self.listw.count()):
                it = self.listw.item(i)
                it.setSelected(False)
        finally:
            self.listw.blockSignals(False)


class YColumnsDialog(QDialog):
    """Y 축에 그릴 컬럼을 최대 3개까지 선택 (검색 지원)."""
    def __init__(self, title: str, items: list[str], selected: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)

        self.fl = FilterableList(items, placeholder="Search Y columns...", parent=self)
        self.fl.set_selected(selected)

        hint = QLabel("Type to search. You can choose columns you want to plot on the Y axis.")
        hint.setStyleSheet("color:#6b7280;")

        self.btn_clear = QPushButton("Clear selection")
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.clicked.connect(self.fl.clear_selection)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.addWidget(self.fl, 1)
        root.addWidget(hint)

        row = QHBoxLayout()
        row.addWidget(self.btn_clear, 0)
        row.addStretch(1)
        row.addWidget(btns, 0)
        root.addLayout(row)

    def selected_items(self) -> list[str]:
        return self.fl.selected_texts()


class CompareDialog(QDialog):
    def __init__(self, common_cols: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Compare Settings")

        self.x_mode = MenuSelectButton("X axis")
        self.x_mode.addItems(["Elapsed seconds (Δt)", "Index"])
        self.x_mode.setCurrentText("Elapsed seconds (Δt)")

        self.step_no_edit = QLineEdit()
        self.step_no_edit.setPlaceholderText("e.g. 12 (blank = all steps)")

        self.y_pick = FilterableList(common_cols, placeholder="Search compare Y columns...", parent=self)

        hint = QLabel("Select up to 3 Y columns to compare.")
        hint.setStyleSheet("color:#6b7280;")

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("X axis", self.x_mode)
        form.addRow("Step No", self.step_no_edit)
        lay.addLayout(form)

        lay.addWidget(self.y_pick, 1)
        lay.addWidget(hint)
        lay.addWidget(btns)

        apply_chrome_input_styles(self)

    def _on_accept(self):
        if not self.y_pick.selected_texts():
            QMessageBox.information(self, "Compare", "Select at least one Y-axis column to compare.")
            return
        self.accept()

    def values(self):
        cols = self.y_pick.selected_texts()[:3]
        step_txt = (self.step_no_edit.text() or "").strip()
        return self.x_mode.currentText(), cols, step_txt
