"""Root-specific diagnostic settings and equipment tag mappings."""

import json
import math
from dataclasses import asdict

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, PrimaryPushButton
from qfluentwidgets import DoubleSpinBox as QDoubleSpinBox
from qfluentwidgets import PushButton as QPushButton
from qfluentwidgets import SpinBox as QSpinBox
from qfluentwidgets import TableWidget as QTableWidget

from fluent_ui import FluentLineEdit as QLineEdit
from heater_life import Settings, digest
from heater_measurements import Policy


PERFORMANCE_FIELDS = (
    ("low", "평가 시작 온도 하한 (°C)", -273, 3000),
    ("high", "평가 시작 온도 상한 미만 (°C)", -273, 3000),
    ("active_mv", "관측 가동 MV 이상 (%)", 0.01, 100),
    ("fit_min", "양의 승온창 최소 R²", 0, 1),
    ("eol", "시범 EOL HPI (%)", 0, 99.99),
    ("alpha", "성능 EWMA α", 0.01, 1),
    ("min_runs", "회귀 최소 독립 Run", 3, 1000000),
    ("min_hours", "회귀 최소 관측 폭 (hr)", 0, 1000000),
    ("normal", "Normal HHI 이상 (%)", 0.01, 100),
    ("attention", "Attention HHI 이상 (%)", 0.01, 100),
    ("warning", "Warning HHI 이상 (%)", 0.01, 100),
    ("late_days", "보충 지연 (일)", 1, 36500),
    ("drop", "급락 경보 (%p)", 0.01, 1000),
    ("mad_factor", "MAD 배수", 0.01, 100),
    ("coverage", "한계일 최소 로그 커버리지 (%)", 0.01, 100),
    ("extrapolation", "장기 외삽 경고 (관측 폭 배수)", 0.01, 1000),
    ("min_match", "신뢰도 검토 매칭률 (%)", 0, 100),
)


def settings_key(root):
    return "heater_spike_diagnostics/" + digest(str(root))


def load_settings(root):
    try:
        prefs = QSettings("DFAM", "LogPlotter")
        saved = prefs.value(settings_key(root))
        if saved:
            return Settings(**json.loads(saved))
        old = json.loads(prefs.value("heater_diagnostics/" + digest(str(root)), "{}"))
        return Settings(
            ref_low=old.get("low", 700),
            ref_high=old.get("high", 730),
            **{key: old[key] for key in ("mappings", "log_columns", "conditions", "cold_idle_hours") if key in old},
        )
    except (TypeError, ValueError):
        return Settings()


def save_settings(root, cfg):
    QSettings("DFAM", "LogPlotter").setValue(settings_key(root), json.dumps(asdict(cfg), ensure_ascii=False))


FIELDS = (
    ("analysis_step", "기본 분석 Recipe Step 번호", 0, 2147483647),
    ("tolerance", "MV 허용 편차 (%p)", 0.01, 25),
    ("delay", "범위 진입 후 지연 (초)", 0, 3600),
    ("window", "분석창 길이 (초)", 1, 3600),
    ("min_points", "최소 유효 샘플 수", 2, 10000),
    ("tc_width", "시작 Spike TC 대역 폭 (°C)", 0.1, 500),
    ("max_gap", "최대 샘플 간격 (초)", 0.01, 600),
    ("tc_min", "Spike TC 유효 하한 (°C)", -273, 2999),
    ("tc_max", "Spike TC 유효 상한 (°C)", -272, 3000),
    ("max_tc_jump", "허용 Spike 변화 (°C/s)", 0.01, 1000),
    ("cold_idle_hours", "냉간 추정 휴지시간 (시간, 0 해제)", 0, 10000),
    ("neighbor_width", "인접 평균 MV 대역 폭 (%p, 0 해제)", 0, 100),
    ("min_samples", "기준선 최소 Run 수 / 자동 후보 길이", 2, 10000),
    ("stable_range", "후보 최대 상승률 범위 (°C/min)", 0.01, 500),
    ("stable_decline", "허용 하락 기울기 (°C/min/Run)", 0, 100),
    ("age_weight", "초기 운전 시점 가중치", 0, 100),
    ("speed_weight", "상승률 가중치", 0, 100),
    ("alpha", "EWMA 가중치", 0.01, 1),
    ("consecutive", "이상 의심 연속 Run 수", 2, 100),
    ("sigma", "정상 변동폭 배수", 0.1, 20),
    ("rate_delta", "최소 하락폭 (°C/min)", 0.01, 500),
    ("ref_low", "참고 Profile PV 시작 (°C)", -273, 2999),
    ("ref_high", "참고 Profile PV 목표 (°C)", -272, 3000),
)
ROLES = ("spike", "mv", "pv", "sv", "power", "unit", "analysis_step")


