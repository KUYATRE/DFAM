"""Heater Life overview, point-in-time trend and evidence selection."""

from collections import Counter
from contextlib import closing

from PySide6.QtCharts import QChartView
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSplitter, QTabWidget, QVBoxLayout, QWidget
from qfluentwidgets import PlainTextEdit, StrongBodyLabel

from fluent_ui import FluentComboBox
from heater_baseline import connect
from heater_health_map import HealthMap, delta_text
from heater_matrix_view import MatrixView, fmt
from heater_measurements import Policy
from heater_performance import load_table, zone_cells
from heater_performance_charts import performance_chart, show_trace
from heater_widgets import table, populate, button

COLORS = {
    "Normal": "#219368",
    "Attention": "#bd8618",
    "Warning": "#dc6c17",
    "Critical": "#d63d45",
    "EOL Reached": "#c53c85",
    "Insufficient Data": "#87939e",
}


def explain(point, run, zone, policy):
    p = point
    notes = [
        f"{p['state']} · {p['baseline']} #{p['version']} · {p['forecast']} · {p['confidence']}",
        *p["warnings"],
        f"{run.recipe} · ID {run.recipe_id or '—'} · Rev {run.revision or '미확인'} · "
        f"{'기준과 동일' if p['same'] else '기준과 다름/미확인'} · {run.issue or '종료 확인'}",
        f"{run.path} · 교체 기준 {p['epoch'] or '최초 관측'}",
        f"유효 {p['count']}창 · 기준 없음 {p['missing']}창 · {len(p['ratios'])} Cell · "
        f"HPI MAD {fmt(p['mad'])} · 매칭 {fmt(p['match'])}%",
        f"EWMA {fmt(p['ewma'])}% · α {policy.alpha:g} · EOL {policy.eol:g}% · "
        f"Run HHI {fmt(p['run_hhi'])}% · HHI 원값 {fmt(p['hhi_raw'])}%",
        f"회귀 {p['n']} Run / {p['span']:.2f} hr · MAD 이탈 {p['outliers']} · 공통 DR {fmt(p.get('common_dr'))}",
        f"시범 기준 {policy.min_runs} Run · {policy.min_hours:g} hr · 매칭 {policy.min_match:g}% · "
        f"커버리지 {policy.coverage:g}% · 장기 외삽 {policy.extrapolation:g}배",
        "자료 부족 시 Insufficient Data · 위험 사유 0/1/2개 이상 High/Medium/Low · 조건 변화·기울기 불확실 Low",
        f"추세 HPI {fmt(p.get('fitted'))} · DR 표준오차 {fmt(p.get('se'))} · "
        f"R² {fmt(p.get('r2'))} · 잔차 {fmt(p.get('residual'))}",
        f"로그 기반 관측 {p['hours']:.3f} hr · 최근 커버리지 {p['coverage']:.1f}% · {fmt(p['daily'])} hr/일",
        "현재 추세 기반 예상 성능 한계 도달일 " + (p["date"] or "보류"),
        "Tube 1 개체차·Recipe 열부하·미기록 Idle 영향 가능. 기준은 Cell당 한 Run이며 정상 변동 검증은 제한적입니다.",
        "MV는 출력 지령입니다. HHI는 성능 여유이며 EOL은 시범값입니다.",
        f"제외 {run.zones[zone]['excluded']}",
    ]
    if p["hpi"] is not None:
        notes.insert(1, f"기준 대비 승온 속도 {delta_text(p['hpi'])} · 여유 소진 {100 - p['hhi']:.2f}%")
    if p["crossing"]:
        notes.insert(1, "교체 시각을 걸친 Run · 성능 평가 제외")
    if p["abnormal"]:
        for w in run.zones[zone]["windows"]:
            if w["rate"] <= 0:
                notes.append(f"⚠ {w['begin']:g}초 · {w['step']} · MV {w['mv']:.2f}% · {w['rate']:.4f} °C/min")
    return "\n".join(notes)


