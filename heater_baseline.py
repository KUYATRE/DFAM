"""Immutable operator-approved reference sets, replacement epochs, and EWMA replay."""

import json
import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from heater_life import digest

NORMAL = "정상"
SUSPECT = "Heater Zone 이상 의심"
HOLD = "판정 보류"
METRICS = {"rate": "Spike TC 상승률 (°C/min)", "power": "실측 전력 (kW)"}


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS heater_replacements(
            id INTEGER PRIMARY KEY, root TEXT, tube TEXT, zone TEXT, at TEXT, reason TEXT,
            UNIQUE(root,tube,zone,at));
        CREATE TABLE IF NOT EXISTS heater_baselines(
            id INTEGER PRIMARY KEY, root TEXT, tube TEXT, zone TEXT, grp TEXT, epoch INTEGER,
            effective TEXT, created TEXT, label TEXT, n INTEGER, stats TEXT, sources TEXT);
        CREATE TABLE IF NOT EXISTS heater_history(
            key TEXT PRIMARY KEY, root TEXT, tube TEXT, zone TEXT, start TEXT, saved TEXT,
            baseline INTEGER, epoch INTEGER, state TEXT, evidence TEXT, payload TEXT);
        CREATE INDEX IF NOT EXISTS heater_history_location ON heater_history(root,tube,zone,start);
        CREATE TABLE IF NOT EXISTS spike_baselines(
            id INTEGER PRIMARY KEY, root TEXT, tube TEXT, zone TEXT, grp TEXT, epoch INTEGER,
            effective TEXT, created TEXT, label TEXT, n INTEGER, stats TEXT, sources TEXT);
        CREATE TABLE IF NOT EXISTS spike_history(
            key TEXT PRIMARY KEY, root TEXT, tube TEXT, zone TEXT, start TEXT, saved TEXT,
            baseline INTEGER, epoch INTEGER, state TEXT, evidence TEXT, payload TEXT);
        CREATE INDEX IF NOT EXISTS spike_history_location ON spike_history(root,tube,zone,start);
    """)
    return db


def replacements(db, root):
    rows = db.execute("SELECT * FROM heater_replacements WHERE root=? ORDER BY at", (str(root),))
    result = defaultdict(list)
    for r in rows:
        result[r["tube"], r["zone"]].append(dict(r))
    return result


def epoch_at(events, r):
    return next((e["id"] for e in reversed(events.get((r.tube, r.zone), ())) if e["at"] <= r.start), 0)


def add_replacement(db, root, tube, zone, when, reason):
    when = datetime.fromisoformat(when).isoformat(sep=" ")
    if not reason.strip():
        raise ValueError("교체 사유를 입력하세요.")
    with db:
        db.execute(
            "INSERT INTO heater_replacements(root,tube,zone,at,reason) VALUES(?,?,?,?,?)",
            (str(root), tube, zone, when, reason.strip()),
        )


def register(db, root, rows, cfg, label):
    if not rows or len({r.path for r in rows}) != len(rows):
        raise ValueError("서로 다른 정상 Run을 선택하세요.")
    if len(rows) < cfg.min_samples:
        raise ValueError(f"검증한 정상 Run이 {cfg.min_samples}개 이상 필요합니다.")
    if not all(r.eligible() for r in rows) or len({r.group() for r in rows}) != 1:
        raise ValueError("같은 MV·초기 열 조건의 유효한 정상 Run만 등록할 수 있습니다. Abort Run은 제외하세요.")
    events = replacements(db, root)
    epochs = {epoch_at(events, r) for r in rows}
    if len(epochs) != 1 or any(
        any(r.start < e["at"] <= r.end for e in events.get((r.tube, r.zone), ())) for r in rows
    ):
        raise ValueError("교체 시점을 가로지르는 기준선은 등록할 수 없습니다.")
    stats = {}
    for key in METRICS:
        values = [getattr(r, key) for r in rows if getattr(r, key) is not None]
        if values:
            median = float(np.median(values))
            stats[key] = {
                "center": median,
                "spread": float(1.4826 * np.median(np.abs(np.array(values) - median))),
                "n": len(values),
            }
    r = rows[0]
    with db:
        cursor = db.execute(
            """INSERT INTO spike_baselines(root,tube,zone,grp,epoch,effective,created,label,n,stats,sources)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(root),
                r.tube,
                r.zone,
                r.group(),
                epochs.pop(),
                max(v.end for v in rows),
                datetime.now().isoformat(timespec="seconds"),
                label.strip() or r.recipe,
                len(rows),
                json.dumps(stats),
                json.dumps([asdict(v) for v in rows], ensure_ascii=False),
            ),
        )
    return cursor.lastrowid


@dataclass
class Assessment:
    row: object
    state: str = HOLD
    evidence: str = ""
    epoch: int = 0
    baseline: dict | None = None
    ewma: dict = field(default_factory=dict)
    thresholds: dict = field(default_factory=dict)
    streak: int = 0


