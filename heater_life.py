"""Read RecipeProcLog and cache fixed-output Spike TC responses."""

import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from utils.source_metadata import source_stamp
from heater_spike import Response, digest, extract_zone
from process_logs.discovery import parse_log_filename, recipe_log_directories


@dataclass
class Settings:
    levels: list = field(default_factory=lambda: [80.0, 90.0, 100.0])
    tolerance: float = 1.0
    delay: float = 10.0
    window: float = 30.0
    min_points: int = 15
    tc_width: float = 10.0
    tc_min: float = -100.0
    tc_max: float = 1600.0
    max_tc_jump: float = 10.0
    max_gap: float = 5.0
    neighbor_width: float = 0.0
    split_recipe: bool = True
    ref_low: float = 700.0
    ref_high: float = 730.0
    cold_idle_hours: float = 0.0
    stable_range: float = 1.5
    stable_decline: float = 0.15
    age_weight: float = 1.0
    speed_weight: float = 1.0
    min_samples: int = 5
    alpha: float = 0.30
    consecutive: int = 3
    sigma: float = 3.0
    rate_delta: float = 1.0
    log_columns: dict = field(default_factory=dict)
    mappings: dict = field(default_factory=dict)
    conditions: dict = field(default_factory=dict)
    analysis_step: int = 9

    def extraction(self, tube, path):
        return digest(
            [
                "mv-quality-v1",
                self.protocol(),
                self.analysis_step,
                self.mappings.get(tube, {}) if tube else self.mappings,
                self.conditions.get(str(path), ""),
            ]
        )

    def protocol(self):
        return [
            "spike-v4-recipe-step",
            self.levels,
            self.tolerance,
            self.delay,
            self.window,
            self.min_points,
            self.tc_width,
            self.tc_min,
            self.tc_max,
            self.max_tc_jump,
            self.max_gap,
            self.neighbor_width,
            self.split_recipe,
            self.cold_idle_hours,
            self.log_columns,
        ]

    def rules(self):
        return {k: getattr(self, k) for k in ("min_samples", "alpha", "consecutive", "sigma", "rate_delta")}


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
        (r"rt[wi]\d+recipestepname", "stepname"),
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
        if "pv" in spec
        or "spike" in spec
        or (
            (re.fullmatch(r"ZONE\d+", z) or z in {"FN", "FCF", "FCC", "CN", "CRC", "CRR", "RR"})
            and ("mv" in spec or "sv" in spec)
        )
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
        wanted.update(spec[k] for k in ("spike", "pv", "sv", "mv", "power") if k in spec)
    if "time" not in fields or not zones:
        raise ValueError("Time 또는 Zone 온도/출력 태그 없음")
    frame = read_csv(path, usecols=lambda c: c in wanted)
    raw_time = frame[fields["time"]].astype("string").str.strip()
    time_only = raw_time.str.fullmatch(r"\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?", na=False)
    ticks = pd.to_datetime(raw_time.mask(time_only), format="mixed", errors="coerce")
    valid = ticks.dropna()
    if len(valid.unique()) < 2:
        raise ValueError("날짜·시간 샘플 부족")
    origin = valid.min()
    sec = (ticks - origin).dt.total_seconds()
    bad = [(float(v), float(v)) for v in sec[sec.duplicated(False) & sec.notna()].unique()]
    last = sec.cummax().ffill().shift(1)
    reversed_rows = sec < last
    bad.extend(zip(sec[reversed_rows], last[reversed_rows]))
    if sec.isna().any():
        missing = sec.isna()
        bad.extend(zip(sec.ffill().fillna(0)[missing], sec.bfill().fillna(sec.max())[missing]))
    order = ticks[ticks.notna() & ~ticks.duplicated(keep="last")].sort_values().index
    ordered_ticks = ticks.loc[order].reset_index(drop=True)
    # Logical CSV data record, starting at 1 after the header, before timestamp cleanup.
    ordered_ticks.attrs["source_records"] = (order + 1).to_numpy()
    return frame.loc[order].reset_index(drop=True), fields, zones, ordered_ticks, bad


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