class PerformancePage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host, self.report = host, None
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.recipe = FluentComboBox()
        self.recipe.setMaximumWidth(225)
        self.recipe.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.recipe)
        self.mode = FluentComboBox()
        self.mode.addItems(["현재 기준 재분석", "당시 기준 · 최초 저장"])
        self.mode.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.mode)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        bar.addWidget(self.summary, 1)
        split = QSplitter(Qt.Vertical)
        layout.addWidget(split)
        overview = QTabWidget()
        split.addWidget(overview)
        self.health_map = HealthMap()
        overview.addTab(self.health_map, "Health Map · 기준 대비 성능")
        self.over = table(
            [
                "Equipment",
                "Tube",
                "Zone",
                "기준 대비",
                "HPI %",
                "HHI %",
                "DR /천 hr",
                "RUL hr",
                "성능",
                "예측 신뢰도",
                "잔여일",
                "예상 성능 한계일",
                "관측 hr",
                "매칭 %",
                "Run 종료",
                "기준표",
                "예측",
            ]
        )
        self.over.currentCellChanged.connect(self.choose)
        self.health_map.locationSelected.connect(self.select_location)
        overview.addTab(self.over, "위치별 결과표")
        detail = QWidget()
        split.addWidget(detail)
        controls = QVBoxLayout(detail)
        line = QHBoxLayout()
        controls.addLayout(line)
        self.run = FluentComboBox()
        self.run.setMaximumWidth(340)
        self.run.currentIndexChanged.connect(self.select)
        line.addWidget(self.run)
        self.kpi = StrongBodyLabel()
        self.kpi.setTextFormat(Qt.PlainText)
        self.kpi.setWordWrap(True)
        self.kpi.setToolTip(
            "기준 대비 = Run HPI − 100 (%)\nHPI = 승온 속도 / 기준 × 100\n"
            "HHI = (EWMA − EOL) / (100 − EOL) × 100, 표시 0~100\n"
            "DR = 독립 Run HPI 회귀 기울기 × 1000\nRUL = (회귀 HPI − EOL) / |DR| × 1000"
        )
        line.addWidget(self.kpi, 1)
        button(line, "Run 원본", self.trace)
        button(line, "교체 등록", lambda: host.replacement(run=self.source, zone=self.location[2]))
        tabs = QTabWidget()
        controls.addWidget(tabs)
        trend = QWidget()
        tabs.addTab(trend, "가열 성능 추이 · 점을 눌러 Run 선택")
        body = QHBoxLayout(trend)
        self.chart = QChartView()
        body.addWidget(self.chart, 3)
        side = QVBoxLayout()
        body.addLayout(side, 2)
        self.axis = FluentComboBox()
        self.axis.addItems(["관측 가동시간 · 선택 교체 주기", "날짜 · 교체 전후 비교"])
        self.axis.currentIndexChanged.connect(self.draw)
        side.addWidget(self.axis)
        self.evidence = PlainTextEdit()
        self.evidence.setReadOnly(True)
        side.addWidget(self.evidence)
        self.matrix = MatrixView(self)
        tabs.addTab(self.matrix, "Tube 1 기준표 · Cell 근거 및 이력")
        split.setSizes([285, 345])
        self.detail = detail
        detail.hide()

    def display(self, report):
        self.report = report
        old = self.recipe.currentText()
        self.recipe.blockSignals(True)
        self.recipe.clear()
        self.recipe.addItem("전체 Recipe")
        if report:
            self.recipe.addItems(sorted({r.recipe for r in report.runs.values() if r.recipe}))
        self.recipe.setCurrentIndex(max(0, self.recipe.findText(old)))
        self.recipe.blockSignals(False)
        self.refresh()

    def refresh(self, *_):
        self.asof = self.mode.currentIndex() == 1
        groups = {}
        if self.report:
            groups = self.report.historical if self.asof else self.report.positions
        self.locations, records = [], []
        counts = Counter()
        for location, points in sorted(groups.items()):
            filtered = [
                (i, p)
                for i, p in enumerate(points)
                if (self.recipe.currentIndex() <= 0 or self.recipe.currentText() == p["recipe"])
                and (not self.host.scope.currentIndex() or self.host.root / p["path"] == self.host.opened)
            ]
            if not filtered:
                continue
            index, p = filtered[-1]
            if not self.asof and not self.host.scope.currentIndex() and location in self.report.waiting:
                p = dict(
                    p,
                    state="Insufficient Data",
                    confidence="Insufficient Data",
                    hours=0,
                    abnormal=False,
                    forecast="Prediction Pending",
                    date=None,
                    days=None,
                    hpi=None,
                    hhi=None,
                    dr=None,
                    rul=None,
                    match=None,
                    warnings=["교체 후 Run 대기"],
                )
            self.locations.append((location, points, index, p))
            counts[p["state"]] += 1
            counts["대상"] += int(p["rul"] is not None and p["rul"] <= 100)
            counts["보류"] += int(p["forecast"] == "Prediction Pending")
            counts[p["baseline"]] += 1
            records.append(
                (
                    *location,
                    delta_text(p["hpi"]),
                    *(fmt(p[k]) for k in ("hpi", "hhi", "dr", "rul")),
                    ("⚠ " if p["abnormal"] else "● ") + p["state"],
                    p["confidence"],
                    fmt(p["days"]),
                    p["date"] or "N/A",
                    fmt(p["hours"]),
                    fmt(p["match"]),
                    p["end"],
                    p["baseline"],
                    p["forecast"],
                )
            )
        self.summary.setText(
            f"전체 {len(records)} · "
            + " · ".join(f"{s} {counts[s]}" for s in COLORS)
            + f"\n예측 보류 {counts['보류']} · 한계 ≤100 hr {counts['대상']} · "
            f"기준 완성 {counts['Complete']} / 일부 {counts['Partial Baseline']} / 없음 {counts['No Baseline']}"
        )
        self.health_map.display(self.locations)
        self.over.blockSignals(True)
        populate(self.over, records)
        selected = 0
        for i, (loc, points, index, p) in enumerate(self.locations):
            if loc == getattr(self, "location", None):
                selected = i
            self.over.item(i, 8).setForeground(QColor(COLORS[p["state"]]))
            self.over.item(i, 8).setToolTip("\n".join(p["warnings"]) or p["state"])
        self.detail.setVisible(bool(records))
        if records:
            self.over.setCurrentCell(selected, 0)
            self.choose(selected)
        self.over.blockSignals(False)

    def select_location(self, index: int):
        if self.over.currentRow() != index:
            self.over.setCurrentCell(index, 0)
        elif self.run.currentIndex() != self.locations[index][2]:
            # Re-selecting the same tile returns from an older Run to its overview value.
            self.run.setCurrentIndex(self.locations[index][2])

    def choose(self, i, *_):
        if i < 0:
            return
        self.health_map.select(i)
        self.location, self.points, selected, _ = self.locations[i]
        self.run.blockSignals(True)
        self.run.clear()
        for p in self.points:
            self.run.addItem(f"{p['start']} · {p['recipe']} · {fmt(p['hpi'])}%")
        self.run.setCurrentIndex(selected)
        self.run.blockSignals(False)
        self.select(selected)

    def select(self, i):
        if i < 0:
            return
        self.point = p = self.points[i]
        self.policy = Policy(**(p.get("policy") or self.host.cfg.performance))
        self.source = self.report.runs[p["uid"]]
        machine, _, zone = self.location
        history = "교체 전 기록 · " if self.location in self.report.waiting else ""
        self.kpi.setText(
            f"{history}Tube {self.location[1]} · {zone}   기준 대비 {delta_text(p['hpi'])}   "
            f"HPI {fmt(p['hpi'])}%   HHI {fmt(p['hhi'])}%   DR {fmt(p['dr'])} %p/천 hr   RUL {fmt(p['rul'])} hr"
        )
        info = explain(p, self.source, zone, self.policy)
        if self.location in self.report.waiting:
            info = (
                f"{self.report.waiting[self.location]} 교체 후 Run 대기 · 아래는 교체 전 기록입니다.\n" + info
            )
        if self.asof:
            with closing(connect(self.host.db_path)) as db:
                data = (
                    load_table(db, (str(self.host.root), self.report.scope, machine), p["version"])
                    if p["version"]
                    else None
                )
            data = data or dict(cells={}, anchor=None, review=[], skipped=[])
            data = dict(
                data,
                cells={k: c for k, c in data["cells"].items() if c["available"] <= p["end"]},
                review=[],
                skipped=[],
            )
        else:
            data = self.report.tables[machine]
        cells = zone_cells(data, zone, self.report.usage, self.policy)
        for k, rate in p["current"].items():
            c = cells.get(k, {})
            info += f"\n{k} · {rate:.3f} / {fmt(c.get('rate'))} °C/min · {c.get('path', 'N/A')} {c.get('start', '')}"
        self.evidence.setPlainText(info)
        self.matrix.display(data, cells)
        self.draw()

    def draw(self, *_):
        chart = performance_chart(
            self.points,
            self.run.currentIndex(),
            self.axis.currentIndex() == 1,
            self.policy.eol,
            self.run.setCurrentIndex,
        )
        self.host.set_chart(self.chart, chart)

    def trace(self):
        zone = self.location[2]
        source = self.source.source()
        source["stamp"] = self.point.get("stamp", source["stamp"])
        show_trace(self.host, source, zone, self.source.zones[zone]["windows"])
