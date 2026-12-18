"""Build the existing plot toolbar, input widgets and graph grid in layout order."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox as QCheckBox
from qfluentwidgets import DateTimeEdit as QDateTimeEdit
from qfluentwidgets import DoubleSpinBox as QDoubleSpinBox
from qfluentwidgets import DropDownPushButton, PrimaryPushButton, RoundMenu
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import PushButton as QPushButton

from app.chart_widgets import MenuSelectButton
from app.plot_area import PlotArea
from ui_theme import apply_chrome_input_styles, apply_shadow


def build_plot_controls(panel) -> None:
    root = QVBoxLayout(panel)
    root.setContentsMargins(8, 0, 0, 0)
    root.setSpacing(0)
    _toolbar(panel, root)
    _inputs(panel, root)
    _graphs(panel, root)
    apply_chrome_input_styles(panel)


def _toolbar(panel, root):
    toolbar_btn_css = (
        "QPushButton{"
        "background:white;"
        "border:1px solid #d9dee7;"
        "border-radius:10px;"
        "padding:8px 14px;"
        "font-weight:600;"
        "}"
        "QPushButton:hover{background:#f8fafc;}"
        "QPushButton:pressed{background:#eef2f7;}"
        "QPushButton:disabled{background:#f3f4f6; color:#9ca3af; border:1px solid #e5e7eb;}"
    )
    accent_btn_css = (
        "QPushButton{"
        "background:#0f6cbd;"
        "color:white;"
        "border:1px solid #0f6cbd;"
        "border-radius:10px;"
        "padding:8px 14px;"
        "font-weight:700;"
        "}"
        "QPushButton:hover{background:#115ea3;}"
        "QPushButton:pressed{background:#0f548c;}"
        "QPushButton:disabled{background:#9ca3af; border:1px solid #9ca3af; color:white;}"
    )

    title_row = QHBoxLayout()
    title_row.setContentsMargins(10, 2, 2, 6)
    title_row.setSpacing(8)

    panel.title = QLabel("Select a CSV log from the file tree")
    panel.title.setWordWrap(True)
    panel.title.setStyleSheet("font-weight:600; font-size:14px; color:#202020; padding:4px;")
    root.addWidget(panel.title)
    title_row.addStretch()

    panel.btn_compare = DropDownPushButton("Compare")
    menu = RoundMenu(parent=panel.btn_compare)
    panel.compare_selected_action = QAction("Compare selected logs", menu)
    panel.compare_latest_action = QAction("Compare latest logs by tube", menu)
    panel.compare_selected_action.triggered.connect(lambda: panel.compareRequested.emit(None))
    panel.compare_latest_action.triggered.connect(lambda: panel.latestCompareRequested.emit(None))
    menu.addAction(panel.compare_selected_action)
    menu.addAction(panel.compare_latest_action)
    panel.btn_compare.setMenu(menu)
    title_row.addWidget(panel.btn_compare, 0)

    panel.btn_history = QPushButton("History")
    panel.btn_history.setEnabled(True)
    panel.btn_history.setToolTip("Show runs per day (by date)")
    panel.btn_history.clicked.connect(panel.show_history_dialog)
    panel.btn_history.setStyleSheet(toolbar_btn_css)
    apply_shadow(panel.btn_history, blur=18, y_offset=3)
    title_row.addWidget(panel.btn_history, 0)

    panel.btn_gas_usage = QPushButton("Gas Usage")
    panel.btn_gas_usage.setToolTip("N2 and O2 usage for selected dates by tube and across all tubes (ft³)")
    panel.btn_gas_usage.clicked.connect(panel.show_gas_usage)
    panel.btn_gas_usage.setStyleSheet(toolbar_btn_css)
    title_row.addWidget(panel.btn_gas_usage, 0)

    panel.btn_step_stats = QPushButton("Step Statistics")
    panel.btn_step_stats.setEnabled(False)
    panel.btn_step_stats.setToolTip("Show step durations and sensor statistics for the loaded CSV")
    panel.btn_step_stats.clicked.connect(panel.show_step_statistics)
    panel.btn_step_stats.setStyleSheet(toolbar_btn_css)
    title_row.addWidget(panel.btn_step_stats, 0)

    panel.btn_reset_zoom = QPushButton("Reset Zoom")
    panel.btn_reset_zoom.setEnabled(False)
    panel.btn_reset_zoom.setToolTip("Reset Zoom (X Axis) to full scale")
    panel.btn_reset_zoom.clicked.connect(panel.reset_zoom)
    panel.btn_reset_zoom.setStyleSheet(toolbar_btn_css)
    apply_shadow(panel.btn_reset_zoom, blur=18, y_offset=3)
    title_row.addWidget(panel.btn_reset_zoom, 0)

    panel.btn_add_graph = PrimaryPushButton(FIF.ADD, "Add Graph")
    panel.btn_add_graph.setEnabled(False)
    panel.btn_add_graph.setToolTip("Add one more graph")
    panel.btn_add_graph.clicked.connect(panel.add_graph)
    panel.btn_add_graph.setStyleSheet(accent_btn_css)
    apply_shadow(panel.btn_add_graph, blur=20, y_offset=4)
    title_row.addWidget(panel.btn_add_graph, 0)

    root.addLayout(title_row)


def _graphs(panel, root):
    panel.plot_container = QWidget()
    panel.plot_container.setStyleSheet("background: transparent;")
    panel.plot_container_layout = QVBoxLayout(panel.plot_container)
    panel.plot_container_layout.setContentsMargins(0, 0, 0, 0)
    panel.plot_container_layout.setSpacing(0)

    panel.plot_grid = QWidget()
    panel.plot_grid.setStyleSheet("background: transparent;")
    panel.plot_grid_layout = QGridLayout(panel.plot_grid)
    panel.plot_grid_layout.setContentsMargins(10, 10, 10, 10)
    panel.plot_grid_layout.setHorizontalSpacing(12)
    panel.plot_grid_layout.setVerticalSpacing(12)

    panel.plot_container_layout.addWidget(panel.plot_grid, 1)
    root.addWidget(panel.plot_container, 1)

    a0 = PlotArea(panel)
    panel._areas.append(a0)
    panel._rebuild_plot_layout(force=True)

    panel.status = QLabel("")
    panel.status.setWordWrap(True)
    panel.status.setStyleSheet("color:#6b7280; padding:4px 2px 2px 2px;")
    root.addWidget(panel.status)


def _range(panel, ctrl_layout):
    range_row = QHBoxLayout()
    range_row.addWidget(QLabel("X range:"), 0)
    panel.range_stack = QStackedWidget()

    panel.dt_widget = QWidget()
    dt_layout = QHBoxLayout(panel.dt_widget)
    dt_layout.setContentsMargins(0, 0, 0, 0)

    panel.dt_start = QDateTimeEdit()
    panel.dt_start.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
    panel.dt_start.setCalendarPopup(True)

    panel.dt_end = QDateTimeEdit()
    panel.dt_end.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
    panel.dt_end.setCalendarPopup(True)

    panel.btn_dt_range = QPushButton("Select datetime range")
    panel.btn_dt_range.setCursor(Qt.PointingHandCursor)
    panel.btn_dt_range.clicked.connect(panel._open_x_range_dialog)

    dt_layout.addWidget(panel.btn_dt_range, 1)

    panel.num_widget = QWidget()
    num_layout = QHBoxLayout(panel.num_widget)
    num_layout.setContentsMargins(0, 0, 0, 0)

    panel.num_start = QDoubleSpinBox()
    panel.num_start.setDecimals(6)
    panel.num_start.setRange(-1e30, 1e30)

    panel.num_end = QDoubleSpinBox()
    panel.num_end.setDecimals(6)
    panel.num_end.setRange(-1e30, 1e30)

    panel.btn_num_range = QPushButton("Select numeric range")
    panel.btn_num_range.setCursor(Qt.PointingHandCursor)
    panel.btn_num_range.clicked.connect(panel._open_x_range_dialog)

    num_layout.addWidget(panel.btn_num_range, 1)

    panel.range_stack.addWidget(panel.dt_widget)
    panel.range_stack.addWidget(panel.num_widget)
    range_row.addWidget(panel.range_stack, 1)
    ctrl_layout.addLayout(range_row)


def _scale_row(layout, title, placeholder, button_text, reset):
    row = QHBoxLayout()
    row.addWidget(QLabel(title))
    mode = MenuSelectButton(placeholder)
    mode.addItems(["Auto", "Manual"])
    mode.setCurrentText("Auto")
    mode.setEnabled(False)
    row.addWidget(mode, 0)
    limits = []
    for label in ("Min", "Max"):
        control = QDoubleSpinBox()
        control.setDecimals(6)
        control.setRange(-1e30, 1e30)
        control.setEnabled(False)
        row.addWidget(QLabel(label))
        row.addWidget(control, 1)
        limits.append(control)
    log = QCheckBox("Log")
    log.setEnabled(False)
    row.addWidget(log, 0)
    button = QPushButton(button_text)
    button.setEnabled(False)
    button.clicked.connect(reset)
    row.addWidget(button, 0)
    layout.addLayout(row)
    return mode, *limits, log, button


def _inputs(panel, root):
    panel.ctrl_widget = QWidget()
    ctrl_layout = QVBoxLayout(panel.ctrl_widget)
    ctrl_layout.setContentsMargins(0, 0, 0, 0)
    ctrl_layout.setSpacing(6)

    top = QHBoxLayout()
    top.addWidget(QLabel("Y(Left):"))
    panel.y_combos = [MenuSelectButton("Select Y"), MenuSelectButton("Select Y"), MenuSelectButton("Select Y")]
    for cb in panel.y_combos:
        cb.setEnabled(False)
        cb.setMinimumWidth(160)
        top.addWidget(cb, 1)

    panel.btn_clear_left = QPushButton("Clear L")
    panel.btn_clear_left.setEnabled(False)
    panel.btn_clear_left.clicked.connect(panel.clear_left)
    top.addWidget(panel.btn_clear_left)

    panel.plot_btn = PrimaryPushButton("Plot")
    panel.plot_btn.setEnabled(False)
    panel.plot_btn.clicked.connect(panel.plot)
    top.addWidget(panel.plot_btn)
    ctrl_layout.addLayout(top)

    top2 = QHBoxLayout()
    top2.addWidget(QLabel("Y2(Right):"))
    panel.y2_combos = [MenuSelectButton("Select Y2"), MenuSelectButton("Select Y2"), MenuSelectButton("Select Y2")]
    for cb in panel.y2_combos:
        cb.setEnabled(False)
        cb.setMinimumWidth(160)
        top2.addWidget(cb, 1)

    panel.btn_clear_right = QPushButton("Clear R")
    panel.btn_clear_right.setEnabled(False)
    panel.btn_clear_right.clicked.connect(panel.clear_right)
    top2.addWidget(panel.btn_clear_right)
    ctrl_layout.addLayout(top2)

    _range(panel, ctrl_layout)
    (panel.left_scale_mode, panel.left_ymin, panel.left_ymax, panel.left_log,
     panel.btn_reset_left_scale) = _scale_row(
        ctrl_layout, "Left Y Scale:", "Left mode", "Reset L", panel.reset_left_scale)
    (panel.right_scale_mode, panel.right_ymin, panel.right_ymax, panel.right_log,
     panel.btn_reset_right_scale) = _scale_row(
        ctrl_layout, "Right Y2 Scale:", "Right mode", "Reset R", panel.reset_right_scale)
    panel.left_scale_mode.selectionChanged.connect(lambda _: panel._update_scale_enable_state())
    panel.right_scale_mode.selectionChanged.connect(lambda _: panel._update_scale_enable_state())

    root.addWidget(panel.ctrl_widget)
    panel.ctrl_widget.setVisible(False)


def arrange_graphs(grid: QGridLayout, areas: list[PlotArea], cols: int) -> None:
    while grid.count():
        item = grid.takeAt(0)
        w = item.widget()
        if w is not None:
            grid.removeWidget(w)
            w.setParent(None)

    n = len(areas)
    if n == 0:
        return

    for r in range(50):
        grid.setRowStretch(r, 0)
    for c in range(5):
        grid.setColumnStretch(c, 0)

    rows = (n + cols - 1) // cols
    for i, area in enumerate(areas):
        r = i // cols
        c = i % cols
        grid.addWidget(area.widget, r, c)

    for r in range(rows):
        grid.setRowStretch(r, 1)
    for c in range(cols):
        grid.setColumnStretch(c, 1)
