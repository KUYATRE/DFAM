"""Boat runs recorded in daily summaries and per-run equipment history files."""

import csv
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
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
    step_history: bool = False

    @property
    def count_number(self):
        whole, _, decimal = self.count.partition(".")
        if whole.isascii() and whole.isdecimal() and len(whole) < 16 and not decimal.strip("0"):
            return int(whole)
        return None


@dataclass(frozen=True, slots=True)
class RunGap:
    previous: BoatRun
    following: BoatRun

    @property
    def start(self):
        return self.previous.end

    @property
    def end(self):
        return self.following.start


BoatGap = RunGap  # Original name used by callers for same-boat intervals.


_HISTORY_NAME = re.compile(r"(.+)_(\d{8})_(\d{4}(?:\d{2})?)(_AB)?", re.IGNORECASE)


def parse_history_log_filename(path):
    match = _HISTORY_NAME.fullmatch(path.stem)
    if path.suffix.lower() == ".csv" and path.parent.name.strip() and match:
        return match[1].strip(), match[2], match[3], bool(match[4])
    return None


def _status_kind(status):
    return next((key for key in ("ABORT", "REWORK", "NORMAL") if key in status.upper()), "OTHER")


def _read_step_history(path, reader, filename, cancelled):
    recipe, _, _, aborted = filename
    fields = reader.fieldnames
    boat_columns = [key for key in fields if re.fullmatch(r"mboat\d+", key)]
    if "boatid" in fields:
        boat_columns.append("boatid")
    boats = {}
    start = end = None
    first_step = last_step = job = status = ""
    skipped = 0
    for row in reader:
        if cancelled():
            return [], 0
        try:
            moment = datetime.fromisoformat((row["time"] or "").strip())
            if moment.tzinfo:
                raise ValueError
        except ValueError:
            skipped += 1
            continue
        step = (row.get("stepno") or row.get("step") or "").strip()
        if start is None or moment < start:
            start, first_step = moment, step
        if end is None or moment >= end:
            end, last_step = moment, step
        row_job = (row.get("jobid") or "").strip()
        if not job and row_job.strip("0"):
            job = row_job
        recipe = (row.get("recipename") or recipe).strip()
        status = (row.get("status") or status).strip()
        aborted |= (row.get("abort") or "").strip().lower() in {"1", "1.0", "true", "abort"}
        for key in boat_columns:
            boat = (row.get(key) or "").strip()
            if not boat.strip("0"):
                continue
            count = (row.get(key + "runcnt") or row.get("boatrcount") or row.get("boatruncnt") or "").strip()
            if boat not in boats or (count and moment >= boats[boat][0]):
                boats[boat] = moment, count
    if start is None:
        raise ValueError("유효한 Time 기록 없음")
    if aborted and "ABORT" not in status.upper():
        status = "ABORT"
    if not status:
        status = "REWORK" if recipe.upper().startswith("R_") else "NORMAL"
    step = first_step if first_step == last_step else f"{first_step}~{last_step}"
    # A tube is occupied even if the controller recorded no boat identifier.
    if not boats:
        boats[""] = end, ""
    return [BoatRun(boat, path.parent.name, job, recipe, count, step, start, end,
                    status, _status_kind(status), path, step_history=True)
            for boat, (_, count) in boats.items()], skipped


def _read_file(path, root, encoding, cancelled):
    runs = []
    skipped = 0
    with path.open(encoding=encoding, newline="") as stream:
        reader = csv.DictReader(stream)
        reader.fieldnames = [re.sub(r"[\s_]+", "", key.strip()).lower()
                             for key in reader.fieldnames or ()]
        required = {"boatid", "starttime", "endtime", "status"}
        if not required.issubset(reader.fieldnames):
            filename = parse_history_log_filename(path)
            if filename and "time" in reader.fieldnames:
                return _read_step_history(path, reader, filename, cancelled)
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
            runs.append(BoatRun(
                row["boatid"], row.get("tube") or tube, row.get("jobid", ""),
                row.get("recipename", ""), row.get("boatrcount") or row.get("boatruncnt", ""),
                row.get("step", ""), start, end, row["status"], _status_kind(row["status"]), path,
            ))
    return runs, skipped


