"""Estimate heating performance from completed runs in eight-hour ProcLog files."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil
from pathlib import Path
import re

import numpy as np
import pandas as pd

from gas_usage import proc_log_period


CHANNEL = re.compile(r"zone(\d+)\((sp|spike|profile)\)")
METADATA = {"time", "recipename", "stepno", "stepname", "eqpid", "jobno", "tubeid"}
WINDOW = 8


@dataclass(frozen=True, order=True)
class Channel:
    tube: str
    recipe: str
    step: str
    occurrence: int
    program: str
    zone: int
    tc: str


@dataclass(frozen=True)
class Reading:
    run: int
    start: pd.Timestamp
    initial: float
    target: float
    peak: float
    minutes: float
    reach_minutes: float | None
    rate: float
    required: float
    ramp_minutes: float
    set_change: float


@dataclass(frozen=True)
class Forecast:
    status: str
    count: int
    slope: float | None = None
    remaining: int | None = None


def forecast(history):
    """Compare consecutive runs under similar demand and extrapolate to today's required rate."""
    last = history[-1]
    recent = [last]
    for prev in reversed(history[:-1]):
        if last.reach_minutes is not None and len(recent) == WINDOW:
            break
        if (prev.run + 1 != recent[-1].run
                or abs(prev.minutes - last.minutes) > 0.2 * last.minutes
                or abs((prev.target - prev.initial) - (last.target - last.initial))
                    > 0.2 * (last.target - last.initial)
                or abs(prev.set_change - last.set_change) > max(2, 0.2 * last.set_change)
                or abs(prev.ramp_minutes - last.ramp_minutes) > 0.2 * last.minutes):
            break
        recent.append(prev)
    n = len(recent)
    if last.reach_minutes is None:
        if n >= 2 and recent[1].reach_minutes is None:
            status = ("반복 미도달 · 수명 종료 의심" if any(r.reach_minutes is not None for r in recent)
                      else "반복 미도달 · 정상 도달 이력 확인 필요")
            return Forecast(status, n)
        return Forecast("최근 Run 목표 미도달", n)
    if n < 4:
        return Forecast("비교 Run 부족", n)
    rates = np.array([r.rate for r in reversed(recent)])
    x = np.arange(n)
    slope, intercept = np.polyfit(x, rates, 1)
    total = np.sum((rates - rates.mean()) ** 2)
    if slope >= 0 or total == 0 or -slope * (n - 1) < 0.05 * rates[0]:
        return Forecast("뚜렷한 저하 없음", n)
    fit = 1 - np.sum((rates - (intercept + slope * x)) ** 2) / total
    if fit < 0.7 or np.count_nonzero(np.diff(rates) < 0) < ceil((n - 1) * 0.65):
        return Forecast("추세 불확실", n)
    remaining = max(1, ceil((last.rate - last.required) / -slope))
    return Forecast("승온 속도 저하", n, float(slope), remaining)


def _reading(times, sp, tc, tolerance, run, start):
    """Measure until the first sustained attainment, or over the entire available window."""
    distinct = np.r_[np.diff(times) > 0, True]
    times, sp, tc = times[distinct], sp[distinct], tc[distinct]
    if len(tc) < 4 or not np.isfinite(tc).all():
        return None
    target = sp[-1]
    threshold = target - tolerance
    # Ignore an initial equilibrium hold before the first heating demand.
    ramp = np.flatnonzero(np.diff(sp) > 0)
    demand = np.flatnonzero(tc < sp - tolerance)
    starts = [int(values[0]) for values in (demand, ramp) if len(values)]
    if not starts:
        return None
    i = min(starts)
    times, tc, sp = times[i:], tc[i:], sp[i:]
    if len(tc) < 4 or tc[0] >= threshold or times[-1] <= times[0]:
        return None
    elapsed = (times - times[0]) / 60
    # Three consecutive observations suppress isolated TC spikes.
    sustained = np.minimum.reduce([tc[:-2], tc[1:-1], tc[2:]])
    hit = np.flatnonzero((sp[:-2] == target) & (sustained >= threshold))
    reached = float(elapsed[hit[0]]) if len(hit) else None
    if reached == 0:
        return None
    required = (threshold - tc[0]) / elapsed[-1]
    peak = float(sustained.max())
    rate = ((threshold - tc[0]) / reached if reached is not None
            else max(0.0, peak - tc[0]) / elapsed[-1])
    return Reading(run, start, float(tc[0]), float(target), peak, float(elapsed[-1]), reached,
                   float(rate), float(required), float(elapsed[np.argmax(sp)]), float(target - sp[0]))


