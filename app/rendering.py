"""Populate Qt Charts from prepared samples and explicit axis ranges."""

import pandas as pd
from PySide6.QtCharts import QDateTimeAxis, QLineSeries, QScatterSeries, QValueAxis
from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog

from app.chart_widgets import chart_colors
from app.plot_area import PlotArea
from app.plot_dialogs import YScaleDialog
from process_logs.comparison import comparison_series, short_label
from process_logs.plot_data import finite_samples


def line_colors():
    used = set()
    for color in chart_colors():
        if color not in used:
            used.add(color)
            yield QColor(color)


def add_series(area: PlotArea, x_axis, y_axis, series_list, name, color, xs, ys):
    series = QLineSeries()
    series.setName(name)
    pen = series.pen()
    pen.setWidthF(1.6)
    pen.setColor(color)
    series.setPen(pen)
    series.replaceNp(xs, ys)
    area.chart.addSeries(series)
    series.attachAxis(x_axis)
    series.attachAxis(y_axis)
    series_list.append(series)


def _create_axes(area: PlotArea, start, end):
    chart = area.chart
    if isinstance(start, QDateTime):
        ax_x = QDateTimeAxis()
        ax_x.setFormat("MM-dd HH:mm")
        ax_x.setTitleText("")
        ax_x.setTickCount(6)
        ax_x.setRange(start, end)
        area.axis_x_dt = ax_x
        chart.addAxis(ax_x, Qt.AlignBottom)
    else:
        ax_x = QValueAxis()
        ax_x.setTitleText("")
        ax_x.setRange(start, end)
        ax_x.setTickCount(6)
        area.axis_x_num = ax_x
        chart.addAxis(ax_x, Qt.AlignBottom)

    ax_l = QValueAxis()
    ax_l.setTitleText("")
    ax_l.setTickCount(6)
    area.axis_y_left = ax_l
    chart.addAxis(ax_l, Qt.AlignLeft)

    ax_r = QValueAxis()
    ax_r.setTitleText("")
    ax_r.setTickCount(6)
    area.axis_y_right = ax_r
    chart.addAxis(ax_r, Qt.AlignRight)

    return ax_x, ax_l, ax_r


def _render_side(area, frame, x_axis, axis, side, columns, series, colors, manual):
    bounds = []
    for column in columns:
        samples = finite_samples(frame, column)
        if samples.empty:
            continue
        add_series(area, x_axis, axis, series, f"{side}:{column}", next(colors),
                   frame.loc[samples.index, "_x"].to_numpy(dtype="float64"),
                   samples.to_numpy(dtype="float64"))
        bounds.extend((float(samples.min()), float(samples.max())))
    if bounds:
        low, high = min(bounds), max(bounds)
        axis.setRange(low, high if high > low else low + 1.0)
        axis.applyNiceNumbers()
    if manual is not None and manual[0] != manual[1]:
        axis.setRange(*sorted(manual))


def _render_alarms(area, ax_l, details):
    y_marker = ax_l.min() + (ax_l.max() - ax_l.min()) * 0.02

    alarm = QScatterSeries()
    alarm.setName("Alarm")
    alarm.setMarkerShape(QScatterSeries.MarkerShapeCircle)
    alarm.setMarkerSize(10.0)
    alarm.setColor(QColor("red"))
    alarm.setBorderColor(QColor("black"))

    area.chart.addSeries(alarm)
    alarm.attachAxis(area.axis_x_dt)
    alarm.attachAxis(ax_l)

    area.alarm_series = alarm
    area._alarm_map.clear()
    for ms, rows in details.items():
        alarm.append(ms, y_marker)
        area._alarm_map[ms] = rows.copy()
    alarm.hovered.connect(area.on_alarm_hovered)


def render_plot(area: PlotArea, title: str, frame: pd.DataFrame, start, end,
                left_range, right_range, alarms) -> None:
    area.clear()
    left = [c for c in area.left_cols if c in frame.columns]
    right = [c for c in area.right_cols if c in frame.columns]
    area.titlebar.setText(title)
    if not left and not right:
        return

    area.chart.setTitle("")
    area.chart.legend().setVisible(True)
    x_axis, left_axis, right_axis = _create_axes(area, start, end)
    colors = line_colors()
    _render_side(area, frame, x_axis, left_axis, "L", left, area.left_series, colors, left_range)
    _render_side(area, frame, x_axis, right_axis, "R", right, area.right_series, colors, right_range)
    if alarms:
        _render_alarms(area, left_axis, alarms)
    area.view._layout_bands()
    area.update_reference_lines()


