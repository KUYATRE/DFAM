"""Inspect an immutable baseline revision and preview changes to its service period."""

import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from heater_baseline import (
    available,
    confirmed_runs,
    previous_approvals,
    replacements,
    restore,
    save_change,
    validate,
    versions,
)
from heater_selection import AUTO, MANUAL, limit, pools, propose, statistics
from heater_widgets import button, number, populate, table


class ReferenceDialog(QDialog):
    def __init__(self, db, root, location, focus, cfg, tab, parent=None):
        super().__init__(parent)
        self.db, self.root, self.cfg = db, root, cfg
        self.events = replacements(db, root)
        r = focus.row
        self.group, self.epoch = r.group(), focus.epoch
        self.pool = pools(location, self.events)[self.group, self.epoch]
        self.revisions = versions(db, root, self.group, self.epoch)
        self.base = next((b for b in reversed(self.revisions) if available(b, self.events)), None)
        self.expected = self.base["id"] if self.base else None
        self.raw_source = None
        self.mode = MANUAL
        self.target = None
        self.valid = [v for v in self.pool.rows if v.start not in self.pool.excluded]
        self.confirmed = confirmed_runs(db, root).get((r.tube, r.zone), ()) if self.epoch else ()
        self.selected_auto, self.proposal = propose(self.pool, cfg, self.confirmed)
        self.proposal["epoch"] = self.epoch
        self.setWindowTitle(f"{r.tube} · {r.zone} · 기준선")
        self.resize(1100, 730)
        outer = QVBoxLayout(self)
        events = self.events.get((r.tube, r.zone), ())
        next_event = next((e["at"] for e in events if e["at"] > r.start), "현재")
        since = next((e["at"] for e in events if e["id"] == self.epoch), "최초 관측 " + self.pool.anchor)
        outer.addWidget(QLabel(f"{r.condition()} · Heater 사용 기간 {since} ~ {next_event}"))
        self.header = QLabel()
        self.header.setWordWrap(True)
        outer.addWidget(self.header)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        page = QWidget()
        layout = QVBoxLayout(page)
        self.candidate_note = QLabel()
        self.candidate_note.setWordWrap(True)
        layout.addWidget(self.candidate_note)
        formula = QLabel(
            "시점 점수 = 100 / (1 + 경과일/30), 상승률 점수 = 50 + 100 × atan(중앙값/10) / π. "
            "두 점수의 가중평균을 사용합니다. 교체 후 정상 확인 Run으로 구성된 안정 후보가 우선이며, "
            "동점이면 먼저 시작한 후보를 선택합니다."
        )
        formula.setWordWrap(True)
        layout.addWidget(formula)
        self.candidates = table(
            [
                "결과",
                "시작",
                "마지막 Run",
                "Run 수",
                "중앙값",
                "범위",
                "정상 변동폭",
                "기울기/Run",
                "시점 점수",
                "상승률 점수",
                "최종 점수",
                "제외·우선 사유",
            ]
        )
        layout.addWidget(self.candidates)
        layout.addWidget(QLabel("선정 Run · 더블클릭하면 원본 Spike TC·MV 분석창을 엽니다."))
        self.sources = table(["실제 Run 시작", "대표 상승률 (°C/min)", "원본 파일"])
        self.sources.cellDoubleClicked.connect(self.open_source)
        layout.addWidget(self.sources)
        self.tabs.addTab(page, "선정 근거")
        page = QWidget()
        layout = QVBoxLayout(page)
        self.edit = table(["선정", "실제 Run 시작", "상승률 (°C/min)", "원본 파일", "제외 사유"])
        layout.addWidget(self.edit)
        populate(
            self.edit,
            [("", v.start, number(v.rate), v.path, self.pool.excluded.get(v.start, "")) for v in self.pool.rows],
        )
        old = {(s["start"], s["path"], s.get("stamp")) for s in self.base["sources"]} if self.base else set()
        for i, v in enumerate(self.pool.rows):
            item = self.edit.item(i, 0)
            item.setFlags(
                Qt.ItemIsEnabled | Qt.ItemIsUserCheckable if v.start not in self.pool.excluded else Qt.NoItemFlags
            )
            item.setCheckState(Qt.Checked if (v.start, v.path, v.stamp) in old else Qt.Unchecked)
        self.edit.itemChanged.connect(self.changed)
        button(layout, "v3.20 승인 원본 선택", self.prior)
        self.tabs.addTab(page, "기준선 수정")
        page = QWidget()
        layout = QVBoxLayout(page)
        self.archive = table(["기준 번호", "출처", "이름", "선정 Run", "기준 상승률", "적용 경계", "저장 시각"])
        populate(
            self.archive,
            [
                (
                    b["id"],
                    b["origin"],
                    b["label"],
                    b["n"],
                    number(b["stats"]["rate"]["center"]),
                    b["effective"],
                    b["created"],
                )
                for b in self.revisions
            ],
        )
        layout.addWidget(self.archive)
        button(layout, "선택한 이전 기준선 복원 미리보기", self.preview_restore)
        self.tabs.addTab(page, "이전 기준선 복원")
        page = QWidget()
        layout = QVBoxLayout(page)
        self.rejected = table(["Run 시작", "파일", "제외 사유"])
        layout.addWidget(self.rejected)
        self.tabs.addTab(page, "후보 제외 Run")
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        outer.addWidget(self.preview)
        bar = QHBoxLayout()
        button(bar, "자동 기준선 재계산 미리보기", self.preview_auto)
        self.apply = button(bar, "미리본 변경 적용", self.commit)
        button(bar, "닫기", self.reject)
        outer.addLayout(bar)
        self.header.setText("활성 기준선 없음" if not self.base else self.describe(self.base))
        self.show_basis(
            self.base["audit"] if self.base else self.proposal, self.base["sources"] if self.base else []
        )
        self.refresh_preview()
        self.tabs.setCurrentIndex(tab)
        self.tabs.currentChanged.connect(self.tab_changed)

    def describe(self, b):
        s = b["sources"]
        stats = b["stats"]["rate"]
        denominator = b["audit"].get("total")
        total = f"선정 당시 유효 {denominator}" if denominator is not None else "선정 당시 전체 수 미기록"
        return (
            f"{b['origin']} #{b['id']} ({b['label']}) · {total} / 현재 유효 {len(self.valid)} Run · {len(s)} Run 선정 · "
            f"{min(v['start'] for v in s)} ~ {max(v['start'] for v in s)} · 기준 {stats['center']:.2f} · "
            f"정상 변동폭 {stats['spread']:.2f} · 하락 허용폭 {limit(b['stats'], self.cfg):.2f}°C/min · "
            f"{b['effective']} 이후 시작 Run부터 적용"
        )

    def show_basis(self, audit, sources):
        self.displayed_sources = sources
        weights = audit.get("weights")
        self.candidate_note.setText(
            (
                f"연속 {audit['minimum']} Run · 최대 범위 {audit['range_limit']:g}°C/min · "
                f"최대 하락 {audit['decline_limit']:g}°C/min/Run · 시점:상승률 가중치 {weights[0]:g}:{weights[1]:g} · 시점 원점 {audit['anchor']}"
                if weights
                else "기존 승인 자료 · 자동 후보 점수 미기록"
            )
            + "   "
            + audit.get("reason", "")
        )
        records = []
        for i, c in enumerate(audit.get("candidates", ())):
            mark = "선정" if i == audit.get("winner") else ("제외" if c["reason"] else "안정 후보")
            records.append(
                (
                    mark,
                    c["start"],
                    c["last"],
                    c["n"],
                    number(c["center"]),
                    number(c["width"]),
                    number(c["spread"]),
                    number(c["slope"]),
                    number(c["age"]),
                    number(c["speed"]),
                    number(c["score"]),
                    c["reason"] or ("교체 후 정상 확인" if c["confirmed"] else ""),
                )
            )
        populate(self.candidates, records)
        populate(self.sources, [(v["start"], number(v.get("rate")), v["path"]) for v in sources])
        populate(self.rejected, audit.get("excluded", []))

    def open_source(self, index, *_):
        s = self.displayed_sources[index]
        key = s["start"], s["path"], s.get("stamp")
        if not any((r.start, r.path, r.stamp) == key for r in self.pool.rows):
            QMessageBox.information(self, "원본 분석창", "선정 당시 원본이 현재 경로에 없거나 변경됐습니다.")
            return
        self.raw_source = key
        self.accept()

    def checked(self):
        return [r for i, r in enumerate(self.pool.rows) if self.edit.item(i, 0).checkState() == Qt.Checked]

    def prior(self):
        indices = set(previous_approvals(self.db, self.root, self.pool.rows))
        self.edit.blockSignals(True)
        for i, r in enumerate(self.pool.rows):
            self.edit.item(i, 0).setCheckState(
                Qt.Checked if i in indices and r.start not in self.pool.excluded else Qt.Unchecked
            )
        self.edit.blockSignals(False)
        self.changed()

    def tab_changed(self, i):
        if i == 1:
            self.changed()

    def changed(self, *_):
        self.mode = MANUAL
        self.target = None
        self.refresh_preview()

    def preview_auto(self):
        self.mode = AUTO
        self.target = None
        self.show_basis(self.proposal, [vars(r) for r in self.selected_auto])
        self.tabs.setCurrentIndex(0)
        self.refresh_preview()

    def preview_restore(self):
        i = self.archive.currentRow()
        if i < 0:
            return
        self.target = self.revisions[i]
        self.mode = "복원"
        self.show_basis(self.target["audit"], self.target["sources"])
        self.tabs.setCurrentIndex(0)
        self.refresh_preview()

    def refresh_preview(self):
        rows = self.selected_auto if self.mode == AUTO else self.checked()
        why = ""
        if self.target:
            b = self.target
            stats, n, end = b["stats"], b["n"], b["effective"]
            if not available(b, self.events) or n < self.cfg.min_samples or b["id"] == self.expected:
                why = "현재 기간·최소 표본 조건을 만족하는 이전 버전을 선택하세요."
        else:
            try:
                validate(rows, self.cfg, self.events)
            except ValueError as exc:
                why = self.proposal["reason"] if self.mode == AUTO and not rows else str(exc)
            stats = statistics(rows)
            n = len(rows)
            end = max((r.end for r in rows), default="")
        current = self.base

        def values(stats, n, end):
            if not stats:
                return f"{n} Run · 기준 없음"
            v = stats["rate"]
            return (
                f"{n} Run · 기준 {v['center']:.2f} · 변동폭 {v['spread']:.2f} · 허용폭 {limit(stats, self.cfg):.2f}°C/min"
                f" · {end} 이후"
            )

        before = values(current["stats"], current["n"], current["effective"]) if current else "없음"
        affected = [
            v for v in self.pool.rows if end and v.start > end and v.group() == self.group and v.rate is not None
        ]
        after = values(stats, n, end)
        self.preview.setText(
            f"변경 전   {before}\n{self.mode} 미리보기   {after} · 이후 관측 {len(affected)} Run"
            + (f" · 첫 적용 {affected[0].start}" if affected else "")
            + (f"\n{why}" if why else "")
        )
        same = (
            self.mode == MANUAL
            and current
            and {(v.start, v.stamp) for v in rows} == {(s["start"], s.get("stamp")) for s in current["sources"]}
        )
        self.apply.setEnabled(not why and not same)

    def commit(self):
        try:
            if self.target:
                restore(self.db, self.root, self.group, self.epoch, self.target["id"], self.expected)
            else:
                rows = self.selected_auto if self.mode == AUTO else self.checked()
                audit = dict(self.proposal)
                if self.mode == MANUAL:
                    audit.update(winner=None, reason="사용자가 수정한 선정 Run")
                save_change(self.db, self.root, rows, self.cfg, self.mode, audit, self.expected)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "기준선 변경", str(exc))
            return
        self.accept()
