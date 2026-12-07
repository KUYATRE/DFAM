"""Trend and time-aligned process evidence for a selected heating window."""

import numpy as np
from PySide6.QtCharts import QChart, QLineSeries, QScatterSeries, QValueAxis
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
    selected_points = []
    applied = set()
    for i, a in enumerate(items, 1):
        ref = a.reference
        value = getattr(a.row, metric)
        if ref and a.row.start in ref["starts"] and value is not None:
            selected_points.append(QPointF(i, float(value)))
        if ref and a.baseline and a.baseline["id"] == ref["id"] and ref["id"] not in applied:
            add_line(chart, x, y, f"적용 시작 #{ref['id']}", "#855b15", [(i, lo - pad), (i, hi + pad)], dashed=True)
            applied.add(ref["id"])
    if selected_points:
        points = QScatterSeries()
        points.setName("기준선 선정 Run")
        points.setMarkerSize(9)
        points.setColor(QColor("#087647"))
        points.replace(selected_points)
        chart.addSeries(points)
        points.attachAxis(x)
        points.attachAxis(y)
    if selected in items:
        n = items.index(selected) + 1
        add_line(chart, x, y, "선택 Run", "#586777", [(n, lo - pad), (n, hi + pad)], dashed=True)
    return chart


def trace_chart(trace, row, max_gap, window=None):
    frame, _, zones, times, _ = trace
    chart = QChart()
    chart.legend().setAlignment(Qt.AlignBottom)
    spec = zones.get(row.zone, {})
    sec = (times - times.iloc[0]).dt.total_seconds().to_numpy()
    lo, hi = 0, float(sec[-1])
    if window is not None:
        margin = max(10, (window["end"] - window["begin"]) * 0.25)
        lo, hi = max(lo, window["begin"] - margin), min(hi, window["end"] + margin)
    indices = np.flatnonzero((sec >= lo) & (sec <= hi))
    gap_id = np.r_[0, np.cumsum(np.diff(sec) > max_gap)]
    if indices.size > 4000:
        indices = indices[np.linspace(0, len(indices) - 1, 4000).astype(int)]
    data = {k: vector(frame, spec, k)[indices] for k in ("spike", "pv", "sv", "mv")}
    temps = np.r_[data["spike"], data["pv"], data["sv"]]
    temps = temps[np.isfinite(temps)]
    low, high = (min(temps) - 2, max(temps) + 2) if len(temps) else (0, 100)
    x = axis(chart, "Run 시작 후 시간 (s)", Qt.AlignBottom, lo, hi)
    y = axis(chart, "온도 (°C)", Qt.AlignLeft, low, high)
    output = axis(chart, "MV (%)", Qt.AlignRight, 0, 100)
    for role, name, color in [
        ("spike", "Spike TC", "#007a8c"),
        ("pv", "Profile PV (참고)", "#73839b"),
        ("sv", "SV (참고)", "#a23f60"),
        ("mv", "MV", "#b56b10"),
    ]:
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
                if points and role in ("sv", "mv"):
                    points.append((t, points[-1][1]))
                points.append((t, v))
    if window is not None:
        for name, t in [("분석창 시작", window["begin"]), ("분석창 종료", window["end"])]:
            add_line(chart, x, y, name, "#586777", [(t, low), (t, high)], dashed=True)
    return chart


def reference_duration(trace, row, window, cfg):
    frame, fields, zones, ticks, bad = trace
    label = f"참고 Profile PV {cfg.ref_low:g}→{cfg.ref_high:g}°C · "
    if window is None:
        return label + "선택한 분석창 없음"
    sec = (ticks - ticks.iloc[0]).dt.total_seconds().to_numpy()
    i = int(np.searchsorted(sec, window["begin"], side="right") - 1)
    columns = [fields[k] for k in ("stepno", "stepname") if k in fields and frame[fields[k]].notna().any()]
    if not columns:
        return "Spike TC 분석창 Step 미확인 · " + label + "Step 미확인"
    steps = frame[columns].fillna("")
    # Match the inclusive timestamp bounds used for the Spike TC regression samples.
    first = int(np.searchsorted(sec, window["begin"]))
    stop = int(np.searchsorted(sec, window["end"], side="right"))
    sequence = steps.iloc[first:stop]
    changes = sequence.loc[sequence.ne(sequence.shift()).any(axis=1)]
    labels = [
        " ".join(str(v).strip() for v in values if str(v).strip()) or "미확인"
        for values in changes.itertuples(index=False, name=None)
    ]
    label = "Spike TC 분석창 Step " + " → ".join(labels) + "\n" + label
    same = steps.eq(steps.iloc[i]).all(axis=1).to_numpy()
    edges = np.flatnonzero(np.diff(np.r_[False, same, False])).reshape(-1, 2)
    a, b = next((a, b) for a, b in edges if a <= i < b)
    pv = vector(frame, zones.get(row.zone, {}), "pv")[a:b]
    t = sec[a:b]
    if not np.isfinite(pv).any():
        return label + "PV 누락"
    begin = None
    for level in (cfg.ref_low, cfg.ref_high):
        hits = np.flatnonzero((pv[:-1] <= level) & (pv[1:] >= level) & (np.diff(pv) > 0))
        times = [t[j] + (level - pv[j]) * (t[j + 1] - t[j]) / (pv[j + 1] - pv[j]) for j in hits]
        hit = next((v for v in times if begin is None or v > begin), None)
        if hit is None:
            return label + ("시작 통과 미확인" if begin is None else "목표 미도달")
        if begin is None:
            begin = hit
    intervals = (t[:-1] < hit) & (t[1:] > begin)
    if (
        (np.diff(t)[intervals] > cfg.max_gap).any()
        or not np.isfinite(pv[:-1][intervals] + pv[1:][intervals]).all()
        or any(lo <= hit and hi >= begin for lo, hi in bad)
    ):
        return label + "구간 결측·시간 이상"
    return label + f"선택 Step 도달시간 {hit - begin:.2f}초"