def adjacent_outputs(zone, outputs):
    if re.fullmatch(r"ZONE\d+", zone):
        i = int(zone[4:])
        names = [f"ZONE{i - 1}", f"ZONE{i + 1}"]
    else:
        physical = ["FN", "FCF", "FCC", "CN", "CRC", "CRR", "RR"]
        if zone not in physical:
            return []
        i = physical.index(zone)
        names = [physical[j] for j in (i - 1, i + 1) if 0 <= j < len(physical)]
    return [outputs[n] for n in names if n in outputs]


@dataclass
class BoatSteps:
    markers: pd.Series | None
    entry: int | None
    start: int | None
    out: int | None
    issue: str = ""


def boat_steps(frame, fields):
    """Locate the source records used to establish the Boat In/Out analysis boundaries."""
    if "stepname" not in fields:
        return BoatSteps(None, None, None, None, "Step 이름 태그 누락 · Boat In/Out 확인 불가")
    names = frame[fields["stepname"]].astype("string").str.strip().str.casefold().replace("", pd.NA)
    number_changes = pd.Series(False, index=frame.index)
    if "stepno" in fields:
        numbers = frame[fields["stepno"]].astype("string").str.strip().replace("", pd.NA).ffill().fillna("")
        number_changes = numbers.ne(numbers.shift(fill_value=""))
        segments = number_changes.cumsum()
        # A step name can arrive after its number. Fill only within that numbered occurrence.
        names = names.groupby(segments).ffill().fillna(names.groupby(segments).bfill())
    else:
        names = names.ffill()
    markers = names.fillna("").str.replace(r"[\s_-]+", "", regex=True)
    entries = np.flatnonzero(markers.eq("boatin"))
    exits = np.flatnonzero(markers.eq("boatout"))
    out = int(exits[0]) if len(exits) else None
    if not len(entries):
        return BoatSteps(markers, None, None, out, "Boat In Step 미확인")
    entry = entries[0]
    changes = number_changes | markers.ne(markers.shift(fill_value=""))
    after = np.flatnonzero(changes.iloc[entry + 1 : out]) + entry + 1
    if len(after) < 2:
        why = "Boat Out 전 Boat In 다다음 Step 미확보" if out is not None else "Boat In 다다음 Step 미확보"
        return BoatSteps(markers, entry, None, out, why)
    return BoatSteps(markers, entry, after[1], out)


def boat_step_bounds(frame, fields, sec):
    steps = boat_steps(frame, fields)
    if steps.issue:
        return None, steps.issue
    return (sec[steps.start], sec[steps.out] if steps.out is not None else np.inf), ""


