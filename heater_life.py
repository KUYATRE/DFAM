"""Compare heating performance across individual RecipeProcLog run files."""

from collections import Counter, defaultdict
from contextlib import contextmanager, nullcontext
from dataclasses import astuple, dataclass, replace
import json
from math import ceil
from pathlib import Path
import re
import sqlite3

import numpy as np
import pandas as pd

from latest_tube_logs import parse_log_filename, recipe_log_directories
from gas_usage_cache import source_stamp


CHANNEL = re.compile(r"([^()]+)\((sp|spike|profile)\)")
METADATA = {"time", "recipename", "stepno", "stepname"}
END_STEPS = {"process end", "end recipe", "boat out", "ready"}
WINDOW = 8


@dataclass(frozen=True, order=True)
class Channel:
    tube: str
    recipe: str
    step: str
    occurrence: int
    program: str
    zone: str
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
    source: Path | None = None


@dataclass(frozen=True)
class Forecast:
    status: str
    count: int
    slope: float | None = None
    remaining: int | None = None

    @property
    def suspect(self):
        return self.status in {"승온 속도 저하", "반복 미도달 · 수명 종료 의심"}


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


def _sustained_rise(times, tc):
    """Check progress across elapsed time, independent of an absolute °C/min cutoff."""
    if len(tc) < 4:
        return False
    edges = np.searchsorted(times, np.linspace(times[0], times[-1], 5)[1:-1])
    if np.any(np.diff(np.r_[0, edges, len(tc)]) == 0):
        return False
    levels = np.array([np.median(part) for part in np.split(tc, edges)])
    changes = np.diff(levels)
    gain = levels[-1] - levels[0]
    diffs = np.diff(tc)
    noise = np.median(np.abs(diffs - np.median(diffs)))
    smooth = np.median(np.lib.stride_tricks.sliding_window_view(tc, 3), axis=1)
    return (gain > 2 * noise and np.count_nonzero(changes > 0) >= 2
            and changes.min() >= -noise and np.diff(smooth).max() < gain)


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
    stop = hit[0] + 3 if len(hit) else len(tc)
    if not _sustained_rise(times[:stop], tc[:stop]):
        return None
    reached = float(elapsed[hit[0]]) if len(hit) else None
    if reached == 0:
        return None
    required = (threshold - tc[0]) / elapsed[-1]
    peak = float(sustained.max())
    rate = ((threshold - tc[0]) / reached if reached is not None
            else max(0.0, peak - tc[0]) / elapsed[-1])
    return Reading(run, start, float(tc[0]), float(target), peak, float(elapsed[-1]), reached,
                   float(rate), float(required), float(elapsed[np.argmax(sp)]), float(target - sp[0]))


def _measure_run(frame, tube, recipe, tolerance):
    names = frame["stepname"]
    steps = frame["stepno"].astype("string").fillna("").str.strip().str.replace(r"^(\d+)\.0+$", r"\1", regex=True)
    step_change = (names.ne(names.shift()) | steps.ne(steps.shift())).to_numpy(dtype=bool, na_value=True)[1:]
    times = (frame["time"] - frame["time"].iloc[0]).dt.total_seconds().to_numpy()
    start = frame["time"].iloc[0]
    for col in frame:
        channel = CHANNEL.fullmatch(col)
        if not channel or channel[2] != "sp":
            continue
        zone = channel[1]
        sensors = {tc: f"{zone}({tc.lower()})" for tc in ("Spike", "Profile")
                   if f"{zone}({tc.lower()})" in frame}
        if not sensors:
            continue
        sp = frame[col].to_numpy(dtype=float)
        # A lower setpoint ends the previous heating program. A rise, including a
        # staircase ramp followed by a hold, belongs to the same target window.
        splits = np.flatnonzero((np.diff(sp) < 0) | step_change) + 1
        occurrences = Counter()
        for a, b in zip([0, *splits], [*splits, len(frame)]):
            step = steps.iloc[a] + " " + names.iloc[a]
            occurrences[step] += 1
            if (not steps.iloc[a] or names.iloc[a] in {"ready", "process start", "process end", "end recipe"}
                    or b - a < 4 or not np.isfinite(sp[a:b]).all()):
                continue
            program = "상승" if sp[b - 1] > sp[a] else "고정"
            for tc, sensor in sensors.items():
                value = _reading(times[a:b], sp[a:b], frame[sensor].to_numpy(dtype=float)[a:b],
                                 tolerance, 0, start)
                if value:
                    yield Channel(tube, recipe, step, occurrences[step], program, zone.upper(), tc), value


