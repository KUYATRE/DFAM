"""Charts and verified source windows for the Heater Life performance page."""

from datetime import datetime, timedelta
from types import SimpleNamespace

from PySide6.QtCharts import QChart, QChartView, QDateTimeAxis, QScatterSeries, QAreaSeries, QLineSeries
from PySide6.QtCore import QDateTime, Qt, QPointF
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QMessageBox

from fluent_ui import FluentComboBox
from heater_charts import axis, add_line, trace_chart
from heater_forecast import seconds


def performance_chart(points, selected, dates, eol, select):
    chart = QChart()
    chart.legend().setAlignment(Qt.AlignBottom)
    current = points[selected]
    # Hours restart on replacement, so restrict that axis to a single cycle.
    indices = [i for i, p in enumerate(points[: selected + 1]) if dates or p["epoch"] == current["epoch"]]
    xs = {i: seconds(points[i]["end"]) * 1000 if dates else points[i]["hours"] for i in indices}
    end = xs[selected]
    remaining = current["days"] if dates else current["rul"]
    future = end + (remaining or 0) * (86400000 if dates else 1)
    if dates:
        x = QDateTimeAxis()
        x.setFormat("yy-MM-dd")
        x.setTitleText("Run 종료일")
        x.setRange(
            QDateTime.fromMSecsSinceEpoch(int(min(xs.values())), Qt.UTC),
            QDateTime.fromMSecsSinceEpoch(int(max(future, min(xs.values()) + 1000)), Qt.UTC),
        )
        chart.addAxis(x, Qt.AlignBottom)
    else:
        x = axis(chart, "로그 기반 관측 가동 시간 (hr)", Qt.AlignBottom, 0, max(future, 0.01))
    values = [points[i]["hpi"] for i in indices if points[i]["hpi"] is not None] + [eol, 100]
    low, high = min(values) - 5, max(values) + 5
    y = axis(chart, "HPI (%)", Qt.AlignLeft, low, high)
    left = min(xs.values()) if dates else 0
    for name, v, color in (("초기", 100, "#668597"), ("EOL", eol, "#cc4e46")):
        add_line(chart, x, y, name, color, [(left, v), (future, v)], dashed=True)
    valid = [i for i in indices if points[i]["hpi"] is not None]
    scatter = QScatterSeries()
    scatter.setName("Raw HPI")
    scatter.setMarkerSize(9)
    scatter.setColor(QColor("#168c96"))
    scatter.replace([QPointF(xs[i], points[i]["hpi"]) for i in valid])
    scatter.clicked.connect(
        lambda pt: select(min(valid, key=lambda i: abs(xs[i] - pt.x()) + abs(points[i]["hpi"] - pt.y())))
    )
    chart.addSeries(scatter)
    scatter.attachAxis(x)
    scatter.attachAxis(y)

    def marker(pos, title, color):
        add_line(chart, x, y, title, color, [(pos, low), (pos, high)], dashed=True)

    epochs = {}
    markers = set()
    for i in indices:
        p = points[i]
        segment = epochs.setdefault(p["epoch"], [])
        if p["ewma"] is not None:
            segment.append((xs[i], p["ewma"]))
        if p["epoch"] and (i == indices[0] or points[i - 1]["epoch"] != p["epoch"]):
            marker(seconds(p["epoch"]) * 1000 if dates else 0, "교체", "#9751af")
        if p.get("acquired") or (i and points[i - 1]["version"] != p["version"]):
            markers.add(xs[i])
    for segment in epochs.values():
        if segment:
            add_line(chart, x, y, "EWMA", "#e58b30", segment)
    for pos in sorted(markers):
        marker(pos, "기준 변경", "#91833c")
    marker(end, "현재", "#698091")
    if current["dr"] is not None:
        fit = [
            (xs[i], current["fitted"] + current["dr"] * (points[i]["hours"] - current["hours"]) / 1000)
            for i in indices
            if points[i]["epoch"] == current["epoch"] and points[i]["independent"]
        ]
        add_line(chart, x, y, "회귀", "#326bc3", fit)
    if future > end:
        start = current["fitted"]
        delta = 2 * current["se"] * current["rul"] / 1000
        # QAreaSeries does not own its boundary series. Keep them alive with the chart.
        upper, lower = QLineSeries(chart), QLineSeries(chart)
        for series, offset in ((upper, delta), (lower, -delta)):
            series.append(end, start)
            series.append(future, eol + offset)
        area = QAreaSeries(upper, lower)
        area.setColor(QColor(62, 129, 220, 45))
        area.setName("기울기 ±2 SE")
        chart.addSeries(area)
        area.attachAxis(x)
        area.attachAxis(y)
        add_line(chart, x, y, "예측", "#326bc3", [(end, start), (future, eol)], dashed=True)
        marker(future, "예상 한계", "#cf5836")
    return chart


def show_trace(host, source, zone, windows):
    if not windows:
        QMessageBox.information(host, "분석창", "선택한 조건의 원본 창이 없습니다.")
        return
    row = SimpleNamespace(
        zone=zone,
        tube=source["location"],
        path=source["path"],
        stamp=source["stamp"],
        tag_signature="performance",
    )
    try:
        trace = host.verified_trace(row)
    except (ValueError, OSError) as exc:
        QMessageBox.warning(host, "원본 확인", str(exc))
        return
    dialog = QDialog(host)
    dialog.setWindowTitle(f"{row.path} · {zone}")
    dialog.resize(980, 560)
    layout = QVBoxLayout(dialog)
    choice = FluentComboBox()
    for w in windows:
        at = datetime.fromisoformat(source["start"]) + timedelta(seconds=w["begin"])
        choice.addItem(f"{at} · {w['step']} · MV {w['mv']:.2f}% · {w['tc']:.2f}°C · {w['rate']:.3f}°C/min")
    layout.addWidget(choice)
    view = QChartView()
    layout.addWidget(view)
    evidence = QLabel()
    layout.addWidget(evidence)

    def plot(i):
        w = windows[i]
        host.set_chart(view, trace_chart(trace, row, host.cfg.max_gap, w))
        evidence.setText(
            f"MV {w['mv_min']:g}~{w['mv_max']:g}% · K {w['k']:.5f} °C/min/%p · "
            f"R² {w['fit']:.4f} · {w['count']} samples · {w['begin']:g}~{w['end']:g}s"
        )

    choice.currentIndexChanged.connect(plot)
    plot(0)
    dialog.exec()
