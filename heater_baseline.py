"""Immutable operator-approved reference sets, replacement epochs, and EWMA replay."""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from heater_life import digest
from heater_selection import AUTO, LEGACY, MANUAL, epoch_at, exclusion, limit, pools, propose, statistics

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
        CREATE TABLE IF NOT EXISTS heater_replacement_location(
            event INTEGER PRIMARY KEY, equipment TEXT, tube_number INTEGER);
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
        CREATE TABLE IF NOT EXISTS spike_selection(
            baseline INTEGER PRIMARY KEY, origin TEXT NOT NULL, audit TEXT NOT NULL, parent INTEGER);
        CREATE INDEX IF NOT EXISTS spike_baseline_scope ON spike_baselines(root,grp,epoch,id);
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


def add_replacement(db, root, tube, zone, when, reason, *, position=None):
    when = datetime.fromisoformat(when).isoformat(sep=" ")
    if not reason.strip():
        raise ValueError("교체 사유를 입력하세요.")
    with db:
        event = db.execute(
            "INSERT INTO heater_replacements(root,tube,zone,at,reason) VALUES(?,?,?,?,?)",
            (str(root), tube, zone, when, reason.strip()),
        )
        if position:
            db.execute("INSERT INTO heater_replacement_location VALUES(?,?,?)", (event.lastrowid, *position))


def validate(rows, cfg, events):
    if len({r.start for r in rows}) != len(rows) or len({r.path for r in rows}) != len(rows):
        raise ValueError("서로 다른 Run을 선택하세요.")
    if len(rows) < cfg.min_samples:
        raise ValueError(f"선정 Run {len(rows)}개 / 최소 {cfg.min_samples}개")
    for r in rows:
        if reason := exclusion(r, events):
            raise ValueError(f"{r.start} · {reason}")
    if len({(r.group(), epoch_at(events, r)) for r in rows}) != 1:
        raise ValueError("같은 비교 조건과 Heater 사용 기간의 Run만 선택할 수 있습니다.")


