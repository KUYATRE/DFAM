"""Fixed-duration heater response to observed controller output episodes."""

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@dataclass
class Response:
    path: str
    tube: str
    zone: str
    start: str
    end: str
    recipe: str
    mode: str
    stamp: str
    tag_signature: str
    level: float | None = None
    mv_low: float | None = None
    mv_high: float | None = None
    tc_low: float | None = None
    tc_high: float | None = None
    neighbor_band: float | None = None
    entry_observed: bool = True
    recipe_group: str = ""
    rate: float | None = None
    power: float | None = None
    aborted: bool = False
    quality: str = ""
    windows: list = field(default_factory=list)
    exclusions: list = field(default_factory=list)
    idle_hours: float | None = None
    analysis_step: int | None = None

    def group(self):
        return digest(
            [
                "Spike",
                self.tube,
                self.zone,
                self.level,
                self.mv_low,
                self.mv_high,
                self.tc_low,
                self.tc_high,
                self.neighbor_band,
                self.entry_observed,
                self.recipe_group,
                self.mode,
                self.tag_signature,
            ]
        )

    def eligible(self):
        return self.rate is not None and not self.quality and not self.aborted

    def condition(self):
        step = f"Step {self.analysis_step} · " if self.analysis_step is not None else ""
        if self.level is None:
            return step + "비교 구간 없음"
        neighbor = "" if self.neighbor_band is None else f" · 인접 MV 대역 시작 {self.neighbor_band:g}%"
        return (
            step
            + f"MV {self.mv_low:g}~{self.mv_high:g}% · 시작 Spike {self.tc_low:g}~{self.tc_high:g}°C"
            + (f" · {self.recipe_group}" if self.recipe_group else "")
            + f" · {self.mode}"
            + neighbor
            + ("" if self.entry_observed else " · 인가 시작 미관측")
        )


def evaluate_window(sec, tc, mv, power, neighbors, a, b, cfg, bad_intervals, abort_at, *, begin=None):
    entry = sec[a]
    if begin is None:
        begin = entry + cfg.delay
    end = begin + cfg.window
    if abort_at is not None and end >= abort_at:
        return None, "Abort 이전 분석창 미확보"
    if any(lo <= end and hi >= entry for lo, hi in bad_intervals):
        return None, "중복·역순 또는 누락 타임스탬프"
    if b < len(sec) and sec[b] <= end:
        if not np.isfinite(mv[b]):
            return None, "MV 결측"
        if not 0 <= mv[b] <= 100:
            return None, "MV 범위 이상값"
    if sec[-1] < end or (b < len(sec) and sec[b] <= end):
        return None, "MV 유지시간 부족 또는 범위 이탈"
    first = int(np.searchsorted(sec, begin))
    after = int(np.searchsorted(sec, end, side="right"))
    right = int(np.searchsorted(sec, end))
    left = int(np.searchsorted(sec, begin, side="right")) - 1
    if np.any(np.diff(sec[a : right + 1]) > cfg.max_gap):
        return None, "인가·분석 구간 시간 결측"
    x, y = sec[first:after], tc[first:after]
    if len(x) < cfg.min_points:
        return None, "유효 샘플 수 부족"
    support = tc[left : right + 1]
    if not np.isfinite(support).all():
        return None, "Spike TC 결측"
    if (
        (support < cfg.tc_min).any()
        or (support > cfg.tc_max).any()
        or (np.abs(np.diff(support)) > cfg.max_tc_jump * np.diff(sec[left : right + 1])).any()
    ):
        return None, "Spike TC 범위 또는 급변 이상값"
    x_centered = x - x.mean()
    slope = 60 * (x_centered @ (y - y.mean())) / (x_centered @ x_centered)
    t = np.r_[begin, x[(x > begin) & (x < end)], end]
    avg_power = None
    if power is not None and np.isfinite(power[left : right + 1]).all():
        avg_power = float(
            np.trapezoid(np.interp(t, sec[left : right + 1], power[left : right + 1]), t) / cfg.window
        )
    adj = None
    if neighbors:
        nearby = [neighbor[left : right + 1] for neighbor in neighbors]
        if all(np.isfinite(n).all() for n in nearby):
            # MV is a held command up to the next timestamp.
            ix = np.searchsorted(sec, t[:-1], side="right") - 1
            adj = float(np.diff(t) @ np.mean([n[ix] for n in neighbors], axis=0) / cfg.window)
    return {
        "entry": float(entry),
        "begin": float(begin),
        "end": float(end),
        "count": len(x),
        "tc": float(np.interp(begin, sec[left : right + 1], support)),
        "rate": float(slope),
        "mv_min": float(mv[left:after].min()),
        "mv_max": float(mv[left:after].max()),
        "power": avg_power,
        "neighbor_mv": adj,
    }, ""


