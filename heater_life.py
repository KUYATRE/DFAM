"""Read RecipeProcLog and measure one fixed Profile-PV band within each heating step."""

import hashlib
import itertools
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from gas_usage_cache import source_stamp
from latest_tube_logs import parse_log_filename, recipe_log_directories


@dataclass
class Settings:
    low: float = 700
    high: float = 730
    max_gap: float = 5
    near_cap_pct: float = 95
    min_samples: int = 5
    alpha: float = 0.3
    consecutive: int = 3
    sigma: float = 3
    mv_delta: float = 5
    duration_pct: float = 10
    saturation_delta: float = 10
    lag_delta: float = 5
    cold_idle_hours: float = 0
    log_columns: dict = field(default_factory=dict)
    mappings: dict = field(default_factory=dict)
    conditions: dict = field(default_factory=dict)

    def extraction(self, tube, path):
        return digest(
            [
                5,
                self.low,
                self.high,
                self.max_gap,
                self.near_cap_pct,
                self.log_columns,
                self.mappings.get(tube, {}) if tube else self.mappings,
                self.conditions.get(str(path), ""),
            ]
        )

    def rules(self):
        return {
            k: getattr(self, k)
            for k in (
                "alpha",
                "consecutive",
                "sigma",
                "min_samples",
                "mv_delta",
                "duration_pct",
                "saturation_delta",
                "lag_delta",
            )
        }


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@dataclass
class Ramp:
    path: str
    tube: str
    zone: str
    recipe: str
    step: str
    start: str
    end: str
    low: float
    high: float
    tag_signature: str
    stamp: str
    mode: str = "미확인"
    idle_hours: float | None = None
    begin_s: float | None = None
    end_s: float | None = None
    reached: bool = False
    duration: float | None = None
    rate: float | None = None
    mv: float | None = None
    cap: float | None = None
    cap_source: str = ""
    cap_seconds: float | None = None
    saturation: float | None = None
    lag: float | None = None
    power: float | None = None
    energy: float | None = None
    start_pv: float | None = None
    sv_rate: float | None = None
    quality: str = ""

    def group(self):
        return digest(
            [
                self.tube,
                self.zone,
                self.recipe,
                self.step,
                self.mode,
                self.low,
                self.high,
                self.tag_signature,
                self.cap,
            ]
        )

    def eligible(self):
        return (
            not self.quality
            and self.reached
            and bool(self.recipe)
            and self.cap is not None
            and all(getattr(self, k) is not None for k in ("duration", "mv", "saturation", "lag"))
        )


def normalized(name):
    return re.sub(r"[\s_\ufeff]+", "", str(name)).casefold()


def canonical(name):
    name = normalized(name)
    match = re.fullmatch(r"rti\d+(setpointz|stc|ptc)(\d+)", name)
    if match:
        field = {"setpointz": "sp", "stc": "spike", "ptc": "profile"}[match[1]]
        return f"zone{match[2]}({field})"
    match = re.fullmatch(r"rti\d+zone(\d+)의제어출력값\(mv%\)", name)
    if match:
        return f"zone{match[1]}(mv)"
    for exp, key in [
        (r"rti\d+recipestepnumber", "stepno"),
        (r"rtw\d+recipename", "recipename"),
        (r"tb\d+rbdtubeid", "tubeid"),
    ]:
        if re.fullmatch(exp, name):
            return key
    return {"timestamp": "time", "datetime": "time"}.get(name, name)


def mapped_fields(columns, log_columns):
    fields = {canonical(c): c for c in columns}
    fields.update({role: col for role, col in log_columns.items() if col in columns})
    return fields


