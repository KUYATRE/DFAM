"""Gas Usage source enumeration, recording windows and overlap groups."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
import os
from pathlib import Path
import re

import numpy as np
import pandas as pd

type Progress = Callable[[int, int, str], None]
type Cancelled = Callable[[], bool]
type Bounds = tuple[int, int]

DEFAULT_N2 = ("Low N2(PV)", "High N2(PV)", "POCL N2(PV)", "Door Purge N2(PV)")
DEFAULT_O2 = ("High O2(PV)", "Low O2(PV)")
NS_PER_SECOND = 1_000_000_000
NS_PER_HOUR = 3600 * NS_PER_SECOND
EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


class CalculationCancelled(Exception):
    pass


@dataclass(frozen=True)
class GasUsageConfig:
    """Accept inclusive ISO dates, or YYYY-MM for whole-month callers."""
    start_month: str
    end_month: str
    n2_columns: tuple[str, ...] = DEFAULT_N2
    o2_columns: tuple[str, ...] = DEFAULT_O2
    time_column: str = "Time"
    max_gap_seconds: float | None = None
    filename_period: bool = True

    @cached_property
    def date_bounds(self):
        dates = []
        for value, is_end in ((self.start_month, False), (self.end_month, True)):
            if re.fullmatch(r"\d{4}-\d{2}", value):
                month = pd.Period(value, "M")
                day = month.end_time.normalize() if is_end else month.start_time
            else:
                day = pd.Timestamp(date.fromisoformat(value))
            dates.append(day)
        return dates[0], dates[1] + pd.Timedelta(days=1)

    @cached_property
    def months(self):
        start, stop = self.date_bounds
        return pd.period_range(start, stop - pd.Timedelta(days=1), freq="M")

    @cached_property
    def month_windows(self):
        start, stop = self.date_bounds
        return [(str(m), max(start.value, m.start_time.value),
                 min(stop.value, (m + 1).start_time.value)) for m in self.months]

    def validate(self):
        start, stop = self.date_bounds
        if start >= stop:
            raise ValueError("The start date must be on or before the end date.")
        if len(self.months) > 120:
            raise ValueError("Select up to 120 months per calculation.")
        if self.max_gap_seconds is not None and (not np.isfinite(self.max_gap_seconds) or self.max_gap_seconds <= 0):
            raise ValueError("The maximum recording gap must be greater than zero seconds.")
        if not self.time_column.strip():
            raise ValueError("Enter the time column name.")
        if not self.n2_columns or not self.o2_columns:
            raise ValueError("Specify at least one flow column for each gas (N2 and O2).")
        all_columns = self.n2_columns + self.o2_columns
        if len(set(all_columns)) != len(all_columns) or self.time_column in all_columns:
            raise ValueError("Each gas column must be unique and separate from the time column.")


def tube_from_path(path):
    """Filename is authoritative, with a tube-directory fallback."""
    path = Path(path)
    for value in (path.stem.split("_")[0], path.parent.name):
        match = re.fullmatch(r"(?:TUBE|T|RT)[\s-]*0*(\d+)", value, re.IGNORECASE)
        if match:
            return f"TUBE{int(match[1]):02d}"
    return None


def proc_log_period(path):
    """TUBE##_YYMMDD_0/8/16, with a fixed eight-hour recording window."""
    match = re.fullmatch(r"TUBE(\d+)_(\d{6})_(\d{1,2})", Path(path).stem, re.IGNORECASE)
    if match is None or int(match[1]) < 1 or int(match[3]) not in (0, 8, 16):
        return None
    stamp = match[2]
    try:
        day = date(2000 + int(stamp[:2]), int(stamp[2:4]), int(stamp[4:])).toordinal()
    except ValueError:
        return None
    start = ((day - EPOCH_ORDINAL) * 24 + int(match[3])) * NS_PER_HOUR
    return f"TUBE{int(match[1]):02d}", (start, start + 8 * NS_PER_HOUR)