def edit_compare_scale(parent, area: PlotArea, side: str):
    ax = area.axis_y_left if side == "left" else area.axis_y_right
    if ax is None:
        return

    cur_mode = "Auto"
    cur_ymin = float(ax.min())
    cur_ymax = float(ax.max())
    cur_is_log = False

    dlg = YScaleDialog(
        title=("Left Y Scale (Compare)" if side == "left" else "Right Y2 Scale (Compare)"),
        mode=cur_mode,
        ymin=cur_ymin,
        ymax=cur_ymax,
        is_log=cur_is_log,
        parent=parent,
    )
    if dlg.exec() != QDialog.Accepted:
        return

    mode, ymin, ymax, _is_log = dlg.values()

    if mode == "Manual":
        if ymin == ymax:
            return
        if ymin > ymax:
            ymin, ymax = ymax, ymin
        ax.setRange(float(ymin), float(ymax))
    else:
        ymin2, ymax2 = None, None
        series_list = area.left_series if side == "left" else area.right_series
        for s in series_list:
            try:
                pts = s.points()
            except Exception:
                continue
            for p in pts:
                y = float(p.y())
                ymin2 = y if ymin2 is None else min(ymin2, y)
                ymax2 = y if ymax2 is None else max(ymax2, y)

        if ymin2 is None or ymax2 is None:
            return
        if ymin2 == ymax2:
            ymax2 = ymin2 + 1.0
        ax.setRange(float(ymin2), float(ymax2))
        ax.applyNiceNumbers()
    return


def render_comparison(area: PlotArea, paths, x_mode, y_cols, step_txt, tube_labels) -> int:
    area.compare_x_mode = x_mode

    chart = area.chart
    chart.legend().setVisible(True)

    ax_x = QValueAxis()
    ax_x.setTickCount(6)
    ax_x.setTitleText("Elapsed (s)" if "Elapsed" in x_mode else "Index")
    area.axis_x_num = ax_x
    chart.addAxis(ax_x, Qt.AlignBottom)

    ax_l = QValueAxis()
    ax_l.setTickCount(6)
    area.axis_y_left = ax_l
    chart.addAxis(ax_l, Qt.AlignLeft)

    colors = line_colors()
    bounds = []
    plotted_files = set()
    step_names = set()
    for path, column, xs, ys in comparison_series(paths, x_mode, y_cols, step_txt, step_names):
        bounds.append((float(xs.min()), float(xs.max()), float(ys.min()), float(ys.max())))
        step_tag = f" | Step={step_txt}" if step_txt else ""
        label = tube_labels[path] if tube_labels else short_label(path.name)
        add_series(area, ax_x, ax_l, area.left_series, f"{label}{step_tag} | {column}",
                   next(colors), xs.to_numpy(), ys.to_numpy())
        plotted_files.add(path)

    if not plotted_files:
        return 0
    global_xmin = min(b[0] for b in bounds)
    global_xmax = max(b[1] for b in bounds)
    global_ymin = min(b[2] for b in bounds)
    global_ymax = max(b[3] for b in bounds)
    ax_x.setRange(global_xmin, global_xmax)
    if global_ymin is None or global_ymax is None:
        global_ymin, global_ymax = 0.0, 1.0
    if global_ymin == global_ymax:
        global_ymax = global_ymin + 1.0
    ax_l.setRange(global_ymin, global_ymax)
    ax_l.applyNiceNumbers()

    step_name_tag = ""
    if step_txt and step_names:
        if len(step_names) == 1:
            step_name_tag = f" | {next(iter(step_names))}"
        else:
            step_name_tag = " | (multiple step names)"

    area.titlebar.setText(
        f"COMPARE ({'Δt' if 'Elapsed' in x_mode else 'Index'})"
        + (f" | Step={step_txt}" if step_txt else "")
        + step_name_tag
    )
    area.view._layout_bands()

    area.compare_active = True
    area.compare_full_xmin = float(global_xmin)
    area.compare_full_xmax = float(global_xmax)

    return len(plotted_files)