def _column(name):
    name = re.sub(r"[\s_\ufeff]+", "", name).casefold()
    # Some RecipeProcLog controllers use register names for the same signals.
    register = re.fullmatch(r"rti\d+(setpointz|stc|ptc)(\d+)", name)
    if register:
        sensor = {"setpointz": "sp", "stc": "spike", "ptc": "profile"}[register[1]]
        return f"zone{register[2]}({sensor})"
    if re.fullmatch(r"rti\d+recipestepnumber", name):
        return "stepno"
    if re.fullmatch(r"rtw\d+recipename", name):
        return "recipename"
    return name


def _read_run(path):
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
    if not {"time", "stepname", "stepno"}.issubset(frame):
        raise ValueError("Time, Step Name 또는 Step No 열 누락")
    if not any(CHANNEL.fullmatch(c) and not c.endswith("(sp)") and
               c.split("(")[0] + "(sp)" in frame for c in frame):
        raise ValueError("같은 Zone의 SP와 Spike 또는 Profile 열이 필요합니다.")
    frame["time"] = pd.to_datetime(frame["time"].astype("string"), errors="coerce", format="mixed")
    frame["stepname"] = frame["stepname"].fillna("").astype(str).str.strip().str.casefold()
    if frame.empty or frame["time"].isna().any() or frame["stepname"].eq("").any():
        raise ValueError("시간 또는 Step 기록이 불완전한 Run")
    delta = frame["time"].diff().dt.total_seconds().iloc[1:]
    if (delta < 0).any() or (delta > max(3, 3 * delta.median())).any():
        raise ValueError("시간 기록이 불연속인 Run")
    if "recipename" in frame and frame["recipename"].dropna().nunique() > 1:
        raise ValueError("여러 레시피가 섞인 Run")
    for col in frame:
        if CHANNEL.fullmatch(col):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame


@dataclass
class RunFile:
    path: Path
    start: pd.Timestamp
    first_step: str
    last_step: str
    readings: list


class HeaterCache:
    """One completed snapshot in memory and versioned, file-level summaries on disk."""

    def __init__(self, path):
        self.path = Path(path)
        self.snapshot = None

    @contextmanager
    def connection(self):
        db = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=1, isolation_level=None)
            db.execute("""CREATE TABLE IF NOT EXISTS step_runs_v1 (
                root TEXT, tolerance REAL, path TEXT, stamp TEXT, payload TEXT,
                PRIMARY KEY(root, tolerance, path))""")
        except (OSError, sqlite3.Error):
            if db is not None:
                db.close()
            db = None
        try:
            yield db
        finally:
            if db is not None:
                db.close()


def _cached_run(db, key, stamp, path):
    if db is None or stamp is None:
        return None
    try:
        row = db.execute("SELECT payload FROM step_runs_v1 WHERE root=? AND tolerance=? AND path=? AND stamp=?",
                         (*key, json.dumps(stamp))).fetchone()
        if row:
            start, first, last, rows, error = json.loads(row[0])
            start = pd.Timestamp(start)
            readings = [(Channel(*c), Reading(0, start, *values)) for c, values in rows]
            return RunFile(path, start, first, last, readings), error
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return None


def _save_run(db, key, stamp, run, error):
    if db is None or stamp is None:
        return
    # Run number and source are reassigned after sorting the current manifest.
    values = [(astuple(c), (r.initial, r.target, r.peak, r.minutes, r.reach_minutes,
                            r.rate, r.required, r.ramp_minutes, r.set_change)) for c, r in run.readings]
    payload = json.dumps([run.start.isoformat(), run.first_step, run.last_step, values, error], ensure_ascii=False)
    try:
        db.execute("INSERT OR REPLACE INTO step_runs_v1 VALUES(?,?,?,?,?)", (*key, json.dumps(stamp), payload))
    except sqlite3.Error:
        pass