class IssueCounts:
    def __init__(self):
        self.counts = Counter()

    def append(self, issue):
        file, message, count = issue
        self.counts[file, message] += int(count)

    def extend(self, other):
        for row in other:
            self.append(row)

    def __iter__(self):
        return ([file, message, count] for (file, message), count in self.counts.items())


def overlap_components(paths, bounds):
    """Only files with potentially overlapping actual time ranges need disk ordering."""
    tubes = {}
    for index, path in enumerate(paths):
        tubes.setdefault(tube_from_path(path), []).append(index)
    components = []
    for indices in tubes.values():
        if any(bounds[i] is None for i in indices):
            components.append(indices)
            continue
        group, covered = [], None
        for index in sorted(indices, key=lambda i: (bounds[i][0], i)):
            start, end = bounds[index]
            if covered is not None and start >= covered:
                components.append(group)
                group = []
            group.append(index)
            # Equal-time-only files still contain one-second assumed samples.
            extent = max(end, start + 1)
            covered = extent if len(group) == 1 else max(covered, extent)
        if group:
            components.append(group)
    return components


def discover_csv(root, cancelled):
    """Use directory entry types, rather than a Path.is_file stat for every entry."""
    pending = [root]
    paths = []
    while pending:
        if cancelled():
            raise CalculationCancelled()
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if cancelled():
                        raise CalculationCancelled()
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.name.lower().endswith(".csv") and len(entry.name) > 4 and entry.is_file():
                            paths.append(Path(entry.path))
                    except OSError:
                        continue  # A directory entry can disappear during enumeration.
        except OSError:
            continue  # Match pathlib glob's unreadable subtree handling.
    return sorted(paths)


@dataclass
class LogSelection:
    """One ordered inventory. Candidate indices are also disk sort tie-breakers."""

    config: GasUsageConfig
    paths: list[Path]
    candidates: list[Path] = field(default_factory=list, init=False)
    bounds: list[Bounds | None] = field(default_factory=list, init=False)
    identities: set[str] = field(default_factory=set, init=False)
    rejected_names: list[str] = field(default_factory=list, init=False)
    issues: IssueCounts = field(default_factory=IssueCounts, init=False)
    prior_boundary_files: int = 0
    next_boundary_files: int = 0

    def select_filenames(self, progress: Progress, cancelled: Cancelled) -> None:
        """Include both midnight neighbours, then clip by actual timestamps during integration."""
        start, stop = self.config.date_bounds
        period_start, period_end = start.value, stop.value
        for i, path in enumerate(self.paths):
            if cancelled():
                raise CalculationCancelled()
            if i % 100 == 0:
                progress(i, len(self.paths), "Selecting dates by filename without reading CSV contents")
            parsed = proc_log_period(path)
            if parsed is None:
                self.rejected_names.append(str(path))
                self.issues.append([str(path), "Filename excluded: expected TUBE##_YYMMDD_0/8/16.csv", 1])
                continue
            tube, bounds = parsed
            self.identities.add(tube)
            prior_boundary = bounds[1] == period_start
            next_boundary = bounds[0] == period_end
            if prior_boundary or next_boundary or period_start <= bounds[0] < period_end:
                self.candidates.append(path)
                self.bounds.append(bounds)
                self.prior_boundary_files += prior_boundary
                self.next_boundary_files += next_boundary

    def select_legacy(self, read_bounds: Callable[[Path], Bounds | None],
                      progress: Progress, cancelled: Cancelled) -> None:
        """Keep unreadable periods for the normal per-file flow diagnostics."""
        start, stop = self.config.date_bounds
        for i, path in enumerate(self.paths):
            if cancelled():
                raise CalculationCancelled()
            progress(i, len(self.paths), "Checking recording dates using the time column (legacy format)")
            try:
                bounds = read_bounds(path)
            except (ValueError, OSError, pd.errors.ParserError):
                bounds = None
            if bounds is not None and (bounds[1] < start.value or bounds[0] >= stop.value):
                tube = tube_from_path(path)
                if tube is not None:
                    self.identities.add(tube)
                continue
            self.candidates.append(path)
            self.bounds.append(bounds)
