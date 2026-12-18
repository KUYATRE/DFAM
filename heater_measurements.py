"""Whole-recipe measurements shared by reference construction and performance evaluation."""

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from heater_trace import boat_steps, first_value
from heater_spike import digest, evaluate_window

MODEL = "tube1-v1"
MIN_RATE = 1e-6


@dataclass(frozen=True)
class Policy:
    low: float = 400
    high: float = 900
    active_mv: float = 1
    fit_min: float = 0.8
    eol: float = 70
    alpha: float = 0.2
    min_runs: int = 10
    min_hours: float = 100
    normal: float = 80
    attention: float = 60
    warning: float = 30
    late_days: int = 30
    drop: float = 10
    mad_factor: float = 3
    coverage: float = 80
    extrapolation: float = 3
    min_match: float = 50

    def __post_init__(self):
        if not 0 <= self.eol < 100 or not 0 < self.alpha <= 1:
            raise ValueError("0 ≤ EOL < 100, 0 < α ≤ 1")
        if not 0 < self.warning < self.attention < self.normal <= 100:
            raise ValueError("0 < Warning < Attention < Normal ≤ 100")
        if self.high <= self.low or not 0 < self.active_mv <= 100 or not 0 <= self.fit_min <= 1:
            raise ValueError("평가 온도, 가동 MV 및 회귀 적합도를 확인하세요.")
        if self.min_runs < 3 or self.min_hours < 0 or not 0 < self.coverage <= 100:
            raise ValueError("회귀 최소 3 Run, 관측 시간 ≥ 0, 0 < 커버리지 ≤ 100")

    def bands(self, width: float) -> list[float]:
        # Include only initial temperatures inside the configured evaluation range.
        return [round(i * width, 9) for i in range(math.floor(self.low / width), math.ceil(self.high / width))]


@dataclass
class Run:
    path: str
    stamp: str
    equipment: str
    tube: int
    location: str
    recipe: str
    recipe_id: str
    revision: str
    start: str
    end: str
    boat: str
    issue: str
    zones: dict
    condition: str = ""

    @property
    def identity(self):
        name = re.sub(r"\.(?:rcp|recipe|csv)$", "", self.recipe.strip(), flags=re.I)
        return [s.strip().casefold() for s in (name, self.recipe_id, self.revision, self.condition)]

    @property
    def uid(self):
        return digest([self.equipment, self.tube, self.start])

    def source(self):
        return {
            **{k: v for k, v in vars(self).items() if k != "zones"},
            "uid": self.uid,
            "identity": self.identity,
        }


def position(location: str, meta, equipment: str, tube_id: str) -> tuple[str, int]:
    """Prefer explicit machine identifiers and structured Tube labels over packed controller IDs."""
    folder = Path(location)
    for label in (getattr(meta, "tube", ""), folder.name, tube_id):
        match = re.fullmatch(r"(?:(.+?)[_-])?(?:tube|t)?0*(\d+)", label.strip(), re.I)
        if match:
            machine = equipment or match[1] or str(folder.parent)
            return machine.strip().upper() if machine != "." else "(ROOT)", int(match[2])
    return equipment.upper(), 0


def completion(frame, fields, aborted, bad_time, rel):
    if aborted:
        return "Abort"
    if bad_time:
        return "중복·역순·누락 시각"
    if len(frame) < 2:
        return "손상 · 샘플 부족"
    complete = Path(rel).stem.upper().endswith("_END")
    for k in ("status", "stepname", "steptype"):
        if k not in fields:
            continue
        values = frame[fields[k]].dropna()
        if values.empty:
            continue
        end = re.sub(r"[\s_-]", "", str(values.iloc[-1])).casefold()
        if end in {"incomplete", "stopped", "interrupted", "failed", "error", "중단", "비정상"}:
            return "미완료"
        complete |= end in {
            "end",
            "endrecipe",
            "recipeend",
            "complete",
            "completed",
            "finished",
            "success",
            "normalend",
            "정상완료",
            "정상종료",
            "완료",
        }
    return "" if complete else "정상 종료 미확인"


def spans(mask):
    return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)


def intervals(sec, valid):
    return [[float(sec[a]), float(sec[b])] for a, b in spans(valid)]


def extract_windows(cfg, policy, sec, tc, mv, valid, cutoff, steps):
    """Non-overlapping OLS windows. A broken time interval requires fresh stabilization."""
    windows, excluded = [], Counter()
    for level in cfg.levels:
        ok = (mv > 0) & (mv <= 100) & (np.abs(mv - level) <= cfg.tolerance)
        # Each true interval requires valid samples on both ends.
        for a, stop in spans(ok[:-1] & ok[1:] & valid):
            begin = float(sec[a] + cfg.delay)
            if begin + cfg.window > sec[stop]:
                excluded["MV 유지시간 부족"] += 1
            while begin + cfg.window <= sec[stop]:
                left = int(sec.searchsorted(begin, "right")) - 1
                w, error = evaluate_window(sec, tc, mv, None, (), left, stop + 1, cfg, (), cutoff, begin=begin)
                if error:
                    excluded[error] += 1
                else:
                    i, j = int(sec.searchsorted(begin)), int(sec.searchsorted(w["end"], "right"))
                    x, y = sec[i:j], tc[i:j]
                    variance = float(np.var(y))
                    fit = min(1.0, float((w["rate"] / 60) ** 2 * np.var(x) / variance)) if variance else 0.0
                    actual = float(np.diff(np.r_[begin, sec[left + 1 : j], w["end"]]) @ mv[left:j] / cfg.window)
                    step = " → ".join(dict.fromkeys(steps[i:j]))
                    w.update(level=level, mv=actual, fit=fit, step=step, k=w["rate"] / actual)
                    if w["rate"] <= MIN_RATE or fit >= policy.fit_min:
                        windows.append(w)
                    else:
                        excluded["회귀 적합도 부족"] += 1
                begin += cfg.window
    return dict(windows=windows, excluded=dict(excluded))