def tags_for(columns, overrides, log_columns=None):
    fields = mapped_fields(columns, log_columns or {})
    roles = {
        "profile": "pv",
        "sp": "sv",
        "sv": "sv",
        "mv": "mv",
        "spike": "spike",
        "mvlimit": "cap_tag",
        "mvmax": "cap_tag",
        "powerkw": "power",
        "powerw": "power",
    }
    zones = defaultdict(dict)
    for key, col in fields.items():
        match = re.fullmatch(r"([^()]+)\(([^()]+)\)", key)
        if match and match[2] in roles:
            z = zones[match[1].upper()]
            z[roles[match[2]]] = col
            if roles[match[2]] == "power":
                z["unit"] = "W" if match[2] == "powerw" else "kW"
    zones = {
        z: spec
        for z, spec in zones.items()
        if "pv" in spec or "spike" in spec or (re.fullmatch(r"ZONE\d+", z) and ("mv" in spec or "sv" in spec))
    }
    for z, spec in overrides.items():
        zones.setdefault(z, {}).update({k: v for k, v in spec.items() if v not in ("", None)})
    return fields, zones


def read_csv(path, **kwargs):
    for enc in ("utf-8-sig", "cp949"):
        try:
            return pd.read_csv(path, encoding=enc, low_memory=False, **kwargs)
        except UnicodeDecodeError:
            if enc == "cp949":
                raise


def load_trace(path, overrides, log_columns=None):
    columns = read_csv(path, nrows=0).columns
    fields, zones = tags_for(columns, overrides, log_columns)
    wanted = {
        fields[k]
        for k in ("time", "recipename", "stepno", "stepname", "tubeid", "eqpid", "abort", "status", "startmode")
        if k in fields
    }
    for spec in zones.values():
        wanted.update(spec[k] for k in ("pv", "sv", "mv", "cap_tag", "power") if k in spec)
    if "time" not in fields or not zones:
        raise ValueError("Time 또는 Zone 온도/출력 태그 없음")
    frame = read_csv(path, usecols=lambda c: c in wanted)
    raw_time = frame[fields["time"]].astype("string").str.strip()
    time_only = raw_time.str.fullmatch(r"\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?", na=False)
    ticks = pd.to_datetime(raw_time.mask(time_only), format="mixed", errors="coerce")
    bad_time = bool(ticks.isna().any())
    valid = ticks.notna() & ~ticks.duplicated(keep="last")
    frame = frame.loc[valid].reset_index(drop=True)
    ticks = ticks.loc[valid].reset_index(drop=True)
    if len(ticks) < 2 or not ticks.is_monotonic_increasing:
        raise ValueError("시간 데이터 부족 또는 역순")
    return frame, fields, zones, ticks, bad_time


def vector(frame, spec, role):
    col = spec.get(role)
    if col not in frame:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[col], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def first_value(frame, fields, key):
    if key not in fields:
        return ""
    vals = frame[fields[key]].dropna().astype(str).str.strip()
    return next((s for s in vals if s), "")


def step_spans(frame, fields, sv):
    labels = []
    for key in ("stepno", "stepname"):
        if key in fields and frame[fields[key]].notna().any():
            labels.append(frame[fields[key]].fillna("").astype(str).str.strip())
    if labels:
        names = labels[0] if len(labels) == 1 else labels[0] + " " + labels[1]
        names = names.str.strip().to_numpy()
        edges = np.r_[0, np.flatnonzero(names[:-1] != names[1:]) + 1, len(frame)]
        counts = Counter()
        for a, b in itertools.pairwise(edges):
            counts[names[a]] += 1
            if names[a]:
                yield int(a), int(b), f"{names[a]} [{counts[names[a]]}]"
        return
    # One rising SV command and its following hold. A decrease ends the program.
    edges = np.r_[0, np.flatnonzero(np.diff(sv) < 0) + 1, len(sv)]
    for index, (a, b) in enumerate(itertools.pairwise(edges), 1):
        up = np.flatnonzero(np.diff(sv[a:b]) > 0)
        if len(up):
            yield int(a + up[0]), int(b), f"SV Ramp [{index}]"


def crossing(pv, seconds, level, first=0):
    """First upward threshold crossing; never invent a crossing before log start."""
    left, right = pv[first:-1], pv[first + 1 :]
    hits = np.flatnonzero(
        (left <= level) & (right >= level) & (right > left) & np.isfinite(left) & np.isfinite(right)
    )
    if not len(hits):
        return None
    i = first + int(hits[0])
    fraction = (level - pv[i]) / (pv[i + 1] - pv[i])
    return i, float(seconds[i] + fraction * (seconds[i + 1] - seconds[i]))