def analyze_folder(root, tolerance=2.0, cancelled=lambda: False, progress=lambda message: None, *, cache=None):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"RecipeProcLog 폴더를 찾을 수 없습니다. {root}")
    files = []
    issues = []
    for folder, tube_folder, names in recipe_log_directories(root, cancelled):
        for name in names:
            if cancelled():
                return {}, []
            meta = parse_log_filename(folder / name)
            if meta is None or not meta.tube or not meta.recipe:
                continue
            if meta.dt is None:
                issues.append(f"{meta.path.relative_to(root)} · 파일명 날짜 또는 시각 오류")
                continue
            tube = str(tube_folder or folder.relative_to(root) / meta.tube)
            files.append((tube, meta, source_stamp(meta.path) if cache else None))
    if not files and not cancelled() and not issues:
        raise ValueError("RecipeProcLog의 Tube_레시피_Job_YYYYMMDD_HHMM[SS].csv 파일이 없습니다.")

    files.sort(key=lambda item: item[1].path)
    signature = (root, tolerance, tuple(stamp for _, _, stamp in files), tuple(issues))
    cacheable = cache is not None and all(stamp is not None for _, _, stamp in files)
    snapshot = cache.snapshot if cacheable else None
    if snapshot and snapshot[0] == signature and not cancelled():
        return snapshot[1]
    with cache.connection() if cache else nullcontext() as db:
        groups, stable = _load_files(files, root, tolerance, issues, db, cancelled, progress)
    histories = _histories(groups, issues, cancelled)
    result = dict(histories), issues
    if cacheable and stable and not cancelled():
        cache.snapshot = signature, result
    return result if not cancelled() else ({}, [])


def _load_files(files, root, tolerance, issues, db, cancelled, progress):
    groups = defaultdict(dict)
    stable = True
    for i, (tube, meta, stamp) in enumerate(files, 1):
        if cancelled():
            break
        path = meta.path.relative_to(root)
        runs = groups[tube, meta.recipe]
        identity = (meta.tube, meta.job_id, meta.dt)
        if identity in runs and runs[identity].first_step:
            issues.append(f"{path} · 중복 Run 파일 제외")
            continue
        key = str(root), tolerance, str(path)
        cached = _cached_run(db, key, stamp, path)
        if cached is not None:
            run, error = cached
        else:
            progress(f"Run 분석 {i}/{len(files)} · {meta.path.name}")
            error = ""
            reusable = True
            try:
                frame = _read_run(meta.path)
                names = frame["stepname"]
                readings = list(_measure_run(frame, tube, meta.recipe, tolerance))
                run = RunFile(path, frame["time"].iloc[0], names.iloc[0], names.iloc[-1], readings)
            except (OSError, ValueError) as exc:
                error = str(exc)
                reusable = not isinstance(exc, OSError)
                run = RunFile(path, pd.Timestamp(meta.dt), "", "", [])
            if stamp is not None and source_stamp(meta.path) != stamp:
                reusable = False
                error = "분석 중 변경된 파일 · 다음 갱신 때 재확인"
                run = RunFile(path, pd.Timestamp(meta.dt), "", "", [])
            if reusable:
                _save_run(db, key, stamp, run, error)
            else:
                stable = False
        runs[identity] = run
        if error:
            issues.append(f"{path} · {error}")
    return groups, stable


def _histories(groups, issues, cancelled):
    histories = defaultdict(list)
    for runs in groups.values():
        # Some recipes end with Boat Out, others have no named boundary steps.
        # Use observed endings for this tube/recipe to catch cut-off files.
        starts_with_known_ending = {r.first_step for r in runs.values() if r.last_step in END_STEPS}
        ordered = sorted(runs.values(), key=lambda r: (r.start, r.path))
        for number, run in enumerate(ordered, 1):
            if cancelled():
                return {}
            if run.first_step in starts_with_known_ending and run.last_step not in END_STEPS:
                issues.append(f"{run.path} · 같은 레시피의 종료 단계 이전에 끝난 Run 제외")
                continue
            for channel, reading in run.readings:
                histories[channel].append(replace(reading, run=number, source=run.path))
    return histories
