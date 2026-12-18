"""Frozen Tube 1 reference cells. All source decisions use process time."""

from collections import defaultdict
from datetime import datetime
from math import floor, isfinite
from pathlib import Path
from statistics import median

from heater_measurements import MIN_RATE, Run


def key_for(zone, mv, tc):
    return f"{zone}|{mv:.12g}|{tc:.12g}"


def grouped_windows(run, zone, cfg, policy):
    groups = defaultdict(list)
    for w in run.zones[zone]["windows"]:
        if w["rate"] > MIN_RATE and isfinite(w["rate"]) and w["mv"] > 0 and policy.low <= w["tc"] < policy.high:
            band = floor(w["tc"] / cfg.tc_width) * cfg.tc_width
            groups[key_for(zone, w["level"], band)].append(w)
    return groups


def mad(values):
    center = median(values)
    return median(abs(v - center) for v in values)


def tube_one(runs):
    return sorted(
        (r for r in runs if r.tube == 1 and not Path(r.path).is_absolute()), key=lambda r: (r.start, r.path)
    )


def source_cell(run, zone, windows, anchor, ordinal, usage, policy):
    rates = [w["rate"] for w in windows]
    days = (datetime.fromisoformat(run.start) - datetime.fromisoformat(anchor["start"])).total_seconds() / 86400
    return dict(
        run.source(),
        zone=zone,
        rate=median(rates),
        windows=windows,
        samples=sum(w["count"] for w in windows),
        mad=mad(rates),
        ordinal=ordinal,
        days=days,
        late=days >= policy.late_days,
        hours=usage.get("hours", 0),
        epoch=usage.get("epoch", ""),
        manual=False,
        created=str(datetime.now()),
        available=run.end,
        anchor_id=anchor["uid"],
    )


def resolve_anchor(ordered, previous, selected):
    first = next((r for r in ordered if r.boat), None)
    anchor = previous.get("anchor") or selected or first
    if isinstance(anchor, Run):
        anchor = anchor.source()
    table = dict(
        anchor=anchor,
        cells=dict(previous.get("cells", {})),
        review=[],
        skipped=[],
        selected=bool(selected or previous.get("selected")),
        version=previous.get("version", 0),
    )
    if not anchor or not anchor["identity"][0]:
        table["review"].append("Tube 1 실행 Boat In 또는 기준 Recipe 미확인")
        return table
    if first and not table["selected"] and first.uid != anchor["uid"]:
        table["review"].append(f"Anchor 재검토 → {first.start} {first.recipe}")
    cells = table["cells"]
    stamps = {r.path: r.stamp for r in ordered}
    for k, source in [("Anchor", anchor), *cells.items()]:
        if source["path"] and stamps.get(source["path"]) != source["stamp"]:
            table["review"].append(f"{k} 원본 변경·삭제 · {source['path']}")
    return table


def matching_sources(table, ordered, missing, changed):
    """Preserve source ordinals while evaluating only new or modified measurements."""
    anchor = table["anchor"]
    ordinal = 0
    latest_source = max((c["start"] for c in table["cells"].values() if not c["manual"]), default="")
    for r in ordered:
        if not missing and r.start >= latest_source:
            break
        if r.equipment != anchor["equipment"] or (r.start, r.path) < (anchor["start"], anchor["path"]):
            continue
        if r.identity != anchor["identity"]:
            if r.identity[0] == anchor["identity"][0]:
                table["skipped"].append(f"{r.path} · ID/Revision/가열 조건 다름 {r.identity[1:]}")
            continue
        ordinal += 1
        if r.issue:
            table["skipped"].append(f"{r.path} · {r.issue}")
            continue
        if changed is None or r.path in changed:
            yield ordinal, r


def build_table(
    runs: list[Run], cfg, policy, *, usage=None, previous=None, selected=None, only=None, changed=None
) -> dict:
    """One pass over matching sources. Only a previously empty key can be assigned."""
    usage = usage or {}
    ordered = tube_one(runs)
    table = resolve_anchor(ordered, previous or {}, selected)
    anchor, cells = table["anchor"], table["cells"]
    if not anchor or not anchor["identity"][0]:
        return table
    if not previous or not previous["anchor"]:
        # A late first Boat In can unlock already cached successors.
        changed = None
    zones = {z for r in ordered for z in r.zones}
    missing = (
        {only}
        if only
        else {key_for(z, mv, t) for z in zones for mv in cfg.levels for t in policy.bands(cfg.tc_width)}
    ) - cells.keys()
    for ordinal, r in matching_sources(table, ordered, missing, changed):
        for zone in r.zones:
            observed = usage.get((r.uid, zone), {})
            if observed.get("crossing"):
                continue
            for k, windows in grouped_windows(r, zone, cfg, policy).items():
                if only and only != k:
                    continue
                if k in missing:
                    cells[k] = source_cell(r, zone, windows, anchor, ordinal, observed, policy)
                    missing.remove(k)
                elif k in cells and r.start < cells[k]["start"] and not cells[k]["manual"]:
                    table["review"].append(
                        f"{k} 이전 유효값 · {cells[k]['rate']:.3f} → "
                        f"{median(w['rate'] for w in windows):.3f} ({r.path})"
                    )
    return table


def modify(table, action, runs, cfg, policy, usage, *, key=None, value=None, selected=None, restore=None):
    """Generate a preview without mutating any published reference."""
    if action == "복원":
        return restore
    if action == "초기화":
        return dict(table, cells={}, paused=True, review=["초기화됨 · 재생성 또는 미확보 탐색 필요"])
    if action in ("재생성", "기준 Run 선택"):
        return build_table(runs, cfg, policy, usage=usage, selected=selected)
    if action == "미확보 탐색":
        return build_table(runs, cfg, policy, usage=usage, previous=table)
    cells = dict(table["cells"])
    if action == "Cell 재탐색":
        cells.pop(key, None)
        return build_table(runs, cfg, policy, usage=usage, previous=dict(table, cells=cells), only=key)
    if action != "수동 수정" or not table["anchor"] or not isfinite(value) or value <= MIN_RATE:
        raise ValueError("기준 Recipe 및 양의 기준값을 확인하세요.")
    now = str(datetime.now())
    cells[key] = dict(
        zone=key.split("|")[0],
        rate=value,
        windows=[],
        samples=0,
        mad=0.0,
        ordinal=0,
        days=None,
        late=False,
        hours=None,
        epoch="",
        manual=True,
        created=now,
        available=now,
        uid="",
        path="",
        stamp="",
        start=now,
        anchor_id=table["anchor"]["uid"],
    )
    return dict(table, cells=cells)


def summary(table, zone, cfg, policy):
    cells = [c for c in table["cells"].values() if c["zone"] == zone]
    total = len(policy.bands(cfg.tc_width)) * len(cfg.levels)
    sources = [c for c in cells if not c["manual"]]
    initial = sum(c["uid"] == c["anchor_id"] for c in sources)
    return dict(
        total=total,
        initial=initial,
        extra=len(sources) - initial,
        manual=len(cells) - len(sources),
        missing=total - len(cells),
        percent=100 * len(cells) / total,
        runs=len({c["uid"] for c in sources}),
        last=max((c["start"] for c in sources), default="N/A"),
        days=max((c["days"] for c in sources), default=0),
    )