def measure(row, sec, pv, sv, mv, caps, power, cfg, registered_cap=None):
    entry = crossing(pv, sec, row.low)
    if entry is None:
        return False
    hi = crossing(pv, sec, row.high, entry[0])
    row.begin_s = entry[1]
    row.end_s = hi[1] if hi else float(sec[-1])
    row.reached = hi is not None
    if row.end_s <= row.begin_s:
        return False
    left = np.maximum(sec[:-1], row.begin_s)
    right = np.minimum(sec[1:], row.end_s)
    used = right > left
    dt = (right - left)[used]
    span = row.end_s - row.begin_s
    problems = []
    if not hi:
        problems.append("목표 PV 미도달")
    if (np.diff(sec)[used] > cfg.max_gap).any():
        problems.append("승온 구간 시간 결측")
    if not (np.isfinite(pv[:-1][used]).all() and np.isfinite(pv[1:][used]).all()):
        problems.append("승온 구간 PV 결측")
    row.start_pv = float(pv[0]) if np.isfinite(pv[0]) else None
    row.quality = " · ".join(filter(None, [row.quality, *problems]))
    if any("결측" in p for p in problems):
        return True
    # Inspect progress across the interval, not just one upward threshold crossing.
    knots = np.linspace(row.begin_s, row.end_s, 5)
    sustained = np.all(np.diff(np.interp(knots, sec, pv)) > 0)
    if not sustained:
        commanded = re.search(r"heat\s*up|ramp|승온", row.step, re.IGNORECASE) or np.any(np.diff(sv) > 0)
        if not hi and not commanded:
            return False
        row.quality = " · ".join(filter(None, [row.quality, "PV 지속 상승 불충분"]))
        return True
    if hi:
        row.duration = span
        row.rate = 60 * (row.high - row.low) / span

    # SV and MV are held commands. Measured PV and power are interpolated in time.
    def endpoints(series):
        i = np.flatnonzero(used)
        slope = (series[i + 1] - series[i]) / (sec[i + 1] - sec[i])
        return series[i] + slope * (left[i] - sec[i]), series[i] + slope * (right[i] - sec[i])

    commands = mv[:-1][used]
    if np.isfinite(commands).all() and ((0 <= commands) & (commands <= 100)).all():
        row.mv = float(dt @ commands / span)
    else:
        problems.append("MV 누락 또는 % 범위 오류")
    limits = caps[:-1][used]
    if np.isnan(limits).all() and registered_cap is not None:
        limits = np.full_like(limits, registered_cap)
        row.cap_source = "사용자 등록"
    if np.isfinite(limits).all() and ((0 < limits) & (limits <= 100)).all() and np.ptp(limits) < 1e-8:
        row.cap = float(limits[0])
        if row.mv is not None:
            if (commands > limits + 0.01).any():
                problems.append("MV가 등록 상한 초과")
            else:
                row.cap_seconds = float(dt[commands >= limits * cfg.near_cap_pct / 100].sum())
                row.saturation = 100 * row.cap_seconds / span
    else:
        problems.append("출력 상한 미등록·결측 또는 구간 중 변경")
    targets = sv[:-1][used]
    if np.isfinite(targets).all():
        p0, p1 = endpoints(pv)
        row.lag = float(dt @ (targets - (p0 + p1) / 2) / span)
        row.sv_rate = float((targets[-1] - targets[0]) * 60 / span)
    else:
        problems.append("SV 결측")
    a, b = endpoints(power)
    if np.isfinite(a).all() and np.isfinite(b).all():
        row.power = float(dt @ ((a + b) / 2) / span)
        row.energy = row.power * span / 3600
    row.quality = " · ".join(dict.fromkeys(filter(None, row.quality.split(" · ") + problems)))
    return True


