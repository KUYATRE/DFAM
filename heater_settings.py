"""Root-specific diagnostic settings and equipment tag mappings."""

import json
import math
from dataclasses import asdict

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from heater_life import Settings, digest


def settings_key(root):
    return "heater_diagnostics/" + digest(str(root))


def load_settings(root):
    try:
        return Settings(**json.loads(QSettings("DFAM", "LogPlotter").value(settings_key(root), "{}")))
    except (TypeError, ValueError):
        return Settings()


def save_settings(root, cfg):
    QSettings("DFAM", "LogPlotter").setValue(settings_key(root), json.dumps(asdict(cfg), ensure_ascii=False))


FIELDS = (
    ("low", "구간 시작 PV (°C)", -273, 3000),
    ("high", "구간 목표 PV (°C)", -272, 3000),
    ("max_gap", "허용 샘플 간격 (초)", 0.01, 600),
    ("near_cap_pct", "상한 근접 기준 (상한의 %)", 1, 100),
    ("cold_idle_hours", "냉간 추정 최소 휴지시간 (시간, 0은 해제)", 0, 10000),
    ("min_samples", "정상 기준선 최소 Run 수", 2, 10000),
    ("alpha", "EWMA 가중치", 0.01, 1),
    ("consecutive", "주의·의심 연속 Run 수", 2, 100),
    ("sigma", "정상 변동폭 배수", 0.1, 20),
    ("mv_delta", "평균 MV 최소 편차 (%p)", 0.01, 100),
    ("duration_pct", "도달시간 최소 증가 (%)", 0.01, 1000),
    ("saturation_delta", "상한 근접 비율 최소 편차 (%p)", 0.01, 100),
    ("lag_delta", "SV−PV 최소 증가 (°C)", 0.01, 1000),
)
ROLES = ("pv", "sv", "mv", "cap_tag", "cap", "power", "unit")


class SettingsDialog(QDialog):
    def __init__(self, cfg, tube="", zone="", path="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Heater 진단 설정")
        self.resize(920, 570)
        outer = QVBoxLayout(self)
        outer.addWidget(
            QLabel(
                "현장 검증 전 시범 기준 · 온도 구간과 출력 설정은 해당 설비의 레시피 및 제어기 설정을 확인하세요."
            )
        )
        tabs = QTabWidget()
        outer.addWidget(tabs)
        form_page = QWidget()
        form = QFormLayout(form_page)
        tabs.addTab(form_page, "구간 및 판정")
        self.boxes = {}
        for key, title, low, high in FIELDS:
            value = getattr(cfg, key)
            box = QSpinBox() if key in ("consecutive", "min_samples") else QDoubleSpinBox()
            box.setRange(low, high)
            box.setValue(value)
            form.addRow(title, box)
            self.boxes[key] = box
        self.maps = self.table_tab(
            tabs,
            "Zone 태그·출력 상한",
            "Tube에는 현황의 위치명, Zone에는 표시 이름을 입력하세요. 빈 태그는 자동 매핑을 사용합니다. 출력 상한 태그가 등록값보다 우선합니다.",
            [
                "Tube",
                "Zone",
                "Profile PV",
                "SV",
                "MV (%)",
                "상한 태그 (%)",
                "등록 상한 (%)",
                "Zone 실측 전력",
                "전력 단위 W/kW",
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
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def table_tab(self, tabs, title, note, headers):
        page = QWidget()
        layout = QVBoxLayout(page)
        label = QLabel(note)
        label.setWordWrap(True)
        layout.addWidget(label)
        table = QTableWidget(0, len(headers))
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
            if cfg.low >= cfg.high:
                raise ValueError("목표 PV가 시작 PV보다 높아야 합니다.")
            for tube, zone, *values in self.values(self.maps):
                spec = {k: v for k, v in zip(ROLES, values) if v}
                if not spec:
                    continue
                if not tube or not zone:
                    raise ValueError("매핑할 Tube와 Zone을 입력하세요.")
                if "cap" in spec:
                    spec["cap"] = float(spec["cap"])
                    if not math.isfinite(spec["cap"]) or not 0 < spec["cap"] <= 100:
                        raise ValueError("등록 상한은 0 초과 100 이하의 백분율입니다.")
                if spec.get("power") and spec.get("unit") not in ("W", "kW"):
                    raise ValueError("실측 전력 단위를 W 또는 kW로 입력하세요.")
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