class RunIndex:
    """Find overlapping runs without traversing every recorded day on each repaint."""
    def __init__(self, runs):
        self.runs = runs
        self.latest_ends = []
        self.tubes = set()
        self.boats = set()
        self.first_runs = set()
        self.reset_after = set()
        self.gaps = defaultdict(list)
        self.tube_gaps = defaultdict(list)
        self.previous_boat_end = {}
        self.history_boats = defaultdict(dict)
        previous = {}
        boat_occupants = {}
        tube_occupants = {}
        latest = datetime.min
        for run in runs:
            latest = max(latest, run.end)
            self.latest_ends.append(latest)
            self.tubes.add(run.tube)
            if run.step_history:
                self.history_boats[run.source][run.boat] = run
            self._record_gap(run, run.tube, tube_occupants, self.tube_gaps)
            if not run.boat:
                continue
            self.boats.add(run.boat)
            prior = previous.get(run.boat)
            count = run.count_number
            reset = prior is not None and count is not None and prior[1] is not None and count < prior[1]
            if reset:
                self.reset_after.add(prior[0])
            if prior is None or reset:
                # Abort retains the completed-run count. A first failed attempt can therefore be 0.
                if count == 0 or (count == 1 and run.kind in ("NORMAL", "REWORK")):
                    self.first_runs.add(run)
            previous[run.boat] = run, count
            prior_boat = self._record_gap(run, run.boat, boat_occupants, self.gaps)
            if prior_boat is not None:
                self.previous_boat_end[run] = prior_boat.end

    @staticmethod
    def _record_gap(run, key, occupants, gaps):
        # Overlapping runs occupy the boat or tube until the last of them finishes.
        occupant = occupants.get(key)
        if occupant and occupant.end < run.start:
            gaps[key].append(RunGap(occupant, run))
        if not occupant or run.end >= occupant.end:
            occupants[key] = run
        return occupant

    def between(self, start, end):
        left = bisect_left(self.latest_ends, start)
        right = bisect_left(self.runs, end, lo=left, key=lambda run: run.start)
        return (r for r in self.runs[left:right] if r.end > start or r.start == start)

    def gaps_between(self, start, end, boat=None, *, by_tube=False, tube=None):
        collection, key = (self.tube_gaps, tube) if by_tube else (self.gaps, boat)
        groups = (collection.get(key, ()),) if key else collection.values()
        for gaps in groups:
            left = bisect_right(gaps, start, key=lambda gap: gap.end)
            right = bisect_left(gaps, end, lo=left, key=lambda gap: gap.start)
            for gap in gaps[left:right]:
                if boat and by_tube:
                    previous = self.history_boats.get(gap.previous.source, {}).get(boat, gap.previous)
                    following = self.history_boats.get(gap.following.source, {}).get(boat, gap.following)
                    if previous.boat != boat or following.boat != boat:
                        continue
                    gap = RunGap(previous, following)
                if tube and (gap.previous.tube != tube or gap.following.tube != tube):
                    continue
                yield gap


def _file_day(path):
    history = parse_history_log_filename(path)
    match = re.search(r"_(\d{6}|\d{8})$", path.stem)
    value = history[1] if history else match[1] if match else None
    if value:
        try:
            return datetime.strptime(value, "%y%m%d" if len(value) == 6 else "%Y%m%d").date()
        except ValueError:
            pass
    return None


def index_history_filenames(root, cancelled):
    by_day = defaultdict(list)
    undated = 0
    for path in root.rglob("*.csv"):
        if cancelled():
            break
        day = _file_day(path)
        if day:
            by_day[day].append(path)
        else:
            undated += 1
    return by_day, undated


def load_boat_history(root, cancelled=lambda: False, *, paths=None, cache=None):
    """Return chronological runs and per-file diagnostics. Retries remain separate runs."""
    if not root.is_dir():
        raise OSError(f"로그 폴더를 찾을 수 없습니다. {root}")
    unique = {}
    issues = []
    for path in sorted(root.rglob("*.csv") if paths is None else paths):
        if cancelled():
            return [], []
        try:
            cached = cache.get(path) if cache is not None else None
            if cache is not None:
                stat = path.stat()
                revision = root, stat.st_mtime_ns, stat.st_size
            if cached and cached[0] == revision:
                _, rows, skipped = cached
            else:
                try:
                    rows, skipped = _read_file(path, root, "utf-8-sig", cancelled)
                except UnicodeDecodeError:
                    rows, skipped = _read_file(path, root, "cp949", cancelled)
                if cancelled():
                    return [], []
                if cache is not None:
                    cache[path] = revision, rows, skipped
        except (OSError, ValueError, csv.Error) as exc:
            issues.append(f"{path.relative_to(root)} · {exc}")
            rows, skipped = [], 0
        if skipped:
            issues.append(f"{path.relative_to(root)} · Boat ID 또는 시간 오류 {skipped}행")
        for run in rows:
            unique[run.tube, run.boat, run.job, run.start] = run

    streaks = Counter()
    result = []
    for run in sorted(unique.values(), key=_run_order):
        if run.boat and run.kind == "ABORT":
            streaks[run.boat] += 1
            run = replace(run, streak=streaks[run.boat])
        elif run.kind in ("NORMAL", "REWORK"):
            streaks[run.boat] = 0
        result.append(run)
    return result, issues


def _run_order(run):
    return run.start, run.end, run.tube, run.boat
