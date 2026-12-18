"""Review source evidence and preview explicit reference revisions."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PlainTextEdit

from fluent_ui import FluentComboBox
from heater_baseline import connect
from heater_matrix import grouped_windows, key_for, modify, summary, tube_one
from heater_performance import load_table, publish, versions
from heater_performance_charts import show_trace
from heater_settings import dialog_actions
from heater_widgets import button, populate, table


def fmt(v):
    return "N/A" if v is None else f"{v:.2f}"


def description(cell):
    if not cell:
        return "N/A"
    return f"{cell['rate']:.4f} · {cell['path'] or '수동'}"


def changes(before, after):
    old, new = before["cells"], after["cells"]
    result = [f"Anchor · {(before['anchor'] or {}).get('path')} → {(after['anchor'] or {}).get('path')}"]
    for k in sorted(old.keys() | new.keys()):
        if old.get(k) != new.get(k):
            result.append(f"{k} · {description(old.get(k))} → {description(new.get(k))}")
    return result + after["review"] + after["skipped"]


def cell_text(cell, k, point, mode):
    ratio = point["ratios"].get(k)
    drop = None if ratio is None else 100 - ratio
    if mode == 1:
        return fmt(point["current"].get(k))
    if not cell:
        return "N/A"
    return [
        fmt(cell["rate"]),
        "",
        fmt(ratio),
        fmt(drop),
        str(cell["samples"]),
        cell["path"] or "수동",
        cell["start"],
        fmt(cell["days"]),
    ][mode]


def origin(cell):
    if not cell:
        return "미확보"
    if cell["manual"]:
        return "수동 수정"
    label = "최초 Run" if cell["ordinal"] == 1 else "후속 보충"
    return label + (" · 지연" if cell["late"] else "") + (" · 교체 후" if cell["epoch"] else "")


class MatrixView(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page, self.host = page, page.host
        layout = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.PlainText)
        layout.addWidget(self.info)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.mode = FluentComboBox()
        self.mode.addItems(
            [
                "기준 °C/min",
                "현재 °C/min",
                "HPI %",
                "저하율 %",
                "기준 샘플 수",
                "Source Run",
                "확보 시각",
                "경과일",
            ]
        )
        self.mode.currentIndexChanged.connect(self.render)
        bar.addWidget(self.mode)
        button(bar, "기준 원본", self.trace)
        button(bar, "현재 원본", self.current_trace)
        button(bar, "선정·변경 이력", self.history)
        self.action = FluentComboBox()
        self.action.addItems(
            ["미확보 탐색", "Cell 재탐색", "수동 수정", "재생성", "기준 Run 선택", "초기화", "복원"]
        )
        bar.addWidget(self.action)
        self.apply = button(bar, "변경 미리보기", self.preview)
        body = QHBoxLayout()
        layout.addLayout(body)
        self.grid = table([])
        self.grid.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.grid.verticalHeader().show()
        self.grid.currentCellChanged.connect(self.explain)
        body.addWidget(self.grid, 3)
        self.details = PlainTextEdit()
        self.details.setReadOnly(True)
        body.addWidget(self.details, 2)

    def display(self, table_data, cells):
        self.data, self.cells = table_data, cells
        self.zone = self.page.location[2]
        self.key = str(self.host.root), self.page.report.scope, self.page.location[0]
        self.apply.setEnabled(not self.page.asof)
        self.render()

    def render(self, *_):
        if not hasattr(self, "data"):
            return
        cfg, policy = self.host.cfg, self.page.policy
        point = self.page.point
        ref = self.data["anchor"] or {}
        stats = summary(dict(self.data, cells=self.cells), self.zone, cfg, policy)
        self.info.setText(
            f"Tube 1 · {ref.get('recipe', 'N/A')} · ID {ref.get('recipe_id') or '—'} · "
            f"Rev {ref.get('revision') or '미확인'} · Anchor {ref.get('start', 'N/A')} · #{point['version']} · "
            f"{stats['percent']:.1f}% / {stats['total']} Cell · 최초 {stats['initial']} "
            f"({100 * stats['initial'] / stats['total']:.1f}%) · 보충 {stats['extra']} · 수동 {stats['manual']} · "
            f"미확보 {stats['missing']} · 원본 {stats['runs']} Run · 마지막 {stats['last']} (+{stats['days']:.1f}일)"
            + (" · ⚠ 재검토 필요" if self.data["review"] else "")
        )
        self.bands = policy.bands(cfg.tc_width)
        mode = self.mode.currentIndex()
        grid = self.grid
        prior = grid.currentRow(), grid.currentColumn()
        grid.blockSignals(True)
        grid.setColumnCount(len(cfg.levels))
        grid.setHorizontalHeaderLabels([f"MV {mv:g}%" for mv in cfg.levels])
        records = []
        focus = None
        for i, t in enumerate(self.bands):
            row = []
            for j, mv in enumerate(cfg.levels):
                k = key_for(self.zone, mv, t)
                c = self.cells.get(k)
                if k in point["current"] and focus is None:
                    focus = i, j
                symbol = "✎" if c and c["manual"] else ("◆" if c and c["ordinal"] == 1 else "＋")
                row.append((symbol + " " if c else "") + cell_text(c, k, point, mode))
            records.append(row)
        populate(grid, records)
        grid.setVerticalHeaderLabels([f"{t:g}~{t + cfg.tc_width:g}°C" for t in self.bands])
        for i, t in enumerate(self.bands):
            for j, mv in enumerate(cfg.levels):
                k = key_for(self.zone, mv, t)
                c = self.cells.get(k)
                item = grid.item(i, j)
                item.setToolTip(f"{origin(c)} · {description(c)}")
                if k in point["ratios"]:
                    item.setBackground(
                        QColor.fromHsv(
                            int(min(120, max(0, (point["ratios"][k] - policy.eol) * 4))), 175, 195, 80
                        )
                    )
        grid.setCurrentCell(
            *(prior if 0 <= prior[0] < len(self.bands) and 0 <= prior[1] < len(cfg.levels) else focus or (0, 0))
        )
        grid.blockSignals(False)
        self.explain()

    def explain(self, *_):
        i, j = self.grid.currentRow(), self.grid.currentColumn()
        if i < 0 or j < 0:
            return
        self.chosen = k = key_for(self.zone, self.host.cfg.levels[j], self.bands[i])
        c = self.cells.get(k)
        p = self.page.point
        ref = self.data["anchor"] or {}
        lines = [
            f"{k} · {origin(c)}",
            f"Anchor {ref.get('path', 'N/A')} · {ref.get('boat', '')}",
            f"현재 {fmt(p['current'].get(k))} °C/min · HPI {fmt(p['ratios'].get(k))}%",
        ]
        for w, ratio in zip(self.current_windows(), p["raw"].get(k, [])):
            lines.append(
                f"현재 {w['step']} · {w['tc']:.2f}°C · MV {w['mv']:.2f}% · K {w['k']:.5f} · HPI {ratio:.2f}%"
            )
        if c:
            lines.extend(
                [
                    f"#{c['version']} · {description(c)}",
                    f"Run {c['ordinal']} · {c['start']} · "
                    f"{fmt(c['hours'])} hr · 교체 {c['epoch'] or '이전/미확인'}",
                    f"{len(c['windows'])}창 · MAD {c['mad']:.4f} · {c['created']}",
                    "수동 입력" if c["manual"] else "동일 Recipe 최초 유효 Run 내 중앙값",
                ]
            )
            for w in c["windows"]:
                at = datetime.fromisoformat(c["start"]) + timedelta(seconds=w["begin"])
                lines.append(
                    f"{at} · {w['step']} · {w['tc']:.2f}°C · MV {w['mv']:.2f}% "
                    f"({w['mv_min']:g}~{w['mv_max']:g}) · {w['rate']:.4f} °C/min"
                )
        self.details.setPlainText("\n".join(lines + self.data["review"]))

    def current_windows(self):
        return grouped_windows(self.page.source, self.zone, self.host.cfg, self.page.policy).get(
            self.chosen, []
        )

    def current_trace(self):
        source = self.page.source.source()
        source["stamp"] = self.page.point.get("stamp", source["stamp"])
        show_trace(self.host, source, self.zone, self.current_windows())

    def trace(self):
        c = self.cells.get(self.chosen)
        show_trace(self.host, c, self.zone, c["windows"] if c else [])

    def history(self):
        with closing(connect(self.host.db_path)) as db:
            rows = versions(db, self.key)
            lines = [
                "Tube 1에서 Boat In을 실행한 최초 Run · 같은 Recipe의 조건별 최초 유효값",
                *self.data["review"],
                *self.data["skipped"],
            ]
            for row in rows:
                revision = load_table(db, self.key, row["id"])
                lines.append(
                    f"#{row['id']} · {row['created']} · {row['reason']} · "
                    f"{description(revision['cells'].get(self.chosen))}"
                )
        self.host.show_text(f"기준표 · {self.chosen}", lines)

    def preview(self):
        try:
            self.edit()
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "기준표", str(error))

    def edit(self):
        action = self.action.currentText()
        runs = [r for r in self.page.report.runs.values() if r.equipment == self.key[2]]
        options = dict(key=self.chosen)
        if action == "수동 수정":
            value, ok = QInputDialog.getDouble(
                self, self.chosen, "기준 승온 속도 (°C/min)", 1, 0.00001, 10000, 5
            )
            if not ok:
                return
            options["value"] = value
        elif action in ("기준 Run 선택", "복원"):
            if action == "복원":
                with closing(connect(self.host.db_path)) as db:
                    choices = {f"#{v['id']} · {v['reason']}": v["id"] for v in versions(db, self.key)}
            else:
                choices = {
                    f"{r.start} · {r.recipe} · {r.revision} · {r.path}": r for r in tube_one(runs) if r.recipe
                }
            if not choices:
                raise ValueError("선택 가능한 Tube 1 기준이 없습니다.")
            selected, ok = QInputDialog.getItem(self, action, "선택", list(choices), 0, False)
            if not ok:
                return
            if action == "복원":
                with closing(connect(self.host.db_path)) as db:
                    options["restore"] = load_table(db, self.key, choices[selected])
            else:
                options["selected"] = choices[selected]
        new = modify(
            self.data, action, runs, self.host.cfg, self.page.policy, self.page.report.usage, **options
        )
        dlg = QDialog(self)
        dlg.setWindowTitle(f"설비 전체 기준표 · {action}")
        dlg.resize(800, 430)
        layout = QVBoxLayout(dlg)
        text = PlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join(changes(self.data, new)))
        layout.addWidget(text)
        reason = PlainTextEdit()
        reason.setPlaceholderText("변경 사유 (필수) · 확인하면 표시된 변경을 적용합니다.")
        reason.setMaximumHeight(70)
        layout.addWidget(reason)
        layout.addLayout(dialog_actions(dlg))
        if dlg.exec() and reason.toPlainText().strip():
            with closing(connect(self.host.db_path)) as db, db:
                publish(
                    db,
                    self.key,
                    new,
                    action + " · " + reason.toPlainText(),
                    self.data["version"],
                    operator=True,
                )
            self.host.load()