def extract_file(path, rel, tube, meta, cfg, stamp, aborted=False):
    if not tube:
        header = read_csv(path, nrows=0).columns
        tube_col = mapped_fields(header, cfg.log_columns).get("tubeid")
        if tube_col:
            tube = first_value(read_csv(path, usecols=[tube_col]), {"tubeid": tube_col}, "tubeid")
    overrides = cfg.mappings.get(tube, {})
    frame, fields, zones, times, bad_time = load_trace(path, overrides, cfg.log_columns)
    sec = (times - times.iloc[0]).dt.total_seconds().to_numpy()
    bounds, step_issue = boat_step_bounds(frame, fields, sec)
    step_numbers = (
        pd.to_numeric(frame[fields["stepno"]], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
        if "stepno" in fields
        else None
    )
    recipe = (
        first_value(frame, fields, "recipename")
        or (meta.recipe if meta else "")
        or cfg.conditions.get(str(rel), "")
    )
    mode = first_value(frame, fields, "startmode") or "미확인"
    flagged = np.zeros(len(frame), dtype=bool)
    if "abort" in fields:
        values = frame[fields["abort"]].fillna("").astype(str).str.strip().str.lower()
        flagged |= ~values.isin(["", "0", "0.0", "false", "normal", "none", "no"]).to_numpy()
    for key in ("stepname", "status"):
        if key in fields:
            flagged |= frame[fields[key]].astype(str).str.contains(r"\babort(?:ed)?\b", case=False).to_numpy()
    cutoff = None
    if flagged.any():
        cutoff = float(sec[np.flatnonzero(flagged)[0]])
    elif (aborted or path.stem.upper().endswith("_AB")) and meta and meta.dt:
        cutoff = float((pd.Timestamp(meta.dt) - times.iloc[0]).total_seconds())
    elif aborted or path.stem.upper().endswith("_AB"):
        cutoff = 0.0
    aborted = cutoff is not None
    outputs = {zone: vector(frame, spec, "mv") for zone, spec in zones.items()}
    out = []
    for zone, spec in zones.items():
        power = vector(frame, spec, "power")
        if spec.get("unit") == "W":
            power = power / 1000
        selected_step = int(spec.get("analysis_step", cfg.analysis_step))
        signature = digest([cfg.protocol(), selected_step, spec.get("spike"), spec.get("mv")])
        base = {
            "path": str(rel),
            "tube": tube,
            "zone": zone,
            "analysis_step": selected_step,
            "recipe": recipe,
            "start": str(times.iloc[0]),
            "end": str(times.iloc[-1]),
            "mode": mode,
            "stamp": stamp,
            "tag_signature": signature,
            "aborted": aborted,
            "recipe_group": recipe if cfg.split_recipe else "",
            "quality": "Tube ID 미확인"
            if not tube
            else ("Recipe 미확인 · 동일 조건 지정 필요" if cfg.split_recipe and not recipe else step_issue),
        }
        out.extend(
            extract_zone(
                base,
                cfg,
                sec,
                vector(frame, spec, "spike"),
                outputs[zone],
                power,
                adjacent_outputs(zone, outputs),
                bad_time,
                cutoff,
                bounds,
                step_numbers,
            )
        )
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


def run_metadata(path):
    if path.stem.upper().endswith(("_AB", "_END")):
        return parse_log_filename(path.with_stem(path.stem.rsplit("_", 1)[0]))
    return parse_log_filename(path)


def shift_or_companion(path):
    return bool(
        re.fullmatch(r"tube\d+_\d{6}_\d{1,2}", path.stem, re.IGNORECASE)
        or (
            re.search(r"_\d{8}_\d{4,6}_(?:AB|END)$", path.stem, re.IGNORECASE)
            and not parse_log_filename(path.with_stem(path.stem.rsplit("_", 1)[0]))
        )
        or any(
            p.casefold() in {"proclog", "recipehistorylog", "recipedailyhistorylog", "alarmhistorylog"}
            for p in path.parts
        )
    )


def scan_sources(root, cancelled, history_dir, extra):
    aborts = abort_lookup(history_dir)
    files = []
    for folder, tube_folder, names in recipe_log_directories(root, cancelled):
        for name in sorted(names):
            if name.lower().endswith(".csv"):
                path = folder / name
                # Shift-level ProcLog and companion recipe-history exports are not individual runs.
                if shift_or_companion(path):
                    continue
                meta = run_metadata(path)
                tube = str(
                    tube_folder or (folder.relative_to(root) / meta.tube if meta else folder.relative_to(root))
                )
                files.append((path, meta, tube if tube != "." else ""))
    issues = []
    if extra and shift_or_companion(Path(extra)):
        issues.append(f"{Path(extra).name} · Run별 RecipeProcLog가 아닌 파일")
    elif extra and Path(extra).is_file() and not any(p == Path(extra) for p, _, _ in files):
        path = Path(extra).resolve()
        meta = run_metadata(path)
        files.append((path, meta, meta.tube if meta else path.parent.name))
    return files, aborts, issues


def scan(root, cfg, db, cancelled=lambda: False, progress=lambda s: None, history_dir=None, extra=None, *, sources=None):
    root = Path(root).resolve()
    files, aborts, issues = sources if sources is not None else scan_sources(root, cancelled, history_dir, extra)
    rows = []
    if db is not None:
        db.execute(
            "CREATE TABLE IF NOT EXISTS spike_cache_v1 (path TEXT, config TEXT, stamp TEXT, payload TEXT, PRIMARY KEY(path,config))"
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
                "SELECT payload FROM spike_cache_v1 WHERE path=? AND config=? AND stamp=?", (*key, stamp)
            ).fetchone()
            if db is not None and identity
            else None
        )
        if cached:
            try:
                data, error = json.loads(cached[0])
                rows.extend(Response(**item) for item in data)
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
                "INSERT OR REPLACE INTO spike_cache_v1 VALUES(?,?,?,?)",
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
        identity = r.tube, r.zone, r.start, r.group()
        if identity not in seen:
            clean.append(r)
            seen.add(identity)
    return clean, issues