def _measure_run(frame, tube, recipe, number, tolerance, histories):
    names = frame["stepname"]
    # Handling steps can cool the TC on purpose. Preserve subsequent heating and soak time.
    active = ~names.isin({"process start", "process end", "boat in", "boat out", "ready"})
    times = (frame["time"] - frame["time"].iloc[0]).dt.total_seconds().to_numpy()
    start = frame["time"].iloc[0]
    for col in frame:
        channel = CHANNEL.fullmatch(col)
        if not channel or channel[2] != "sp":
            continue
        zone = channel[1]
        sp = frame[col].to_numpy(dtype=float)
        # A lower setpoint ends the previous heating program. A rise, including a
        # staircase ramp followed by a hold, belongs to the same target window.
        splits = np.flatnonzero((np.diff(sp) < 0) | (np.diff(active.to_numpy()) != 0)) + 1
        occurrences = Counter()
        for a, b in zip([0, *splits], [*splits, len(frame)]):
            if not active.iloc[a] or b - a < 4 or not np.isfinite(sp[a:b]).all():
                continue
            step = str(frame["stepno"].iloc[a]) + " " + names.iloc[a]
            occurrences[step] += 1
            program = "상승" if sp[b - 1] > sp[a] else "고정"
            for tc in ("Spike", "Profile"):
                sensor = f"zone{zone}({tc.lower()})"
                if sensor not in frame:
                    continue
                value = _reading(times[a:b], sp[a:b], frame[sensor].to_numpy(dtype=float)[a:b],
                                 tolerance, number, start)
                if value:
                    key = Channel(tube, recipe, step, occurrences[step], program, int(zone), tc)
                    histories[key].append(value)


def _column(name):
    return re.sub(r"[\s_\ufeff]+", "", name).casefold()


def _read_shift(path):
    def wanted(name):
        name = _column(name)
        return name in METADATA or bool(CHANNEL.fullmatch(name))
    for encoding in ("utf-8-sig", "cp949"):
        try:
            frame = pd.read_csv(path, usecols=wanted, encoding=encoding, low_memory=False)
            break
        except UnicodeDecodeError:
            if encoding == "cp949":
                raise
    frame.columns = [_column(c) for c in frame.columns]
    if not {"time", "recipename", "stepname", "stepno"}.issubset(frame):
        raise ValueError("Time, Recipe Name, Step Name 또는 Step No 열 누락")
    if not any(CHANNEL.fullmatch(c) and not c.endswith("(sp)") and
               c.split("(")[0] + "(sp)" in frame for c in frame):
        raise ValueError("같은 Zone의 SP와 Spike 또는 Profile 열이 필요합니다.")
    frame["time"] = pd.to_datetime(frame["time"].astype("string"), errors="coerce", format="mixed")
    frame["stepname"] = frame["stepname"].fillna("").astype(str).str.strip().str.casefold()
    for col in frame:
        if CHANNEL.fullmatch(col):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame


def analyze_folder(root, tolerance=2.0, cancelled=lambda: False, progress=lambda message: None):
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"ProcLog 폴더를 찾을 수 없습니다. {root}")
    shifts = []
    histories, counts, issues = defaultdict(list), Counter(), []
    for path in root.rglob("*.csv"):
        if cancelled():
            return {}, []
        period = proc_log_period(path)
        if period:
            shifts.append((period[0], period[1][0], path))
    if not shifts:
        raise ValueError("TUBE##_YYMMDD_0/8/16.csv 형식의 ProcLog 파일이 없습니다.")
    # Carry at most one unfinished run per equipment/tube into the next shift.
    pending = {}
    seen = set()
    for i, (tube, period, path) in enumerate(sorted(shifts), 1):
        if cancelled():
            return {}, []
        progress(f"ProcLog {i}/{len(shifts)} · {path.name}")
        try:
            shift = _read_shift(path)
        except (OSError, ValueError) as exc:
            issues.append(f"{path.name} · {exc}")
            continue
        if "eqpid" not in shift:
            shift["eqpid"] = ""
        for equipment, frame in shift.groupby("eqpid", dropna=False, sort=False):
            label = f"{equipment} / {tube}" if str(equipment).strip() else tube
            if (label, period) in seen:
                issues.append(f"{path.name} · 중복 교대 로그 제외 ({label})")
                continue
            seen.add((label, period))
            previous = pending.pop(label, None)
            if previous is not None:
                frame = pd.concat([previous, frame], ignore_index=True)
            names = frame["stepname"].reset_index(drop=True)
            starts = np.flatnonzero(names.eq("process start") & names.shift().ne("process start"))
            ends = np.flatnonzero(names.eq("process end"))
            for j, a in enumerate(starts):
                if cancelled():
                    return {}, []
                stop = starts[j + 1] if j + 1 < len(starts) else len(frame)
                e = ends.searchsorted(a)
                recipe = str(frame["recipename"].iloc[a]).strip()
                if e == len(ends) or ends[e] >= stop:
                    if stop == len(frame) and not names.iloc[a:stop].eq("ready").any():
                        pending[label] = frame.iloc[a:stop].copy()
                    else:
                        counts[label, recipe] += 1
                        issues.append(f"{label} · {frame['time'].iloc[a]} · 종료 기록 없는 Run 제외")
                    continue
                run = frame.iloc[a:ends[e] + 1]
                counts[label, recipe] += 1
                delta = run["time"].diff().dt.total_seconds().iloc[1:]
                if (not recipe or run["recipename"].isna().any() or run["recipename"].nunique() != 1
                        or run["stepname"].isin({"ready", ""}).any() or run["time"].isna().any()
                        or (delta < 0).any() or (delta > max(3, 3 * delta.median())).any()
                        or ("jobno" in run and run["jobno"].nunique() > 1)):
                    issues.append(f"{label} · {run['time'].iloc[0]} · 불연속 또는 불완전 Run 제외")
                    continue
                _measure_run(run, label, recipe, counts[label, recipe], tolerance, histories)
    for label, frame in pending.items():
        issues.append(f"{label} · {frame['time'].iloc[0]} · 종료 기록 대기 중")
    return dict(histories), issues
