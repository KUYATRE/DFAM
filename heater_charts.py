"""Trend and time-aligned process evidence for a selected heating window."""

import numpy as np
from PySide6.QtCharts import QChart, QLineSeries, QValueAxis
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPen

from heater_baseline import METRICS
from heater_life import vector


def axis(chart, title, alignment, lo, hi):
    obj = QValueAxis()
    obj.setTitleText(title)
    if hi <= lo:
        hi = lo + 1
    obj.setRange(float(lo), float(hi))
    chart.addAxis(obj, alignment)
    return obj


def add_line(chart, x, y, name, color, pairs, markers=False, dashed=False):
    series = QLineSeries()
    series.setName(name)
    pen = QPen(QColor(color))
    pen.setWidthF(1.7)
    if dashed:
        pen.setStyle(Qt.DashLine)
    series.setPen(pen)
    series.replace([QPointF(float(a), float(b)) for a, b in pairs])
    series.setPointsVisible(markers)
    chart.addSeries(series)
    series.attachAxis(x)
    series.attachAxis(y)


def trend_chart(items, metric, selected):
    chart = QChart()
    chart.legend().setAlignment(Qt.AlignBottom)
    title = METRICS[metric]
    streams = [
        ("실측", "#007a8c", [getattr(a.row, metric) for a in items]),
        ("EWMA", "#c16518", [a.ewma.get(metric) for a in items]),
        (
            "정상 기준",
            "#8755a6",
            [a.baseline["stats"].get(metric, {}).get("center") if a.baseline else None for a in items],
        ),
    ]
    vals = [v for _, _, values in streams for v in values if v is not None]
    lo, hi = (min(vals), max(vals)) if vals else (0, 1)
    pad = max(0.1, (hi - lo) * 0.12)
    x = axis(chart, "시간순 Run", Qt.AlignBottom, 1, max(2, len(items)))
    x.setLabelFormat("%.0f")
    y = axis(chart, title, Qt.AlignLeft, lo - pad, hi + pad)
    for name, color, values in streams:
        segment = []
        shown = False
        for i, v in enumerate([*values, None], 1):
            if v is not None:
                segment.append((i, v))
            elif segment:
                add_line(chart, x, y, name, color, segment, True)
                if shown:
                    chart.legend().markers()[-1].setVisible(False)
                segment = []
                shown = True
    if selected in items:
        n = items.index(selected) + 1
        add_line(chart, x, y, "선택 Run", "#586777", [(n, lo - pad), (n, hi + pad)], dashed=True)
    return chart


def trace_chart(trace, row, max_gap):
    frame, _, zones, times, _ = trace
    chart = QChart()
    chart.legend().setAlignment(Qt.AlignBottom)
    spec = zones.get(row.zone, {})
    sec = (times - times.iloc[0]).dt.total_seconds().to_numpy()
    lo, hi = 0, float(sec[-1])
    if row.begin_s is not None:
        margin = max(10, (row.end_s - row.begin_s) * 0.25)
        lo, hi = max(lo, row.begin_s - margin), min(hi, row.end_s + margin)
    indices = np.flatnonzero((sec >= lo) & (sec <= hi))
    gap_id = np.r_[0, np.cumsum(np.diff(sec) > max_gap)]
    if indices.size > 4000:
        indices = indices[np.linspace(0, len(indices) - 1, 4000).astype(int)]
    data = {k: vector(frame, spec, k)[indices] for k in ("pv", "sv", "mv")}
    temps = np.r_[data["pv"], data["sv"]]
    temps = temps[np.isfinite(temps)]
    low, high = (min(temps) - 2, max(temps) + 2) if len(temps) else (row.low - 2, row.high + 2)
    x = axis(chart, "Run 시작 후 시간 (s)", Qt.AlignBottom, lo, hi)
    y = axis(chart, "온도 (°C)", Qt.AlignLeft, low, high)
    output = axis(chart, "MV (%)", Qt.AlignRight, 0, 100)
    for role, name, color in [("pv", "Profile PV", "#007a8c"), ("sv", "SV", "#a23f60"), ("mv", "MV", "#b56b10")]:
        points = []
        first = True
        for i, v in enumerate(np.append(data[role], np.nan)):
            new_segment = 0 < i < len(indices) and gap_id[indices[i - 1]] != gap_id[indices[i]]
            if points and (new_segment or not np.isfinite(v)):
                add_line(chart, x, output if role == "mv" else y, name, color, points, len(points) == 1)
                if not first:
                    chart.legend().markers()[-1].setVisible(False)
                first = False
                points = []
            if np.isfinite(v):
                t = sec[indices[i]]
                if points and role != "pv":
                    points.append((t, points[-1][1]))
                points.append((t, v))
    if row.begin_s is not None:
        for name, t in [("구간 시작", row.begin_s), ("목표 도달" if row.reached else "관측 종료", row.end_s)]:
            add_line(chart, x, y, name, "#586777", [(t, low), (t, high)], dashed=True)
    return chart
