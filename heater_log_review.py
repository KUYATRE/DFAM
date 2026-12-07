"""Review the measured records and recipe boundaries behind one Spike TC response."""

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout

from heater_life import boat_steps, vector
from heater_widgets import button, populate, table


def low_response_windows(items, root, opened=None):
    return [
        (a, i)
        for a in reversed(items)
        if opened is None or root / a.row.path == opened
        for i, w in enumerate(a.row.windows)
        if 70 <= w["mv_min"] <= w["mv_max"] <= 90 and w["rate"] < 1
    ]


def window_evidence(trace, row, window):
    frame, fields, zones, ticks, _ = trace
    sec = (ticks - ticks.iloc[0]).dt.total_seconds().to_numpy()
    begin, end = window["begin"], window["end"]
    first, stop = np.searchsorted(sec, begin), np.searchsorted(sec, end, side="right")
    left = max(0, np.searchsorted(sec, begin, side="right") - 1)
    x = sec[first:stop]
    spec = zones[row.zone]
    y = vector(frame, spec, "spike")[first:stop]
    mv = vector(frame, spec, "mv")[first:stop]
    if len(x) < 2 or not np.isfinite(y).all():
        raise ValueError("원본의 유효 Spike TC 샘플 부족 · 새로 고침 필요")
    rate = np.polynomial.polynomial.polyfit((x - x[0]) / 60, y, 1)[1]
    matches = len(x) == window["count"] and np.isclose(rate, window["rate"], rtol=1e-8, atol=1e-8)
    boat = boat_steps(frame, fields)
    markers = None if boat.markers is None else boat.markers.iloc[left:stop]

    def included(marker, boundary):
        if markers is not None and markers.eq(marker).any():
            return "포함"
        if boundary is None:
            return "미확인 (Run에 기록 없음)"
        if markers is not None and markers.eq("").any():
            return "미확인 (Step 이름 결측)"
        return "미포함"

    def raw_value(role, idx):
        if role not in fields:
            return "—"
        value = frame[fields[role]].iat[idx]
        return "—" if pd.isna(value) or not str(value).strip() else str(value).strip()

    def boundary(idx):
        if idx is None:
            return "미확인"
        return f"{ticks.iloc[idx]} · Step {raw_value('stepno', idx)} {raw_value('stepname', idx)}"

    records = ticks.attrs["source_records"]
    rows = [
        (
            records[i],
            str(ticks.iloc[i]),
            f"{sec[i]:g}",
            raw_value("stepno", i),
            raw_value("stepname", i),
            str(frame[spec["spike"]].iat[i]),
            str(frame[spec["mv"]].iat[i]),
        )
        for i in range(first, stop)
    ]
    if boat.out is not None and end >= sec[boat.out]:
        bounds = "Boat Out 진입 또는 이후 포함"
    elif boat.start is None:
        bounds = boat.issue
    elif begin < sec[boat.start]:
        bounds = "Boat In 다다음 Step 시작 이전 포함"
    elif boat.out is None:
        bounds = "허용 시작 이후 · Boat Out 종료 경계 미기록"
    else:
        bounds = "허용 시작 이상 · Boat Out 진입 전"
    clock = ticks.iloc[0]
    details = [
        f"설정 분석 Step {row.analysis_step}" if row.analysis_step is not None else "분석 Step 설정 미기록",
        f"분석창 {clock + pd.to_timedelta(begin, unit='s')} ~ {clock + pd.to_timedelta(end, unit='s')} · {len(x)}샘플",
        f"Boat In {included('boatin', boat.entry)} · Boat Out {included('boatout', boat.out)} · {bounds}",
        f"Boat In 진입  {boundary(boat.entry)}\n허용 시작 (다다음 Step)  {boundary(boat.start)}\nBoat Out 진입  {boundary(boat.out)}",
        f"Spike TC {y[0]:g} → {y[-1]:g}°C (실측 변화 {y[-1] - y[0]:+.3f}°C) · 회귀 샘플 MV {mv.min():g}~{mv.max():g}%",
        f"분석창 저장값 {window['rate']:.5f} / 원본 재계산 {rate:.5f}°C/min · "
        + ("샘플 수·기울기 일치" if matches else "저장값과 불일치 · 새로 고침 후 확인"),
    ]
    if window.get("power") is not None:
        details.append(f"창 평균 실측 전력 {window['power']:g} kW")
    return (
        "\n".join(details),
        [
            "CSV 데이터 순번",
            "시각",
            "Run 경과 (초)",
            fields.get("stepno", "Step 번호"),
            fields.get("stepname", "Step 이름"),
            spec["spike"],
            spec["mv"],
        ],
        rows,
    )


def selectable(text):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    label.setWordWrap(True)
    label.setText(text)
    return label


def show_window_log(parent, path, row, trace, window):
    summary, headers, records = window_evidence(trace, row, window)
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"분석에 사용한 로그 · {row.tube} · {row.zone}")
    dialog.resize(950, 630)
    layout = QVBoxLayout(dialog)
    layout.addWidget(selectable(str(path)))
    layout.addWidget(selectable(summary))
    view = table(headers)
    populate(view, records)
    layout.addWidget(view)
    button(layout, "닫기", dialog.accept)
    dialog.exec()


def choose_low_response(parent, matches, scope):
    dialog = QDialog(parent)
    dialog.setWindowTitle("저상승률 분석 로그")
    dialog.resize(1030, 550)
    layout = QVBoxLayout(dialog)
    layout.addWidget(
        selectable(f"{scope} · 분석창 실측 MV 70~90% · Spike TC 상승률 1°C/min 미만 · {len(matches)}개 창")
    )
    view = table(["실제 Run 시작", "Tube", "Zone", "Run 경과 (초)", "실측 MV (%)", "상승률 (°C/min)", "원본 로그"])
    records = []
    for assessment, i in matches:
        row = assessment.row
        w = row.windows[i]
        records.append(
            (
                row.start,
                row.tube,
                row.zone,
                f"{w['begin']:g}~{w['end']:g}",
                f"{w['mv_min']:g}~{w['mv_max']:g}",
                f"{w['rate']:.5f}",
                row.path,
            )
        )
    populate(view, records)
    layout.addWidget(view)
    view.cellDoubleClicked.connect(lambda *_: dialog.accept())
    button(layout, "선택한 분석창 확인", dialog.accept).setEnabled(bool(matches))
    if matches:
        view.selectRow(0)
    button(layout, "닫기", dialog.reject)
    if dialog.exec() and view.currentRow() >= 0:
        return matches[view.currentRow()]
    return None