def dialog_actions(dialog):
    bar = QHBoxLayout()
    bar.addStretch()
    for cls, text, fn in [(QPushButton, "취소", dialog.reject), (PrimaryPushButton, "확인", dialog.accept)]:
        b = cls(text)
        b.clicked.connect(fn)
        bar.addWidget(b)
    return bar


class SettingsDialog(QDialog):
    def __init__(self, cfg, tube="", zone="", path="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Heater 진단 설정")
        self.resize(920, 570)
        outer = QVBoxLayout(self)
        outer.addWidget(QLabel("현장 검증 전 시범 기준 · MV는 제어기 출력 지령(%)이며 Spike TC는 °C로 연결하세요."))
        tabs = QTabWidget()
        outer.addWidget(tabs)
        self.performance = {}
        policy = Policy(**cfg.performance)
        for i, (key, title, low, high) in enumerate(PERFORMANCE_FIELDS):
            if i in (0, 8):
                page = QWidget()
                controls = QFormLayout(page)
                tabs.addTab(page, "성능·수명" if not i else "상태·신뢰도")
                controls.addRow(QLabel("MV 수준·시간창·온도 폭은 구간 및 판정에서 공통 설정합니다."))
            box = QSpinBox() if key in ("min_runs", "late_days") else QDoubleSpinBox()
            box.setRange(low, high)
            box.setValue(getattr(policy, key))
            controls.addRow(title, box)
            self.performance[key] = box
        form_page = QWidget()
        form = QFormLayout(form_page)
        tabs.addTab(form_page, "구간 및 판정")
        self.levels = QLineEdit(", ".join(f"{v:g}" for v in cfg.levels))
        form.addRow("MV 수준 (%, 쉼표로 구분)", self.levels)
        rules_page = QWidget()
        rules = QFormLayout(rules_page)
        tabs.addTab(rules_page, "비교 조건·기준선")
        selection_page = QWidget()
        selection_form = QFormLayout(selection_page)
        tabs.addTab(selection_page, "자동 선정")
        self.split_recipe = CheckBox("Recipe별 기준 분리")
        self.split_recipe.setChecked(cfg.split_recipe)
        rules.addRow(self.split_recipe)
        self.boxes = {}
        for key, title, low, high in FIELDS:
            value = getattr(cfg, key)
            box = (
                QSpinBox()
                if key in ("analysis_step", "consecutive", "min_samples", "min_points")
                else QDoubleSpinBox()
            )
            box.setRange(low, high)
            box.setValue(value)
            (
                selection_form
                if key in ("stable_range", "stable_decline", "age_weight", "speed_weight")
                else rules
                if key
                in (
                    "cold_idle_hours",
                    "neighbor_width",
                    "min_samples",
                    "alpha",
                    "consecutive",
                    "sigma",
                    "rate_delta",
                    "ref_low",
                    "ref_high",
                )
                else form
            ).addRow(title, box)
            self.boxes[key] = box
        self.maps = self.table_tab(
            tabs,
            "Zone 태그·Step",
            "Tube와 Zone은 현황의 위치명을 입력하세요. 분석 Step을 비우면 기본 Step을, 태그를 비우면 자동 매핑을 사용합니다.",
            [
                "Tube",
                "Zone",
                "Spike TC (°C)",
                "MV (%)",
                "참고 Profile PV",
                "참고 SV",
                "Zone 실측 전력",
                "전력 단위 W/kW",
                "분석 Step (개별)",
            ],
        )
        for t, zones in cfg.mappings.items():
            for z, spec in zones.items():
                self.append(self.maps, [t, z, *(spec.get(k, "") for k in ROLES)])
        if tube and zone and zone not in cfg.mappings.get(tube, {}):
            self.append(self.maps, [tube, zone])
        metadata_page = QWidget()
        metadata = QFormLayout(metadata_page)
        tabs.addTab(metadata_page, "Run 식별 태그")
        metadata.addRow(QLabel("CSV 열 이름을 입력하면 해당 열이 있는 파일에 우선 적용합니다."))
        self.log_columns = {}
        for key, label in (
            ("time", "날짜·시간"),
            ("tubeid", "Tube ID"),
            ("eqpid", "Equipment ID"),
            ("recipeid", "Recipe ID"),
            ("revision", "Recipe Revision"),
            ("heatingcondition", "가열 조건 ID"),
            ("steptype", "실행 Step Type"),
            ("recipename", "Recipe"),
            ("stepno", "Step 번호"),
            ("stepname", "Step 이름"),
            ("startmode", "기동 조건"),
            ("abort", "Abort 표시"),
            ("status", "Run 상태"),
        ):
            box = QLineEdit(cfg.log_columns.get(key, ""))
            metadata.addRow(label, box)
            self.log_columns[key] = box
        self.conditions = self.table_tab(
            tabs,
            "미식별 Recipe",
            "Recipe를 식별할 수 없는 파일만 적용합니다. 같은 운전 조건으로 확인한 파일들에 동일한 이름을 지정하세요.",
            ["Run 파일 (루트 기준 경로)", "사용자가 확인한 운전 조건"],
        )
        for rel, condition in cfg.conditions.items():
            self.append(self.conditions, [rel, condition])
        if path and path not in cfg.conditions:
            self.append(self.conditions, [path, ""])
        outer.addLayout(dialog_actions(self))

    def table_tab(self, tabs, title, note, headers):
        page = QWidget()
        layout = QVBoxLayout(page)
        label = QLabel(note)
        label.setWordWrap(True)
        layout.addWidget(label)
        table = QTableWidget()
        table.setColumnCount(len(headers))
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.verticalHeader().hide()
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table)
        actions = QHBoxLayout()
        for text, fn in [
            ("행 추가", lambda: self.append(table, [])),
            ("선택 행 삭제", lambda: table.removeRow(table.currentRow())),
        ]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            actions.addWidget(b)
        layout.addLayout(actions)
        tabs.addTab(page, title)
        return table

    @staticmethod
    def append(table, values):
        i = table.rowCount()
        table.insertRow(i)
        for j, val in enumerate(values):
            table.setItem(i, j, QTableWidgetItem(str(val)))

    @staticmethod
    def values(table):
        for i in range(table.rowCount()):
            yield [table.item(i, j).text().strip() if table.item(i, j) else "" for j in range(table.columnCount())]

    def accept(self):
        cfg = Settings(**{k: box.value() for k, box in self.boxes.items()})
        cfg.log_columns = {key: box.text().strip() for key, box in self.log_columns.items() if box.text().strip()}
        try:
            policy = Policy(**{k: box.value() for k, box in self.performance.items()})
            cfg.performance = {} if policy == Policy() else asdict(policy)
            cfg.levels = sorted({float(v.strip()) for v in self.levels.text().split(",")})
            if len(policy.bands(cfg.tc_width)) * len(cfg.levels) > 10000:
                raise ValueError("Zone당 평가 Cell 수가 10,000개를 초과합니다. 범위 또는 대역 폭을 확인하세요.")
            if any(not math.isfinite(v) or not 0 < v <= 100 for v in cfg.levels):
                raise ValueError("MV 수준은 0 초과 100 이하입니다.")
            if any(b - a <= 2 * cfg.tolerance for a, b in zip(cfg.levels, cfg.levels[1:])):
                raise ValueError("MV 허용 범위가 겹치지 않게 지정하세요.")
            if cfg.age_weight + cfg.speed_weight <= 0:
                raise ValueError("자동 선정 가중치 중 하나 이상은 0보다 커야 합니다.")
            if cfg.tc_min >= cfg.tc_max:
                raise ValueError("Spike TC 상한이 하한보다 높아야 합니다.")
            if cfg.ref_low >= cfg.ref_high:
                raise ValueError("참고 PV 목표가 시작 온도보다 높아야 합니다.")
            cfg.split_recipe = self.split_recipe.isChecked()
            for tube, zone, *values in self.values(self.maps):
                spec = {k: v for k, v in zip(ROLES, values) if v}
                if not spec:
                    continue
                if not tube or not zone:
                    raise ValueError("매핑할 Tube와 Zone을 입력하세요.")
                if spec.get("power") and spec.get("unit") not in ("W", "kW"):
                    raise ValueError("실측 전력 단위를 W 또는 kW로 입력하세요.")
                if "analysis_step" in spec:
                    value = spec["analysis_step"]
                    if not value.isdecimal() or int(value) > 2147483647:
                        raise ValueError("Zone 분석 Step 번호는 0 이상의 정수로 입력하세요.")
                    spec["analysis_step"] = int(value)
                zones = cfg.mappings.setdefault(tube, {})
                if zone.upper() in zones:
                    raise ValueError("같은 Tube와 Zone의 설정은 한 행에 입력하세요.")
                zones[zone.upper()] = spec
            cfg.conditions = {p: v for p, v in self.values(self.conditions) if p and v}
        except ValueError as exc:
            QMessageBox.warning(self, "설정 확인", str(exc))
            return
        self.result_cfg = cfg
        super().accept()
