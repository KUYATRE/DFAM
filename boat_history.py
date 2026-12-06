"""Boat runs recorded in equipment RecipeDailyHistoryLog CSV files."""

import csv
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
import re


@dataclass(frozen=True)
class BoatRun:
    boat: str
    tube: str
    job: str
    recipe: str
    count: str
    step: str
    start: datetime
    end: datetime
    status: str
    kind: str
    source: Path
    streak: int = 0


def _read_file(path, root, encoding, cancelled):
    runs = []
    skipped = 0
    with path.open(encoding=encoding, newline="") as stream:
        reader = csv.DictReader(stream)
        reader.fieldnames = [re.sub(r"[\s_]+", "", key.strip()).lower()
                             for key in reader.fieldnames or ()]
        required = {"boatid", "starttime", "endtime", "status"}
        if not required.issubset(reader.fieldnames):
            raise ValueError("BoatID, StartTime, EndTime 또는 Status 열 누락")
        # Daily log names include the tube even when copied out of its folder.
        match = re.fullmatch(r"(.+)_(?:\d{6}|\d{8})", path.stem)
        folder = path.parent.relative_to(root)
        tube = match[1] if match else path.parent.name
        if folder.parts:
            tube = str(folder)
        for row in reader:
            if cancelled():
                break
            row = {key: (value or "").strip() for key, value in row.items() if key}
            try:
                start = datetime.fromisoformat(row["starttime"])
                end = datetime.fromisoformat(row["endtime"])
                if start.tzinfo or end.tzinfo or end < start or not row["boatid"]:
                    raise ValueError
            except (ValueError, KeyError):
                skipped += 1
                continue
            status = row["status"].upper()
            kind = next((key for key in ("ABORT", "REWORK", "NORMAL") if key in status), "OTHER")
            runs.append(BoatRun(
                row["boatid"], row.get("tube") or tube, row.get("jobid", ""),
                row.get("recipename", ""), row.get("boatrcount") or row.get("boatruncnt", ""),
                row.get("step", ""), start, end, row["status"], kind, path,
            ))
    return runs, skipped


class RunIndex:
    """Find overlapping runs without traversing every recorded day on each repaint."""
    def __init__(self, runs):
        self.runs = runs
        self.latest_ends = []
        self.tubes = set()
        self.boats = set()
        latest = datetime.min
        for run in runs:
            latest = max(latest, run.end)
            self.latest_ends.append(latest)
            self.tubes.add(run.tube)
            self.boats.add(run.boat)

    def between(self, start, end):
        left = bisect_left(self.latest_ends, start)
        right = bisect_left(self.runs, end, lo=left, key=lambda run: run.start)
        return (r for r in self.runs[left:right] if r.end > start or r.start == start)


def _file_day(path):
    match = re.search(r"_(\d{6}|\d{8})$", path.stem)
    if match:
        try:
            return datetime.strptime(match[1], "%y%m%d" if len(match[1]) == 6 else "%Y%m%d")
        except ValueError:
            pass
    return datetime.min


def load_boat_history(root, cancelled=lambda: False, preview=None):
    """Return chronological runs and per-file diagnostics. Retries remain separate runs."""
    if not root.is_dir():
        raise OSError(f"로그 폴더를 찾을 수 없습니다. {root}")
    unique = {}
    issues = []
    paths = sorted(root.rglob("*.csv"))
    recent = []
    if preview and paths:
        days = {p: _file_day(p) for p in paths}
        newest = max(days.values())
        if newest != datetime.min:
            cutoff = newest - timedelta(days=1)
            recent = [p for p in paths if days[p] >= cutoff]
            paths = recent + [p for p in paths if days[p] < cutoff]
    for number, path in enumerate(paths, 1):
        if cancelled():
            return [], []
        try:
            try:
                rows, skipped = _read_file(path, root, "utf-8-sig", cancelled)
            except UnicodeDecodeError:
                rows, skipped = _read_file(path, root, "cp949", cancelled)
        except (OSError, ValueError, csv.Error) as exc:
            issues.append(f"{path.relative_to(root)} · {exc}")
            rows, skipped = [], 0
        if skipped:
            issues.append(f"{path.relative_to(root)} · Boat ID 또는 시간 오류 {skipped}행")
        for run in rows:
            unique[run.tube, run.boat, run.job, run.start] = run
        if number == len(recent) and number < len(paths) and unique and not cancelled():
            # Earlier runs can affect streaks. Publish raw statuses until the full pass finishes.
            preview(sorted(unique.values(), key=_run_order))

    streaks = Counter()
    result = []
    for run in sorted(unique.values(), key=_run_order):
        if run.kind == "ABORT":
            streaks[run.boat] += 1
            run = replace(run, streak=streaks[run.boat])
        elif run.kind in ("NORMAL", "REWORK"):
            streaks[run.boat] = 0
        result.append(run)
    return result, issues


def _run_order(run):
    return run.start, run.end, run.tube, run.boat