def measure(
    cfg,
    policy,
    rel,
    location,
    meta,
    stamp,
    recipe,
    frame,
    fields,
    zones,
    times,
    sec,
    outputs,
    bad_time,
    aborted,
    cutoff,
    entry,
    temperatures,
) -> Run:
    def value(key):
        return first_value(frame, fields, key)

    equipment, tube = position(location, meta, value("eqpid"), value("tubeid"))
    if entry is None and "steptype" in fields:
        entry = boat_steps(frame, dict(fields, stepname=fields["steptype"])).entry
    steps = pd.Series("", index=frame.index, dtype="string")
    for key in ("stepno", "stepname", "steptype"):
        if key in fields:
            steps = steps + " " + frame[fields[key]].astype("string").fillna("")
    steps = steps.str.strip().tolist()
    boat = f"{times.iloc[entry]} {steps[entry]}" if entry is not None else ""
    issues = completion(frame, fields, aborted, bad_time, rel)
    valid = np.diff(sec) <= cfg.max_gap
    for lo, hi in bad_time:
        valid[max(0, sec.searchsorted(lo) - 1) : sec.searchsorted(hi, "right")] = False
    summaries = {}
    for zone, spec in zones.items():
        mv = outputs[zone]
        sane = (mv >= 0) & (mv <= 100)
        observed = valid & sane[:-1] & sane[1:]
        tc = temperatures[zone]
        summary = extract_windows(cfg, policy, sec, tc, mv, observed, cutoff, steps)
        if not np.all(valid):
            summary["excluded"]["시간 공백·오류"] = int((~valid).sum())
        if not sane.all():
            summary["excluded"]["MV 결측·범위"] = int((~sane).sum())
        summary.update(
            active=intervals(sec, observed & (mv[:-1] >= policy.active_mv)),
            coverage=intervals(sec, observed),
            spike_tag=spec.get("spike"),
            mv_tag=spec.get("mv"),
        )
        summaries[zone] = summary
    return Run(
        str(rel),
        stamp,
        equipment,
        tube,
        location,
        recipe,
        value("recipeid"),
        value("revision"),
        str(times.iloc[0]),
        str(times.iloc[-1]),
        boat,
        issues,
        summaries,
        value("heatingcondition"),
    )


class Measurements:
    """Attach to the legacy file scan to consume its parsed columns on cache misses."""

    def __init__(self, db, root, cfg, previous=None):
        self.db, self.root, self.cfg = db, str(root), cfg
        self.policy = Policy(**cfg.performance)
        self.protocol = digest(
            [
                MODEL,
                cfg.protocol()[1:11],
                cfg.log_columns,
                {k: {z: [s.get("mv"), s.get("spike")] for z, s in m.items()} for k, m in cfg.mappings.items()},
                self.policy.active_mv,
                self.policy.fit_min,
            ]
        )
        self.scope = digest([self.protocol, self.policy.low, self.policy.high])
        self.previous = (
            {r.path: r for r in previous.runs.values()} if previous and previous.scope == self.scope else {}
        )
        self.runs = []
        self.paths = set()
        db.execute("""CREATE TABLE IF NOT EXISTS hpi_runs(
            root TEXT, path TEXT, protocol TEXT, stamp TEXT, data TEXT, PRIMARY KEY(root,path,protocol))""")

    def request(self, path: str, stamp: str):
        self.paths.add(path)
        self.pending = None
        self.cache_key = (self.root, path, digest([self.protocol, self.cfg.conditions.get(path)]), stamp)
        prior = self.previous.get(path)
        if prior and prior.stamp == stamp:
            self.runs.append(prior)
            return None
        row = self.db.execute(
            "SELECT data FROM hpi_runs WHERE root=? AND path=? AND protocol=? AND stamp=?", self.cache_key
        ).fetchone()
        if row:
            if row[0]:
                self.runs.append(Run(**json.loads(row[0])))
            return None
        return self.capture

    def capture(self, *args):
        self.pending = measure(self.cfg, self.policy, *args)

    def save(self, path, stamp):
        payload = None
        if self.pending:
            self.runs.append(self.pending)
            payload = json.dumps(vars(self.pending), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        self.db.execute("INSERT OR REPLACE INTO hpi_runs VALUES(?,?,?,?,?)", (*self.cache_key, payload))

    def prune(self):
        known = self.db.execute("SELECT DISTINCT path FROM hpi_runs WHERE root=?", (self.root,))
        gone = [(self.root, r[0]) for r in known if r[0] not in self.paths]
        self.db.executemany("DELETE FROM hpi_runs WHERE root=? AND path=?", gone)
