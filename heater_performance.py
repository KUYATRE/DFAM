"""SQLite reference revisions and performance evaluation, called by HeaterScan only."""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime

from heater_forecast import Trend, compare, observed_usage
from heater_matrix import build_table, grouped_windows, tube_one
from heater_measurements import Measurements, MODEL, Policy
from heater_spike import digest


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS hpi_versions(
            id INTEGER PRIMARY KEY, root TEXT, scope TEXT, equipment TEXT,
            created TEXT, reason TEXT, payload TEXT);
        CREATE INDEX IF NOT EXISTS hpi_version_lookup ON hpi_versions(root,scope,equipment,id);
        CREATE TABLE IF NOT EXISTS hpi_inventory(
            root TEXT, scope TEXT, equipment TEXT, stamps TEXT, PRIMARY KEY(root,scope,equipment));
        CREATE TABLE IF NOT EXISTS hpi_scores(
            root TEXT, scope TEXT, path TEXT, zone TEXT, signature TEXT, payload TEXT,
            PRIMARY KEY(root,scope,path,zone));
        CREATE TABLE IF NOT EXISTS hpi_history(
            root TEXT, scope TEXT, uid TEXT, zone TEXT, version INTEGER, created TEXT, payload TEXT,
            PRIMARY KEY(root,scope,uid,zone));
    """)


def versions(db, key):
    return list(
        db.execute(
            """SELECT id,created,reason FROM hpi_versions
                              WHERE root=? AND scope=? AND equipment=? ORDER BY id DESC""",
            key,
        )
    )


def load_table(db, key, version=None):
    sql = "SELECT payload FROM hpi_versions WHERE root=? AND scope=? AND equipment=?"
    row = (
        db.execute(sql + " AND id=?", (*key, version))
        if version
        else db.execute(sql + " ORDER BY id DESC LIMIT 1", key)
    ).fetchone()
    if row:
        return json.loads(row[0])
    return None


def publish(db, key, table, reason, expected, *, operator=False):
    """Append-only revision. Caller owns transaction, including the optimistic concurrency check."""
    if not reason.strip():
        raise ValueError("변경 사유를 입력하세요.")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    old = load_table(db, key)
    if (old or {}).get("version", 0) != expected:
        raise ValueError("기준표가 변경되었습니다. 새로 고침 후 확인하세요.")
    now = str(datetime.now())
    if operator and old:
        table = dict(table, settings=old.get("settings", {}))
    version = db.execute("INSERT INTO hpi_versions VALUES(NULL,?,?,?,?,?,NULL)", (*key, now, reason)).lastrowid
    cells = {}
    for k, c in table["cells"].items():
        if (old or {}).get("cells", {}).get(k) == c:
            cells[k] = c
        else:
            cells[k] = dict(c, version=version, available=now if operator else c["available"])
    result = dict(table, cells=cells, version=version, created=now, model=MODEL, scope=key[1], reason=reason)
    db.execute("UPDATE hpi_versions SET payload=? WHERE id=?", (encode(result), version))
    return result


def reference(db, key, runs, cfg, policy, usage):
    old = load_table(db, key)
    if old and old.get("paused"):
        return old
    stamps = {r.path: r.stamp for r in tube_one(runs)}
    row = db.execute(
        "SELECT stamps FROM hpi_inventory WHERE root=? AND scope=? AND equipment=?", key
    ).fetchone()
    before = json.loads(row[0]) if row else {}
    changed = {k for k, v in stamps.items() if v != before.get(k)}
    if old and row and before == stamps:
        return old
    db.execute("INSERT OR REPLACE INTO hpi_inventory VALUES(?,?,?,?)", (*key, encode(stamps)))
    new = build_table(runs, cfg, policy, usage=usage, previous=old, changed=changed if old else None)
    if old and old["anchor"]:
        new["review"] = list(dict.fromkeys(old["review"] + new["review"]))
        if all(old[k] == new[k] for k in ("cells", "anchor", "review")):
            return dict(old, skipped=new["skipped"])
    new["settings"] = dict(protocol=cfg.protocol(), width=cfg.tc_width, policy=asdict(policy))
    return publish(
        db,
        key,
        new,
        "최초 자동 생성" if not old else "신규 원본 · 미확보 자동 보충",
        (old or {}).get("version", 0),
    )


@dataclass
class Dashboard:
    scope: str
    runs: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    tables: dict = field(default_factory=dict)
    positions: dict = field(default_factory=dict)
    historical: dict = field(default_factory=dict)
    waiting: dict = field(default_factory=dict)

    def resmooth(self, policy: Policy):
        """A change to alpha or HHI status boundaries cannot change raw regression or the archive."""
        positions = {}
        for location, points in self.positions.items():
            updated = []
            trend = Trend(policy)
            for original in points:
                if updated and updated[-1]["epoch"] != original["epoch"]:
                    trend = Trend(policy)
                point = original.copy()
                trend.smooth(point)
                updated.append(point)
            positions[location] = updated
        return replace(self, positions=positions)


def smoothing_only(before, after):
    if replace(before, performance={}) != replace(after, performance={}):
        return False
    old, new = Policy(**before.performance), Policy(**after.performance)
    return replace(old, alpha=new.alpha, normal=new.normal, attention=new.attention, warning=new.warning) == new


def cached_comparison(data, run, zone, cells, crossing, cache):
    groups = {} if crossing else grouped_windows(run, zone, data.cfg, data.policy)
    signature = digest([run.stamp, crossing, {k: cells[k]["version"] for k in groups if k in cells}])
    row = cache.get((run.path, zone))
    if row and row["signature"] == signature:
        return json.loads(row["payload"])
    score = compare(run, zone, groups, cells)
    data.db.execute(
        "INSERT OR REPLACE INTO hpi_scores VALUES(?,?,?,?,?,?)",
        (data.root, data.scope, run.path, zone, signature, encode(score)),
    )
    return score


def zone_cells(table, zone, usage, policy):
    selected = {}
    for k, c in table["cells"].items():
        if c["zone"] != zone:
            continue
        epoch = usage.get((c["uid"], zone), {}).get("epoch", c["epoch"])
        selected[k] = dict(c, epoch=epoch, late=c["days"] is not None and c["days"] >= policy.late_days)
    return selected


def evaluate_position(data, report, location, runs, cache, archive):
    machine, _, zone = location
    cfg, p = data.cfg, data.policy
    table = report.tables[machine]
    cells = zone_cells(table, zone, report.usage, p)
    total = len(cfg.levels) * len(p.bands(cfg.tc_width))
    current, historical = [], []
    replay_until = max((i for i, r in enumerate(runs) if (r.uid, zone) not in archive), default=-1)
    epoch = None
    for i, r in enumerate(runs):
        usage = report.usage[r.uid, zone]
        if usage["epoch"] != epoch:
            epoch = usage["epoch"]
            live, replay = Trend(p), Trend(p)
        base = dict(
            usage,
            uid=r.uid,
            path=r.path,
            start=r.start,
            end=r.end,
            recipe=r.recipe,
            same=bool(table["anchor"] and table["anchor"]["identity"] == r.identity),
        )
        score = cached_comparison(data, r, zone, cells, usage["crossing"], cache)
        point = dict(base, **score, version=table["version"])
        point["acquired"] = any(c["uid"] == r.uid for c in cells.values())
        live.update(point, cells, total, table["review"])
        current.append(point)
        if i > replay_until:
            historical.append(json.loads(archive[r.uid, zone]))
            continue
        # Replay with only measurements available at the end of this Run.
        known = {k: c for k, c in cells.items() if c["available"] <= r.end}
        if len(known) != len(cells):
            groups = {} if usage["crossing"] else grouped_windows(r, zone, cfg, p)
            score = compare(r, zone, groups, known)
        version = max((c["version"] for c in known.values()), default=0)
        past = dict(base, **score, version=version)
        replay.update(past, known, total, [])
        saved = archive.get((r.uid, zone))
        if saved:
            past = json.loads(saved)
        else:
            data.db.execute(
                "INSERT OR IGNORE INTO hpi_history VALUES(?,?,?,?,?,?,?)",
                (
                    data.root,
                    data.scope,
                    r.uid,
                    zone,
                    version,
                    str(datetime.now()),
                    encode(dict(past, policy=asdict(p), stamp=r.stamp)),
                ),
            )
        historical.append(past)
    report.positions[location] = current
    report.historical[location] = historical


def service_events(db, root, positions):
    """Prefer explicit equipment and Tube. Earlier registrations used a relative Tube folder."""
    events = defaultdict(list)
    aliases = defaultdict(set)
    for location, runs in positions.items():
        for r in runs:
            aliases[r.location, location[2]].add(location)
    for event in db.execute(
        """SELECT r.*,l.equipment,l.tube_number FROM heater_replacements r
                               LEFT JOIN heater_replacement_location l ON r.id=l.event WHERE root=? ORDER BY at""",
        (root,),
    ):
        if event["equipment"]:
            events[event["equipment"], event["tube_number"], event["zone"]].append(event)
        else:
            for loc in aliases[event["tube"], event["zone"]]:
                events[loc].append(event)
    return events


def analyze(data: Measurements, cancelled=lambda: False) -> Dashboard:
    db, root = data.db, data.root
    report = Dashboard(data.scope)
    machines, positions = defaultdict(list), defaultdict(list)
    for r in sorted(data.runs, key=lambda run: (run.start, run.path)):
        if not r.tube or r.uid in report.runs:
            continue
        report.runs[r.uid] = r
        machines[r.equipment].append(r)
        for zone in r.zones:
            positions[r.equipment, r.tube, zone].append(r)
    events = service_events(db, root, positions)
    for location, runs in positions.items():
        zone = location[2]
        changes = events[location]
        if changes and changes[-1]["at"] > runs[-1].end:
            report.waiting[location] = changes[-1]["at"]
        report.usage.update(observed_usage(runs, zone, {(runs[0].location, zone): changes}, data.policy))
    data.prune()
    for machine, runs in machines.items():
        key = root, data.scope, machine
        report.tables[machine] = reference(db, key, runs, data.cfg, data.policy, report.usage)
    params = root, data.scope
    cache = {
        (r["path"], r["zone"]): r
        for r in db.execute("SELECT * FROM hpi_scores WHERE root=? AND scope=?", params)
    }
    archive = {
        (r["uid"], r["zone"]): r["payload"]
        for r in db.execute("SELECT uid,zone,payload FROM hpi_history WHERE root=? AND scope=?", params)
    }
    for path, zone in cache:
        if path not in data.paths:
            db.execute(
                "DELETE FROM hpi_scores WHERE root=? AND scope=? AND path=? AND zone=?", (*params, path, zone)
            )
    for location, runs in positions.items():
        if cancelled():
            db.rollback()
            return Dashboard(data.scope)
        evaluate_position(data, report, location, runs, cache, archive)
    db.commit()
    return report