def extract_zone(base, cfg, sec, tc, mv, power, neighbors, bad_intervals, abort_at, step_bounds, step_numbers):
    groups = defaultdict(list)
    exclusions = []
    longest_hold = None
    reason = base.get("quality", "")
    step = base["analysis_step"]
    in_step = step_numbers == step if step_numbers is not None else np.zeros(len(sec), dtype=bool)
    spans = np.flatnonzero(np.diff(np.r_[False, in_step, False])).reshape(-1, 2)
    if not np.isfinite(tc).any():
        reason = "Spike TC 태그 누락 또는 유효 측정값 없음"
    elif not np.isfinite(mv).any():
        reason = "MV 태그 누락 또는 유효 측정값 없음"
    elif not reason and not len(spans):
        reason = "Step 번호 태그 누락" if step_numbers is None else f"Step {step} 기록 없음 · Step 번호 확인"
    if not reason:
        in_step &= (sec >= step_bounds[0]) & (sec < step_bounds[1])
        if not in_step.any():
            reason = f"Step {step}이 Boat In 다다음 Step ~ Boat Out 직전 범위 밖"
    if not reason:
        starts = sec[spans[:, 0]]
        stops = np.r_[sec, np.inf][spans[:, 1]]
        for level in cfg.levels:
            lo, hi = max(0, level - cfg.tolerance), min(100, level + cfg.tolerance)
            in_band = (mv >= lo) & (mv <= hi)
            edges = np.flatnonzero(np.diff(np.r_[False, in_band, False])).reshape(-1, 2)
            for a, b in edges:
                if in_step[a:b].any():
                    duration = float(sec[min(b, len(sec) - 1)] - sec[a])
                    longest_hold = max(longest_hold or 0, duration)
                begin = sec[a] + cfg.delay
                if begin < step_bounds[0]:
                    exclusions.append([float(sec[a]), level, "Boat In 다다음 Step 이전 분석창"])
                    continue
                if begin + cfg.window >= step_bounds[1]:
                    exclusions.append([float(sec[a]), level, "Boat Out 진입·이후 분석창"])
                    continue
                occurrence = starts.searchsorted(begin, side="right") - 1
                if occurrence < 0 or begin + cfg.window >= stops[occurrence]:
                    exclusions.append([float(sec[a]), level, f"Step {step} 밖 또는 Step 경계 통과"])
                    continue
                win, error = evaluate_window(sec, tc, mv, power, neighbors, a, b, cfg, bad_intervals, abort_at)
                if win and cfg.neighbor_width and win["neighbor_mv"] is None:
                    error = "인접 Zone MV 미확인"
                if error:
                    exclusions.append([float(sec[a]), level, error])
                    continue
                initial = math.floor(win["tc"] / cfg.tc_width) * cfg.tc_width
                neighbor = (
                    math.floor(win["neighbor_mv"] / cfg.neighbor_width) * cfg.neighbor_width
                    if cfg.neighbor_width
                    else None
                )
                observed = bool(a and np.isfinite(mv[a - 1]) and sec[a] - sec[a - 1] <= cfg.max_gap)
                groups[level, lo, hi, initial, neighbor, observed].append(win)
        if longest_hold is None:
            values = mv[in_step & np.isfinite(mv)]
            reason = (
                f"Step {step} 실측 MV {values.min():g}~{values.max():g}% · 설정 MV 범위 미진입"
                if len(values)
                else f"Step {step} MV 유효 측정값 없음"
            )
    if not groups:
        reasons = list(dict.fromkeys(e[2] for e in exclusions))
        if not reason and longest_hold is not None and longest_hold < cfg.delay + cfg.window:
            reasons.insert(
                0, f"Step {step}과 겹친 MV 대역 최장 유지 {longest_hold:g}초 / 필요 {cfg.delay + cfg.window:g}초"
            )
        return [
            Response(
                **{**base, "quality": reason or " · ".join(reasons) or "비교 가능한 MV 범위 진입 없음"},
                exclusions=exclusions,
            )
        ]
    rows = []
    for (level, lo, hi, initial, neighbor, observed), wins in groups.items():
        powers = [w["power"] for w in wins if w["power"] is not None]
        rows.append(
            Response(
                **base,
                level=level,
                mv_low=lo,
                mv_high=hi,
                tc_low=initial,
                tc_high=initial + cfg.tc_width,
                neighbor_band=neighbor,
                entry_observed=observed,
                windows=wins,
                exclusions=exclusions,
                rate=float(np.median([w["rate"] for w in wins])),
                power=float(np.median(powers)) if powers else None,
            )
        )
    return rows