def extract_file(path, rel, tube, meta, cfg, stamp, aborted=False):
    if not tube:
        header = read_csv(path, nrows=0).columns
        tube_col = mapped_fields(header, cfg.log_columns).get("tubeid")
        if tube_col:
            tube = first_value(read_csv(path, usecols=[tube_col]), {"tubeid": tube_col}, "tubeid")
    overrides = cfg.mappings.get(tube, {})
    frame, fields, zones, times, bad_time = load_trace(path, overrides, cfg.log_columns)
    sec = (times - times.iloc[0]).dt.total_seconds().to_numpy()
    recipe = (
        first_value(frame, fields, "recipename")
        or (meta.recipe if meta else "")
        or cfg.conditions.get(str(rel), "")
    )
    mode = first_value(frame, fields, "startmode") or "미확인"
    notes = []
    if not recipe:
        notes.append("레시피 미확인 · 동일 조건 지정 필요")
    if not tube:
        tube = first_value(frame, fields, "tubeid")
    if not tube:
        notes.append("Tube ID 미확인")
    if bad_time:
        notes.append("시간 태그 결측")
    if "abort" in fields:
        vals = frame[fields["abort"]].dropna().astype(str).str.strip().str.lower()
        aborted |= (~vals.isin(["", "0", "0.0", "false", "normal", "none", "no"])).any()
    for key in ("status", "stepname"):
        if key in fields:
            aborted |= frame[fields[key]].astype(str).str.contains(r"\babort(?:ed)?\b", case=False).any()
    if aborted or "abort" in recipe.casefold() or path.stem.casefold().endswith("_ab"):
        notes.append("Abort 기록")
    out = []
    for zone, spec in zones.items():
        pv, sv, mv, power = (vector(frame, spec, k) for k in ("pv", "sv", "mv", "power"))
        if spec.get("unit") == "W":
            power = power / 1000
        caps = vector(frame, spec, "cap_tag")
        base = {
            "path": str(rel),
            "tube": tube,
            "zone": zone,
            "recipe": recipe,
            "start": str(times.iloc[0]),
            "end": str(times.iloc[-1]),
            "low": cfg.low,
            "high": cfg.high,
            "mode": mode,
            "stamp": stamp,
            "tag_signature": digest([spec, cfg.log_columns, cfg.near_cap_pct, cfg.max_gap]),
            "cap_source": spec.get("cap_tag", ""),
            "quality": " · ".join(notes),
        }
        count = len(out)
        for a, b, step in step_spans(frame, fields, sv):
            if b - a < 2:
                continue
            row = Ramp(step=step, **base)
            if measure(row, sec[a:b], pv[a:b], sv[a:b], mv[a:b], caps[a:b], power[a:b], cfg, spec.get("cap")):
                out.append(row)
        if count == len(out):
            row = Ramp(step="—", **base)
            reason = "Profile PV 누락" if not np.isfinite(pv).any() else "고정 PV 승온 구간 식별 실패"
            row.quality = " · ".join(filter(None, [row.quality, reason]))
            out.append(row)
    return out


def abort_lookup(history_dir):
    """RecipeHistoryLog records explicit aborts in the _AB suffix."""
    if history_dir is None or not Path(history_dir).is_dir():
        return set()
    result = set()
    for p in Path(history_dir).rglob("*_AB.csv"):
        fields = p.stem[:-3].rsplit("_", 2)
        if len(fields) == 3:
            result.add((p.parent.name.casefold(), fields[0].casefold(), fields[1], fields[2]))
    return result


def shift_or_companion(path):
    return bool(
        re.fullmatch(r"tube\d+_\d{6}_\d{1,2}", path.stem, re.IGNORECASE)
        or path.stem.upper().endswith(("_AB", "_END"))
        or any(
            p.casefold() in {"proclog", "recipehistorylog", "recipedailyhistorylog", "alarmhistorylog"}
            for p in path.parts
        )
    )


