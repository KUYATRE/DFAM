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
CAUTION = "출력 여유 감소 주의"
SUSPECT = "가열 성능 저하 의심"
HOLD = "판정 보류"
METRICS = {
    "mv": "평균 MV (%)",
    "duration": "도달시간 (s)",
    "rate": "승온 속도 (°C/min)",
    "saturation": "상한 근접 비율 (%)",
    "cap_seconds": "상한 근접 시간 (s)",
    "lag": "평균 SV−PV (°C)",
    "power": "평균 실측 전력 (kW)",
    "energy": "실측 에너지 (kWh)",
}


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
        raise ValueError("같은 운전 조건의 완전한 정상 승온 구간만 등록할 수 있습니다.")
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
            """INSERT INTO heater_baselines(root,tube,zone,grp,epoch,effective,created,label,n,stats,sources)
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
    for record in db.execute("SELECT * FROM heater_baselines WHERE root=? ORDER BY effective,id", (str(root),)):
        base = dict(record)
        base["stats"] = json.loads(base["stats"])
        base.pop("sources")
        bases[base["grp"], base["epoch"]].append(base)
    running, results = {}, []
    by_run = defaultdict(list)
    for r in rows:
        by_run[r.start, r.tube, r.zone, r.recipe].append(r)
    condition_groups = defaultdict(set)
    for (_, tube, zone, recipe), run_rows in sorted(by_run.items()):
        for r in run_rows:
            group = r.group()
            condition = tube, zone, recipe, r.mode, r.low, r.high
            if r.step == "—":
                for missing in condition_groups[condition]:
                    running.pop(missing, None)
            condition_groups[condition].add(group)
            epoch = epoch_at(events, r)
            base = next((b for b in reversed(bases[group, epoch]) if b["effective"] < r.start), None)
            item = Assessment(r, epoch=epoch, baseline=base)
            results.append(item)
            reason = r.quality
            if any(r.start < e["at"] <= r.end for e in events.get((tube, zone), ())):
                reason = "Run 도중 Heater 교체"
            if reason or not r.eligible() or base is None or base["n"] < cfg.min_samples:
                item.evidence = reason or (
                    "정상 기준선 미등록 또는 기준 적용일 이전" if not base else "비교 표본 또는 지표 부족"
                )
                # An invalid sample can lack the cap and thus have a different group key.
                if reason:
                    for affected in condition_groups[condition, r.step]:
                        running.pop(affected, None)
                running.pop(group, None)
                continue
            condition_groups[condition, r.step].add(group)
            stats = base["stats"]
            center = {k: v["center"] for k, v in stats.items()}
            previous, kind, count, base_id = running.get(group, (center, None, 0, None))
            if base_id != base["id"]:
                previous, kind, count = center, None, 0
            ewma = {
                k: cfg.alpha * getattr(r, k) + (1 - cfg.alpha) * previous.get(k, center[k])
                for k in center
                if getattr(r, k) is not None
            }
            floors = {
                "mv": cfg.mv_delta,
                "duration": center["duration"] * cfg.duration_pct / 100,
                "lag": cfg.lag_delta,
                "saturation": cfg.saturation_delta,
            }
            limits = {k: max(v, cfg.sigma * stats[k]["spread"]) for k, v in floors.items()}

            high = {
                k: ewma[k] - center[k] >= limit and getattr(r, k) - center[k] >= limit
                for k, limit in limits.items()
            }
            bad_time, bad_lag = high["duration"], high["lag"]
            if high["saturation"] and (bad_time or bad_lag):
                candidate = SUSPECT
                keys = ["saturation", "duration" if bad_time else "lag"]
            elif (
                high["mv"]
                and r.duration - center["duration"] < limits["duration"]
                and r.lag - center["lag"] < limits["lag"]
            ):
                candidate, keys = CAUTION, ["mv", "duration"]
            else:
                candidate, keys = NORMAL, ["mv", "duration"]
            count = count + 1 if kind == candidate else 1
            item.ewma, item.thresholds, item.streak = ewma, limits, count
            item.state = candidate if count >= cfg.consecutive else NORMAL
            pieces = []
            for k in keys:
                diff = getattr(r, k) - center[k]
                unit = "%p" if k in ("mv", "saturation") else ("초" if k == "duration" else "°C")
                pieces.append(f"{METRICS[k]} {getattr(r, k):.2f} / 기준 {center[k]:.2f} ({diff:+.2f}{unit})")
            item.evidence = " · ".join(pieces)
            if candidate != NORMAL:
                item.evidence += f" · {candidate} 조건 {count}회 연속 / 설정 {cfg.consecutive}회"
            running[group] = ewma, candidate, count, base["id"]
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
            db.executemany("INSERT OR IGNORE INTO heater_history VALUES(?,?,?,?,?,?,?,?,?,?,?)", records)
    return results
