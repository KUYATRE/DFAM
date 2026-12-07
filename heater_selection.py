"""Reproducible candidate scoring for one comparison condition and heater service period."""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

import numpy as np

AUTO = "자동 생성"
MANUAL = "수동 수정"
LEGACY = "기존 승인 기준선"


def epoch_at(events, row):
    return next((e["id"] for e in reversed(events.get((row.tube, row.zone), ())) if e["at"] <= row.start), 0)


def overlap(events, row):
    return any(row.start < e["at"] <= row.end for e in events.get((row.tube, row.zone), ()))


def exclusion(row, events):
    if overlap(events, row):
        return "Run 도중 Heater 교체"
    if row.aborted:
        return "Abort Run"
    if row.quality or row.rate is None or not math.isfinite(row.rate):
        return row.quality or "유효 Spike TC·MV 분석창 없음"
    for _, level, reason in row.exclusions:
        if level == row.level and any(term in reason for term in ("결측", "타임스탬프", "이상값", "샘플 수")):
            return reason
    return ""


@dataclass
class Pool:
    rows: list
    excluded: dict
    anchor: str
    epoch: int


def pools(rows, events):
    """Keep unidentifiable runs as barriers only for their matching operating context."""
    grouped = defaultdict(list)
    unidentified = defaultdict(list)
    anchors = {}
    periods = {e["id"]: e["at"] for entries in events.values() for e in entries}
    for row in sorted(rows, key=lambda r: (r.start, r.path)):
        epoch = epoch_at(events, row)
        loc = (row.tube, row.zone, epoch)
        anchors.setdefault(loc, periods.get(epoch, row.start))
        if row.level is None:
            unidentified[loc, row.recipe_group, row.mode].append(row)
        else:
            grouped[row.group(), epoch].append(row)
    result = {}
    for key, same in grouped.items():
        first = same[0]
        loc = first.tube, first.zone, key[1]
        stream = sorted(same + unidentified[loc, first.recipe_group, first.mode], key=lambda r: (r.start, r.path))
        seen = set()
        unique = []
        rejected = {}
        for row in stream:
            if row.start in seen:
                continue
            seen.add(row.start)
            unique.append(row)
            why = exclusion(row, events)
            if why:
                rejected[row.start] = why
        result[key] = Pool(unique, rejected, anchors[loc], key[1])
    return result


def statistics(rows):
    stats = {}
    for key in ("rate", "power"):
        values = np.array([getattr(r, key) for r in rows if getattr(r, key) is not None])
        if values.size:
            median = float(np.median(values))
            stats[key] = {
                "center": median,
                "spread": float(1.4826 * np.median(np.abs(values - median))),
                "n": len(values),
            }
    return stats


def limit(stats, cfg):
    return max(cfg.rate_delta, cfg.sigma * stats["rate"]["spread"])


def propose(pool, cfg, confirmed=()):
    n = cfg.min_samples
    if n < 2 or min(cfg.age_weight, cfg.speed_weight) < 0 or cfg.age_weight + cfg.speed_weight <= 0:
        raise ValueError("자동 선정에는 최소 2 Run과 양수인 가중치 합계가 필요합니다.")
    valid = sum(r.start not in pool.excluded for r in pool.rows)
    audit = {
        "total": valid,
        "anchor": pool.anchor,
        "through": max((r.end for r in pool.rows), default=""),
        "minimum": n,
        "range_limit": cfg.stable_range,
        "decline_limit": cfg.stable_decline,
        "weights": [cfg.age_weight, cfg.speed_weight],
        "candidates": [],
        "winner": None,
        "excluded": [[r.start, r.path, pool.excluded[r.start]] for r in pool.rows if r.start in pool.excluded],
    }
    chosen = []
    best = None
    reasons = Counter()
    index = np.arange(n) - (n - 1) / 2
    for i in range(len(pool.rows) - n + 1):
        sample = pool.rows[i : i + n]
        if any(r.start in pool.excluded for r in sample):
            continue
        rates = np.array([r.rate for r in sample])
        center = float(np.median(rates))
        spread = float(1.4826 * np.median(np.abs(rates - center)))
        width = float(np.ptp(rates))
        slope = float(index @ rates / (index @ index))
        age = (
            datetime.fromisoformat(sample[0].start) - datetime.fromisoformat(pool.anchor)
        ).total_seconds() / 86400
        time_score = 100 / (1 + max(0, age) / 30)
        speed_score = 50 + 100 * math.atan(center / 10) / math.pi
        score = (cfg.age_weight * time_score + cfg.speed_weight * speed_score) / (cfg.age_weight + cfg.speed_weight)
        failures = []
        if width > cfg.stable_range:
            failures.append("허용 변동폭 초과")
        if max(abs(rates - center)) > max(cfg.stable_range / 2, 3 * spread):
            failures.append("단발 편차")
        if slope < -cfg.stable_decline or (n >= 3 and np.all(np.diff(rates) < -1e-8)):
            failures.append("하락 추세")
        verified = bool(pool.epoch and all((r.path, r.start, r.stamp) in confirmed for r in sample))
        candidate = {
            "start": sample[0].start,
            "last": sample[-1].start,
            "end": max(r.end for r in sample),
            "n": n,
            "center": center,
            "spread": spread,
            "width": width,
            "slope": slope,
            "age": time_score,
            "speed": speed_score,
            "score": score,
            "confirmed": verified,
            "reason": " · ".join(failures),
        }
        audit["candidates"].append(candidate)
        reasons.update(failures)
        if failures:
            continue
        # Windows are visited in actual start-time order. Equal scores keep the earliest.
        order = (verified, round(score, 9))
        if best is None or order > best:
            chosen = sample
            audit["winner"] = len(audit["candidates"]) - 1
            best = order
    if valid < n:
        reason = f"비교 가능한 Run {valid}개 / 최소 {n}개"
    elif not audit["candidates"]:
        reason = f"유효 {valid} Run · 제외 Run을 건너지 않는 연속 {n}개 구간 없음"
    elif not chosen:
        reason = "최소 표본 수 충족 / 안정 구간 없음 · " + ", ".join(f"{k} {v}구간" for k, v in reasons.items())
    else:
        reason = ""
    audit["reason"] = reason
    return chosen, audit