def scan(root, cfg, db, cancelled=lambda: False, progress=lambda s: None, history_dir=None, extra=None):
    root = Path(root).resolve()
    aborts = abort_lookup(history_dir)
    files = []
    for folder, tube_folder, names in recipe_log_directories(root, cancelled):
        for name in sorted(names):
            if name.lower().endswith(".csv"):
                path = folder / name
                # Shift-level ProcLog and companion recipe-history exports are not individual runs.
                if shift_or_companion(path):
                    continue
                meta = parse_log_filename(path)
                tube = str(
                    tube_folder or (folder.relative_to(root) / meta.tube if meta else folder.relative_to(root))
                )
                files.append((path, meta, tube if tube != "." else ""))
    issues = []
    if extra and shift_or_companion(Path(extra)):
        issues.append(f"{Path(extra).name} · Run별 RecipeProcLog가 아닌 파일")
    elif extra and Path(extra).is_file() and not any(p == Path(extra) for p, _, _ in files):
        path = Path(extra).resolve()
        meta = parse_log_filename(path)
        files.append((path, meta, meta.tube if meta else path.parent.name))
    rows = []
    if db is not None:
        db.execute(
            "CREATE TABLE IF NOT EXISTS ramp_cache_v1 (path TEXT, config TEXT, stamp TEXT, payload TEXT, PRIMARY KEY(path,config))"
        )
    for i, (path, meta, tube) in enumerate(files, 1):
        if cancelled():
            return [], []
        rel = path.relative_to(root) if path.is_relative_to(root) else path
        aborted = bool(
            meta
            and any(
                (t.casefold(), meta.recipe.casefold(), meta.date_str, meta.time_str) in aborts
                for t in (meta.tube, path.parent.name)
            )
        )
        identity = source_stamp(path)
        stamp = digest([identity, aborted])
        key = str(path), digest([str(root), cfg.extraction(tube, rel)])
        cached = (
            db.execute(
                "SELECT payload FROM ramp_cache_v1 WHERE path=? AND config=? AND stamp=?", (*key, stamp)
            ).fetchone()
            if db is not None and identity
            else None
        )
        if cached:
            try:
                data, error = json.loads(cached[0])
                rows.extend(Ramp(**item) for item in data)
                if error:
                    issues.append(f"{rel} · {error}")
                continue
            except (ValueError, TypeError):
                pass
        progress(f"Run {i}/{len(files)} · {path.name}")
        error = ""
        stable = bool(identity)
        try:
            values = extract_file(path, rel, tube, meta, cfg, stamp, aborted)
        except (OSError, ValueError, UnicodeError) as exc:
            values, error = [], str(exc)
            stable &= not isinstance(exc, OSError)
        if identity != source_stamp(path):
            values, error, stable = [], "읽는 중 파일 변경", False
        rows.extend(values)
        if error:
            issues.append(f"{rel} · {error}")
        if db is not None and stable:
            db.execute(
                "INSERT OR REPLACE INTO ramp_cache_v1 VALUES(?,?,?,?)",
                (*key, stamp, json.dumps([[asdict(v) for v in values], error], ensure_ascii=False)),
            )
    # Compute idle time using distinct runs, not different zones of the same run.
    prior = {}
    unique = {}
    for row in sorted(rows, key=lambda r: (r.start, r.path)):
        run = (row.tube, row.start)
        if run not in unique:
            idle = None
            if row.tube in prior:
                seconds = (pd.Timestamp(row.start) - pd.Timestamp(prior[row.tube])).total_seconds()
                idle = seconds / 3600 if seconds >= 0 else None
            unique[run] = idle
            prior[row.tube] = max(prior.get(row.tube, row.end), row.end)
        row.idle_hours = unique[run]
        if row.mode == "미확인" and cfg.cold_idle_hours and row.idle_hours is not None:
            row.mode = "냉간 추정" if row.idle_hours >= cfg.cold_idle_hours else "재승온 추정"
    # Archived copies of a run must not count as additional runs.
    seen = set()
    clean = []
    for r in sorted(rows, key=lambda r: (r.start, r.path)):
        identity = r.tube, r.zone, r.recipe, r.start, r.step
        if identity not in seen:
            clean.append(r)
            seen.add(identity)
    return clean, issues