def assess(rows, db, root, cfg, archive=True):
    events = replacements(db, root)
    bases = defaultdict(list)
    for record in db.execute(
        """SELECT id,tube,zone,grp,epoch,effective,label,n,stats,
            json_extract(sources,'$[0].mv_low') AS mv_low,json_extract(sources,'$[0].mv_high') AS mv_high,
            json_extract(sources,'$[0].tc_low') AS tc_low,json_extract(sources,'$[0].tc_high') AS tc_high
            FROM spike_baselines WHERE root=? ORDER BY effective,id""",
        (str(root),),
    ):
        base = dict(record)
        base["stats"] = json.loads(base["stats"])
        bases[base["grp"], base["epoch"]].append(base)
    running, results = {}, []
    tubes = defaultdict(list)
    for (grp, epoch), records in bases.items():
        for base in records:
            tubes[base["tube"], base["zone"], epoch].append(base)
    active = defaultdict(set)
    for r in sorted(rows, key=lambda row: (row.start, row.path, row.zone)):
        group = r.group()
        epoch = epoch_at(events, r)
        location = r.tube, r.zone, epoch
        base = next((b for b in reversed(bases[group, epoch]) if b["effective"] < r.start), None)
        item = Assessment(r, epoch=epoch, baseline=base)
        results.append(item)
        reason = r.quality
        if any(r.start < e["at"] <= r.end for e in events.get((r.tube, r.zone), ())):
            reason = "Run 도중 Heater 교체"
        if reason or r.rate is None:
            item.evidence = reason or "유효한 Spike TC 구간 없음"
            for g in active[location, r.recipe_group, r.mode]:
                running.pop(g, None)
            continue
        if not base or base["n"] < cfg.min_samples:
            if bases[group, epoch]:
                item.evidence = "정상 표본 부족 또는 기준선 적용 시각 이전"
            elif candidates := [b for b in tubes[location] if b["effective"] < r.start]:
                matching_mv = [b for b in candidates if (b["mv_low"], b["mv_high"]) == (r.mv_low, r.mv_high)]
                if not matching_mv:
                    mismatch = "승인 기준과 MV 범위 불일치"
                elif not any((b["tc_low"], b["tc_high"]) == (r.tc_low, r.tc_high) for b in matching_mv):
                    mismatch = "승인 기준과 초기 Spike TC 온도 대역 불일치"
                else:
                    mismatch = "일치하는 Recipe·기동·인접 출력 또는 분석 설정 기준 없음"
                item.evidence = f"{r.condition()} · {mismatch}"
            else:
                item.evidence = "정상 기준 미등록 · 승인 정상 Run 부족"
            continue
        center = base["stats"]["rate"]["center"]
        limit = max(cfg.rate_delta, cfg.sigma * base["stats"]["rate"]["spread"])
        previous, count, ref = running.get(group, (center, 0, None))
        if ref != base["id"]:
            previous, count = center, 0
        ewma = cfg.alpha * r.rate + (1 - cfg.alpha) * previous
        count = count + 1 if center - r.rate >= limit and center - ewma >= limit else 0
        item.streak = count
        item.ewma = {"rate": ewma}
        item.thresholds = {"rate": limit}
        item.state = SUSPECT if count >= cfg.consecutive else NORMAL
        delta = r.rate - center
        change = f"{abs(delta):.2f}°C/min 감소" if delta < 0 else f"{delta:+.2f}°C/min"
        item.evidence = (
            f"{r.zone} {item.state} · MV {r.mv_low:g}~{r.mv_high:g}% · Spike TC 상승률 "
            f"{center:.2f} → {r.rate:.2f}°C/min · 기준 대비 {change} "
            f"· 하락 조건 {count} Run 연속"
        )
        active[location, r.recipe_group, r.mode].add(group)
        running[group] = ewma, count, base["id"]
    if archive:
        snapshot = datetime.now().isoformat(timespec="seconds")
        rules = cfg.rules()
        records = []
        for a in results:
            r = a.row
            base_id = a.baseline["id"] if a.baseline else None
            payload = json.dumps(
                {"run": asdict(r), "rules": rules, "ewma": a.ewma, "thresholds": a.thresholds}, ensure_ascii=False
            )
            key = digest([str(root), base_id, a.epoch, a.state, a.evidence, payload])
            records.append(
                (key, str(root), r.tube, r.zone, r.start, snapshot, base_id, a.epoch, a.state, a.evidence, payload)
            )
        with db:
            db.executemany("INSERT OR IGNORE INTO spike_history VALUES(?,?,?,?,?,?,?,?,?,?,?)", records)
    return results


def previous_approvals(db, root, rows):
    """Only unchanged source runs from the old approval for this physical zone are candidates."""
    if not rows:
        return []
    first = rows[0]
    approved = set()
    for record in db.execute(
        "SELECT sources FROM heater_baselines WHERE root=? AND tube=? AND zone=?",
        (str(root), first.tube, first.zone),
    ):
        approved.update((src["path"], src.get("start"), src.get("stamp")) for src in json.loads(record[0]))
    return [i for i, r in enumerate(rows) if r.eligible() and (r.path, r.start, r.stamp) in approved]