def insert_reference(db, root, rows, cfg, epoch, label, origin, audit, parent=None):
    rows = sorted(rows, key=lambda r: (r.start, r.path))
    stats = statistics(rows)
    audit = {**audit, "saved_limit": limit(stats, cfg)}
    sources = [
        {
            key: getattr(r, key)
            for key in ("start", "end", "path", "stamp", "rate", "power", "mv_low", "mv_high", "tc_low", "tc_high")
        }
        for r in rows
    ]
    r = rows[0]
    ref = db.execute(
        """INSERT INTO spike_baselines(root,tube,zone,grp,epoch,effective,created,label,n,stats,sources)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            str(root),
            r.tube,
            r.zone,
            r.group(),
            epoch,
            max(v.end for v in rows),
            datetime.now().isoformat(timespec="seconds"),
            label,
            len(rows),
            json.dumps(stats),
            json.dumps(sources, ensure_ascii=False),
        ),
    ).lastrowid
    if origin != LEGACY:
        db.execute(
            "INSERT INTO spike_selection VALUES(?,?,?,?)",
            (ref, origin, json.dumps(audit, ensure_ascii=False), parent),
        )
    return ref


def register(db, root, rows, cfg, label):
    """Import an explicitly approved v3.21 reference."""
    events = replacements(db, root)
    validate(rows, cfg, events)
    with db:
        return insert_reference(db, root, rows, cfg, epoch_at(events, rows[0]), label, LEGACY, {})


def versions(db, root, group, epoch):
    return [
        decode(b)
        for b in db.execute(
            """SELECT b.*,s.origin,s.audit,s.parent FROM spike_baselines b
        LEFT JOIN spike_selection s ON s.baseline=b.id WHERE root=? AND grp=? AND epoch=? ORDER BY b.id""",
            (str(root), group, epoch),
        )
    ]


def decode(record):
    b = dict(record)
    b["origin"] = b["origin"] or LEGACY
    b["audit"] = json.loads(b["audit"] or "{}")
    b["stats"] = json.loads(b["stats"])
    b["sources"] = json.loads(b["sources"])
    b["starts"] = {s["start"] for s in b["sources"]}
    return b


def confirmed_runs(db, root):
    result = defaultdict(set)
    for table in ("heater_baselines", "spike_baselines"):
        extra = (
            " AND NOT EXISTS (SELECT 1 FROM spike_selection WHERE baseline=b.id)"
            if table == "spike_baselines"
            else ""
        )
        args = (str(root),)
        for b in db.execute("SELECT tube,zone,sources FROM " + table + " b WHERE root=?" + extra, args):
            result[b["tube"], b["zone"]].update(
                (s["path"], s["start"], s.get("stamp")) for s in json.loads(b["sources"])
            )
    return result


def available(b, events):
    end = next((e["at"] for e in events.get((b["tube"], b["zone"]), ()) if e["at"] > min(b["starts"])), "")
    return bool(not end or b["effective"] < end) and all(
        next((e["id"] for e in reversed(events.get((b["tube"], b["zone"]), ())) if e["at"] <= start), 0)
        == b["epoch"]
        for start in b["starts"]
    )


def active_id(db, root, group, epoch, events):
    return next((b["id"] for b in reversed(versions(db, root, group, epoch)) if available(b, events)), None)


def save_change(db, root, rows, cfg, origin, audit, expected):
    # Acquire SQLite's writer lock before checking the preview's version and replacement period.
    with db:
        db.execute("UPDATE spike_selection SET parent=parent WHERE 0")
        events = replacements(db, root)
        validate(rows, cfg, events)
        r = rows[0]
        epoch = epoch_at(events, r)
        if epoch != audit["epoch"] or active_id(db, root, r.group(), epoch, events) != expected:
            raise ValueError("기준선 또는 교체 기록이 변경됐습니다. 다시 열어 확인하세요.")
        return insert_reference(db, root, rows, cfg, epoch, origin, origin, audit, expected)


def restore(db, root, group, epoch, target, expected):
    with db:
        db.execute("UPDATE spike_selection SET parent=parent WHERE 0")
        events = replacements(db, root)
        if active_id(db, root, group, epoch, events) != expected:
            raise ValueError("활성 기준선이 변경되었습니다.")
        old = next(
            (b for b in versions(db, root, group, epoch) if b["id"] == target and available(b, events)), None
        )
        if not old:
            raise ValueError("이 사용 기간에서 복원 가능한 기준선이 없습니다.")
        new = db.execute(
            """INSERT INTO spike_baselines(root,tube,zone,grp,epoch,effective,created,label,n,stats,sources)
            SELECT root,tube,zone,grp,epoch,effective,?,?,n,stats,sources FROM spike_baselines WHERE id=?""",
            (datetime.now().isoformat(timespec="seconds"), f"이전 기준 #{target} 복원", target),
        ).lastrowid
        audit = {**old["audit"], "restored_from": target}
        db.execute(
            "INSERT INTO spike_selection VALUES(?,?,?,?)",
            (new, MANUAL, json.dumps(audit, ensure_ascii=False), expected),
        )
    return new


def ensure_references(rows, db, root, cfg, events):
    grouped = pools(rows, events)
    unresolved = {}
    confirmed = confirmed_runs(db, root) if any(epoch for _, epoch in grouped) else {}
    existing = set()
    for record in db.execute(
        """SELECT b.*,s.audit,s.origin,s.parent FROM spike_baselines b
            LEFT JOIN spike_selection s ON b.id=s.baseline WHERE root=?""",
        (str(root),),
    ):
        base = decode(record)
        if available(base, events):
            existing.add((base["grp"], base["epoch"]))
    for (group, epoch), pool in grouped.items():
        if (group, epoch) in existing:
            continue
        first = pool.rows[0]
        selected, audit = propose(pool, cfg, confirmed.get((first.tube, first.zone), ()))
        audit["epoch"] = epoch
        if selected:
            try:
                save_change(db, root, selected, cfg, AUTO, audit, None)
            except ValueError:
                # Concurrent activation is authoritative; other changes require a fresh scan.
                if active_id(db, root, group, epoch, replacements(db, root)) is None:
                    raise
        else:
            unresolved[group, epoch] = audit
    return unresolved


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
    reference: dict | None = None
    selection: dict | None = None
    period: str = ""


def assess(rows, db, root, cfg, archive=True, *, automatic=True, scope=None):
    events = replacements(db, root)
    unresolved = ensure_references(rows, db, root, cfg, events) if automatic else {}
    bases = defaultdict(list)
    query = """SELECT b.*,s.origin,s.audit,s.parent FROM spike_baselines b
            LEFT JOIN spike_selection s ON s.baseline=b.id WHERE b.root=?"""
    args = (str(root),)
    if scope:
        query += " AND b.grp=? AND b.epoch=?"
        args += scope
    for record in db.execute(query + " ORDER BY b.id", args):
        base = decode(record)
        if available(base, events):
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
        refs = bases[group, epoch]
        current = refs[-1] if refs else None
        item = Assessment(
            r, epoch=epoch, baseline=base, reference=current, selection=unresolved.get((group, epoch))
        )
        periods = events.get((r.tube, r.zone), ())
        since = next((e["at"] for e in periods if e["id"] == epoch), "첫 교체 기록 이전")
        until = next((e["at"] for e in periods if e["at"] > r.start), "현재")
        item.period = f"{since} ~ {until}"
        results.append(item)
        reason = r.quality
        if any(r.start < e["at"] <= r.end for e in events.get((r.tube, r.zone), ())):
            reason = "Run 도중 Heater 교체"
        if reason or r.rate is None:
            item.evidence = reason or "유효한 Spike TC 구간 없음"
            for g in active[location, r.recipe_group, r.mode]:
                running.pop(g, None)
            continue
        if current and r.start in current["starts"]:
            item.baseline = None
            item.evidence = f"기준 #{current['id']} 선정 Run · 진단 제외"
            continue
        if not base or base["n"] < cfg.min_samples:
            if current:
                item.evidence = (
                    f"기준 #{current['id']} · {current['effective']} 이후 시작 Run부터 적용"
                    if not base
                    else f"기준 표본 {base['n']}개 / 최소 {cfg.min_samples}개"
                )
            else:
                item.evidence = (item.selection or {}).get("reason", "비교 가능한 정상 기준 없음")
                if tubes[location]:
                    item.evidence += " · 일치하는 활성 기준선 없음"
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
            if scope and (r.group(), a.epoch) != scope:
                continue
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


def replay_at(rows, db, root, cfg, through):
    """Replay in isolation; never import a later training set or an automatic search of future runs."""
    through = str(through)
    historical = [r for r in rows if r.end <= through]
    locations = {(r.tube, r.zone) for r in historical}
    with closing(connect(":memory:")) as tmp:

        def copy(table, record):
            tmp.execute("INSERT INTO " + table + " VALUES(" + ",".join("?" for _ in record) + ")", tuple(record))

        with tmp:
            for table, column in [
                ("heater_replacements", "at"),
                ("heater_baselines", "effective"),
                ("spike_baselines", "effective"),
            ]:
                for record in db.execute(
                    "SELECT * FROM " + table + " WHERE root=? AND " + column + "<=?", (str(root), through)
                ):
                    if (record["tube"], record["zone"]) not in locations:
                        continue
                    detail = None
                    if table == "spike_baselines":
                        detail = db.execute(
                            "SELECT * FROM spike_selection WHERE baseline=?", (record["id"],)
                        ).fetchone()
                        if detail:
                            audit = json.loads(detail["audit"])
                            if detail["origin"] == AUTO and audit.get("through", "") > through:
                                continue
                            if audit.get("through", "") > through:
                                detail = (detail["baseline"], detail["origin"], "{}", detail["parent"])
                    copy(table, record)
                    if detail:
                        copy("spike_selection", detail)
        return assess(historical, tmp, root, cfg, archive=False)
