"""Select recent RecipeProcLog runs using filename metadata only."""

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event

import pandas as pd


@dataclass(frozen=True)
class LogMeta:
    path: Path
    tube: str
    recipe: str
    job_id: str
    date_str: str
    time_str: str
    dt: datetime | None


def parse_log_filename(path: Path) -> LogMeta | None:
    if path.suffix.lower() != ".csv":
        return None
    fields = path.stem.rsplit("_", 3)
    if len(fields) != 4 or "_" not in fields[0]:
        return None
    prefix, job, day, time = fields
    tube, recipe = prefix.split("_", 1)
    if not re.fullmatch(r"[0-9]{8}", day) or not re.fullmatch(r"[0-9]{4}(?:[0-9]{2})?", time):
        return None
    try:
        started = datetime(int(day[:4]), int(day[4:6]), int(day[6:]),
                           int(time[:2]), int(time[2:4]), int(time[4:] or 0))
    except ValueError:
        started = None
    return LogMeta(path, tube, recipe.strip(), job, day, time, started)


_TUBE_FOLDER = re.compile(r"(?:TUBE|(?:AR|RP)CVD\d+-)(\d+)", re.I)
_OTHER_LOG_FOLDERS = {"alarmhistorylog", "recipehistorylog", "recipedailyhistorylog", "proclog"}


def tube_folder_number(name: str) -> int | None:
    match = _TUBE_FOLDER.fullmatch(name)
    return int(match[1]) if match else None


def recipe_log_directories(root: Path, cancelled, excluded=()):
    if not root.is_dir():
        raise OSError(f"Process Logs folder is unavailable: {root}")

    def raise_error(error):
        raise error

    for folder, directories, files in root.walk(on_error=raise_error):
        if cancelled():
            return
        directories[:] = [name for name in directories
                          if name.casefold() not in _OTHER_LOG_FOLDERS and folder / name not in excluded]
        relative = folder.relative_to(root)
        tube_folder = next((parent for parent in (relative, *relative.parents)
                            if _TUBE_FOLDER.fullmatch(parent.name)), None)
        yield folder, tube_folder, files


def scan_latest_runs(root: Path, cancelled: Event, excluded=()):
    """Keep up to five runs for each (tube folder, recipe), and five overall."""
    groups = {}
    for folder, tube_folder, files in recipe_log_directories(root, cancelled.is_set, excluded):
        relative = folder.relative_to(root)
        if tube_folder is not None:
            groups.setdefault(str(tube_folder), {})
        for name in files:
            if cancelled.is_set():
                return {}
            run = parse_log_filename(folder / name)
            if run is None or run.dt is None or not run.tube or not run.recipe:
                continue
            if tube_folder is not None:
                tube = str(tube_folder)
            else:
                tube = str(relative) if relative.parts else run.tube
            by_recipe = groups.setdefault(tube, {})
            for key in (None, run.recipe):
                recent = by_recipe.setdefault(key, [])
                recent.append(run)
                recent.sort(key=lambda entry: (entry.dt, entry.path), reverse=True)
                del recent[5:]
    return groups


def scan_logs(root_dir: Path) -> pd.DataFrame:
    """
    root_dir 하위 모든 csv를 스캔해서 파일명 기반 메타를 DataFrame으로 반환.
    columns: path, tube, recipe, job_id, date, time, dt
    """
    rows = []
    for p in root_dir.rglob("*.csv"):
        meta = parse_log_filename(p)
        if meta is None:
            continue
        rows.append({
            "path": str(meta.path),
            "tube": meta.tube,
            "recipe": meta.recipe,
            "job_id": meta.job_id,
            "date": meta.date_str,
            "time": meta.time_str,
            "dt": meta.dt,
        })

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    df["date_dt"] = pd.to_datetime(df["date"], format="%Y%m%d", errors="coerce")
    df = (
        df.dropna(subset=["date_dt"])
          .sort_values(["date_dt", "tube", "recipe", "job_id"])
          .reset_index(drop=True)
    )
    return df
