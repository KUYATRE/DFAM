"""Integrate recorded gas flow, with one assumed second per repeated-time row."""

from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

# Keep the public gas_usage names available to existing dialogs and scripts.
from gas_usage_cache import (
    ComponentCache, component_cache_keys as component_cache_keys, load_result, query_key, save_result,
    selection_fingerprint, source_fingerprint, source_stamp,
)
from gas_usage_report import (
    GasUsageResult, build_result, restore_result,
    HOUR_COLUMNS as HOUR_COLUMNS, ISSUE_COLUMNS as ISSUE_COLUMNS, VOLUME_COLUMNS as VOLUME_COLUMNS,
    export_gas_usage as export_gas_usage, select_usage_month as select_usage_month,
    summarize_usage as summarize_usage,
)
from gas_usage_sources import (
    CalculationCancelled, Cancelled, GasUsageConfig, IssueCounts, LogSelection, NS_PER_SECOND, Progress,
    discover_csv, overlap_components, tube_from_path,
    DEFAULT_N2 as DEFAULT_N2, DEFAULT_O2 as DEFAULT_O2, EPOCH_ORDINAL as EPOCH_ORDINAL,
    NS_PER_HOUR as NS_PER_HOUR, proc_log_period as proc_log_period,
)
from gas_usage_storage import CSV_CHUNK_ROWS, DiskIntervalStore


# Exact geometric conversion; retain the standard conditions of the source sccm.
# NIST Handbook 44, Appendix C: 1 ft^3 = 28 316.846 592 cm^3.
CM3_PER_FT3 = 28316.846592
CHANNEL_COLUMNS = ["Month", "Tube", "Gas", "Channel", "Volume (ft³)", "Recorded (h)"]
SHORT_GAP_NS = 3 * NS_PER_SECOND
FILENAME_EARLY_NS = NS_PER_SECOND  # HMI can record a row one second before its named shift.


def normalize_column(value):
    return str(value).replace("\ufeff", "").replace("\xa0", " ").strip()


def read_flow_csv(path, config, encoding="utf-8-sig"):
    wanted = {config.time_column, *config.n2_columns, *config.o2_columns, "Tube ID", "TubeID"}
    return pd.read_csv(path, encoding=encoding, dtype=str, chunksize=CSV_CHUNK_ROWS,
                       usecols=lambda c: normalize_column(c) in wanted)


def parse_times(raw):
    # Numeric elapsed times are not calendar timestamps and cannot define months.
    text = raw.astype("string").str.strip()
    numeric = text.str.fullmatch(r"[+-]?\d+(?:\.\d+)?", na=False)
    compact = text.str.match(r"^\d{8}-\d{2}:\d{2}:\d{2}", na=False)
    text = text.mask(numeric)
    text.loc[compact] = text.loc[compact].str.replace(
        r"^(\d{4})(\d{2})(\d{2})-", r"\1-\2-\3 ", regex=True)
    result = pd.to_datetime(text, errors="coerce", format="mixed")
    if not pd.api.types.is_datetime64_dtype(result.dtype):
        raise ValueError("Use the equipment's local date and time consistently throughout the log.")
    return result


def read_time_bounds(path, time_column, cancelled=lambda: False, cooperate=lambda: None):
    """Inspect only timestamps; a filename alone cannot exclude a crossing run."""
    for encoding in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            first = last = None
            with pd.read_csv(path, encoding=encoding, chunksize=CSV_CHUNK_ROWS,
                             usecols=lambda c: normalize_column(c) == time_column) as reader:
                for chunk in reader:
                    cooperate()
                    if cancelled():
                        raise CalculationCancelled()
                    if len(chunk.columns) != 1:
                        return None
                    times = parse_times(chunk.iloc[:, 0]).dropna()
                    if not times.empty:
                        lo, hi = int(times.min().value), int(times.max().value)
                        first = lo if first is None else min(first, lo)
                        last = hi if last is None else max(last, hi)
            return None if first is None else (first, last)
        except UnicodeDecodeError:
            continue
    return None


class LogPeriodIndex:
    """Optional local cache of actual CSV time bounds, never of gas totals."""
    def __init__(self, cache_path=None):
        self.connection = None
        if cache_path is not None:
            try:
                Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
                self.connection = sqlite3.connect(str(cache_path), timeout=1)
                self.connection.execute("""CREATE TABLE IF NOT EXISTS periods_v1 (
                    path TEXT, time_column TEXT, size INTEGER, mtime_ns INTEGER,
                    ctime_ns INTEGER, first_ns INTEGER, last_ns INTEGER,
                    PRIMARY KEY(path, time_column))""")
            except (OSError, sqlite3.Error):
                self.close()

    def close(self):
        if self.connection is not None:
            try:
                self.connection.commit()
            except sqlite3.Error:
                pass
            self.connection.close()
            self.connection = None

    def bounds(self, path, time_column, cancelled, cooperate=lambda: None):
        stat = path.stat()
        fingerprint = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        key = (str(path.resolve()), time_column)
        if self.connection is not None:
            try:
                row = self.connection.execute(
                    "SELECT size, mtime_ns, ctime_ns, first_ns, last_ns FROM periods_v1 WHERE path=? AND time_column=?",
                    key).fetchone()
                if row is not None and row[:3] == fingerprint:
                    return row[3:]
            except sqlite3.Error:
                self.close()
        bounds = read_time_bounds(path, time_column, cancelled, cooperate)
        after = path.stat()
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != fingerprint:
            # A live log changed during inspection: include it and do not cache it.
            return None
        if bounds is not None and self.connection is not None:
            try:
                self.connection.execute("INSERT OR REPLACE INTO periods_v1 VALUES (?, ?, ?, ?, ?, ?, ?)",
                                        (*key, *fingerprint, *bounds))
            except sqlite3.Error:
                self.close()
        return bounds


def flow_intervals(df, path, tube, config, issues, *, carried=False, time_ns=None):
    """Integrate accepted adjacent rows and count repeated timestamps as samples."""
    file = str(path)

    def issue(message, count=1):
        if count:
            issues.append([file, message, int(count)])

    if config.time_column not in df:
        raise ValueError("The time column is missing.")
    fresh = slice(1, None) if carried else slice(None)
    ns = time_ns
    if ns is None:
        ns = parse_times(df[config.time_column]).to_numpy(dtype="datetime64[ns]").view(np.int64)
    valid_time = ns != np.iinfo(np.int64).min
    issue("Invalid or missing timestamp (adjacent intervals excluded)", (~valid_time[fresh]).sum())
    # Compute differences only for valid timestamps, avoiding NaT overflow.
    pair = valid_time[:-1] & valid_time[1:]
    seconds = np.zeros(len(df) - 1)
    seconds[pair] = (ns[1:][pair] - ns[:-1][pair]) / 1e9
    repeated = pair & (seconds == 0)
    issue("Repeated timestamp: each additional row contributes one second at its recorded flow rate", repeated.sum())
    # Occurrence numbers survive chunk boundaries and distinguish repeated rows
    # from duplicate copies of the same file in the disk overlap path.
    if "_gas_repeat" in df:
        ordinal = df["_gas_repeat"].to_numpy(dtype=np.int64)
    else:
        positions = np.arange(len(df))
        ordinal = positions - np.maximum.accumulate(np.where(np.r_[True, ~repeated], positions, 0))
    valid = pair & (seconds > 0)
    if config.max_gap_seconds is not None:
        issue(f"Recording gap exceeds {config.max_gap_seconds:g} seconds (interval excluded)", (pair & (seconds > config.max_gap_seconds)).sum())
        valid &= seconds <= config.max_gap_seconds
    start, stop = config.date_bounds
    valid &= (ns[:-1] < stop.value) & (ns[1:] > start.value)
    frames = []
    for gas, columns in (("N2", config.n2_columns), ("O2", config.o2_columns)):
        missing = [c for c in columns if c not in df]
        if missing:
            if not carried:
                issue(f"{gas} excluded because columns are missing ({', '.join(missing)})")
            continue
        values = df[list(columns)].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
        rates = values.sum(axis=1)
        good = np.isfinite(values).all(axis=1) & (values >= 0).all(axis=1) & np.isfinite(rates)
        issue(f"{gas} negative, missing, or nonnumeric flow (adjacent intervals excluded)", (~good)[fresh].sum())
        mask = valid & good[:-1] & good[1:]
        if mask.any():
            intervals = pd.DataFrame({"Tube": tube, "Gas": gas,
                "start": ns[:-1][mask], "end": ns[1:][mask],
                "q0": rates[:-1][mask], "q1": rates[1:][mask], "File": file, "repeat": 0})
            for index, column in enumerate(columns):
                intervals[f"channel0:{column}"] = values[:-1, index][mask]
                intervals[f"channel1:{column}"] = values[1:, index][mask]
            frames.append(intervals)
        # These are extra assumed seconds, not synthetic wall-clock spans:
        # overlap removal must not erase them against the next normal interval.
        mask = repeated & good[1:] & (ns[1:] >= start.value) & (ns[1:] < stop.value)
        if mask.any():
            samples = pd.DataFrame({"Tube": tube, "Gas": gas,
                "start": ns[1:][mask], "end": ns[1:][mask],
                "q0": rates[1:][mask], "q1": rates[1:][mask], "File": file,
                "repeat": ordinal[1:][mask]})
            for index, column in enumerate(columns):
                samples[f"channel0:{column}"] = values[1:, index][mask]
                samples[f"channel1:{column}"] = values[1:, index][mask]
            frames.append(samples)
    valid_ns = ns[valid_time]
    first, last = (pd.Timestamp(valid_ns.min()), pd.Timestamp(valid_ns.max())) if valid_ns.size else (pd.NaT, pd.NaT)
    record = [file, tube, len(df), str(first), str(last)]
    return frames, record


def stage_flow_file(store, path, file_id, tube, config, cancelled, cooperate, expected_bounds=None):
    """Stage one CSV atomically; retain one boundary row between read chunks."""
    for encoding in ("utf-8-sig", "cp949", "euc-kr"):
        store.begin_file()
        issues = IssueCounts()
        count, carry, carry_ns, first, last = 0, None, None, pd.NaT, pd.NaT
        last_valid = np.iinfo(np.int64).min
        last_repeat = 0
        tube_ids = {}
        try:
            with read_flow_csv(path, config, encoding) as reader:
                for chunk in reader:
                    cooperate()
                    if cancelled():
                        raise CalculationCancelled()
                    chunk.columns = [normalize_column(c) for c in chunk.columns]
                    if chunk.columns.duplicated().any():
                        raise ValueError("Column names are duplicated after trimming whitespace.")
                    count += len(chunk)
                    if config.time_column not in chunk:
                        raise ValueError("The time column is missing.")
                    times = parse_times(chunk[config.time_column])
                    if expected_bounds is not None:
                        outside = times.notna() & ((times < pd.Timestamp(expected_bounds[0])) |
                                                  (times > pd.Timestamp(expected_bounds[1])))
                        if outside.any():
                            issues.append([str(path), "Row outside the named 8-hour window (up to one second early is allowed)", int(outside.sum())])
                        chunk = chunk.loc[~outside].copy()
                        times = times.loc[~outside]
                    ns = times.to_numpy(dtype="datetime64[ns]").astype("int64")
                    if not len(ns):
                        continue
                    high = np.maximum.accumulate(np.maximum(ns, last_valid))
                    prior = np.r_[last_valid, high[:-1]]
                    reverse = times.notna().to_numpy() & (ns < prior)
                    if reverse.any():
                        issues.append([str(path), "Backward timestamp excluded (earlier than the last valid timestamp)", int(reverse.sum())])
                    chunk = chunk.loc[~reverse].copy()
                    if chunk.empty:
                        continue
                    accepted_ns = ns[~reverse]
                    valid_indices = np.flatnonzero(accepted_ns != np.iinfo(np.int64).min)
                    ordinals = np.zeros(len(chunk), dtype=np.int64)
                    if len(valid_indices):
                        valid_ns = accepted_ns[valid_indices]
                        positions = np.arange(len(valid_ns))
                        starts = np.r_[True, valid_ns[1:] != valid_ns[:-1]]
                        group_start = np.maximum.accumulate(np.where(starts, positions, 0))
                        ranks = positions - group_start
                        if valid_ns[0] == last_valid:
                            ranks[group_start == 0] += last_repeat + 1
                        ordinals[valid_indices] = ranks
                        last_repeat = int(ranks[-1])
                        last_valid = int(valid_ns[-1])
                    chunk["_gas_repeat"] = ordinals
                    for column in ("Tube ID", "TubeID"):
                        if column in chunk:
                            ids = pd.to_numeric(chunk[column], errors="coerce").dropna()
                            tube_ids[column] = tube_ids.get(column, False) or not ids.empty
                            if (ids != int(tube[4:])).any():
                                raise ValueError("Tube ID differs from the tube in the file or folder name.")
                    block = pd.concat([carry, chunk], ignore_index=True) if carry is not None else chunk
                    block_ns = np.r_[carry_ns, accepted_ns] if carry is not None else accepted_ns
                    pieces, record = flow_intervals(block, path, tube, config, issues,
                                                    carried=carry is not None, time_ns=block_ns)
                    for frame in pieces:
                        columns = config.n2_columns if frame["Gas"].iloc[0] == "N2" else config.o2_columns
                        store.append(frame, file_id, columns)
                    lo, hi = pd.Timestamp(record[3]), pd.Timestamp(record[4])
                    if pd.notna(lo):
                        first = lo if pd.isna(first) else min(first, lo)
                        last = hi if pd.isna(last) else max(last, hi)
                    carry = block.iloc[-1:].copy()  # Keep the repeat ordinal, not the entire chunk.
                    carry_ns = int(block_ns[-1])
            if count < 2:
                raise ValueError("The time column is missing or the log has fewer than two rows.")
            if not all(tube_ids.values()):
                raise ValueError("Tube ID differs from the tube in the file or folder name.")
            store.finish_file()
            return [str(path), tube, count, str(first), str(last)], issues
        except UnicodeDecodeError:
            store.discard_file()
            continue
        except BaseException:
            store.discard_file()
            raise
    raise ValueError("Could not decode the CSV file.")


class NeedsDiskOrdering(Exception):
    pass


class SourceChanged(Exception):
    pass


class IntervalTotals:
    def __init__(self, config):
        self.config = config
        self.values = {}

    def add_repeated(self, tube, gas, timestamps, rates, channels):
        """One second at each repeated row's own rate, assigned to its timestamp month."""
        for month, lo, hi in self.config.month_windows:
            keep = (timestamps >= lo) & (timestamps < hi)
            if keep.any():
                values = np.r_[rates[keep].sum() / 60 / CM3_PER_FT3,
                               keep.sum() / 3600,
                               channels[keep].sum(axis=0) / 60 / CM3_PER_FT3]
                self.values.setdefault((tube, gas, month), np.zeros(len(values)))[:] += values

    def add(self, tube, gas, start, end, q0, q1, channels, unique_start=None):
        n = channels.shape[1] // 2
        if unique_start is None:
            unique_start = start
        for month, month_start, month_stop in self.config.month_windows:
            lo = np.maximum(unique_start, month_start)
            hi = np.minimum(end, month_stop)
            keep = hi > lo
            if not keep.any():
                continue
            duration = end[keep] - start[keep]
            left_fraction = (lo[keep] - start[keep]) / duration
            right_fraction = (hi[keep] - start[keep]) / duration
            included = hi[keep] - lo[keep]
            seconds = included / NS_PER_SECOND
            short = (duration < SHORT_GAP_NS) & (duration != NS_PER_SECOND)
            # Keep actual timestamps for ordering and clipping; only the duration
            # weight changes. Clipped intervals retain their share of the one second.
            seconds[short] = included[short] / duration[short]
            left = q0[keep] + (q1[keep] - q0[keep]) * left_fraction
            right = q0[keep] + (q1[keep] - q0[keep]) * right_fraction
            volume = np.sum((left + right) * .5 * seconds / 60) / CM3_PER_FT3
            c0, c1 = channels[keep, :n], channels[keep, n:]
            left_c = c0 + (c1 - c0) * left_fraction[:, None]
            right_c = c0 + (c1 - c0) * right_fraction[:, None]
            channel_volume = np.sum((left_c + right_c) * .5 * seconds[:, None] / 60, axis=0) / CM3_PER_FT3
            values = np.r_[volume, seconds.sum() / 3600, channel_volume]
            self.values.setdefault((tube, gas, month), np.zeros(n + 2))[:] += values

    def merge(self, other):
        for key, values in other.values.items():
            self.values.setdefault(key, np.zeros_like(values))[:] += values

    def frames(self):
        rows, channel_rows = [], []
        for (tube, gas, month), values in sorted(self.values.items()):
            rows.append([month, tube, gas, values[0], values[1]])
            columns = self.config.n2_columns if gas == "N2" else self.config.o2_columns
            for index, column in enumerate(columns):
                channel_rows.append([month, tube, gas, column, values[index + 2], values[1]])
        return (pd.DataFrame(rows, columns=["Month", "Tube", "Gas", "Volume", "Hours"]),
                pd.DataFrame(channel_rows, columns=CHANNEL_COLUMNS))


class DirectIntervalStore:
    """Constant-space fast path for one chronologically ordered, isolated file."""
    def __init__(self, config):
        self.config = config
        self.begin_file()

    def begin_file(self):
        self.totals = IntervalTotals(self.config)
        self.previous_end = {}

    def finish_file(self):
        pass

    def discard_file(self):
        self.begin_file()

    def append(self, frame, file_id, columns):
        tube, gas = frame["Tube"].iloc[0], frame["Gas"].iloc[0]
        start, end = frame["start"].to_numpy(), frame["end"].to_numpy()
        if (frame["repeat"] > 0).all():
            channels = np.column_stack([frame[f"channel1:{c}"].to_numpy() for c in columns])
            self.totals.add_repeated(tube, gas, start, frame["q1"].to_numpy(), channels)
            return
        if start[0] < self.previous_end.get(gas, np.iinfo(np.int64).min) or (start[1:] < end[:-1]).any():
            raise NeedsDiskOrdering()
        self.previous_end[gas] = int(end[-1])
        channels = np.column_stack([frame[f"channel{endpoint}:{c}"].to_numpy()
                                   for endpoint in (0, 1) for c in columns])
        self.totals.add(tube, gas, start, end, frame["q0"].to_numpy(), frame["q1"].to_numpy(), channels)


def integrate_intervals(store, config, issues, paths, cancelled=lambda: False, cooperate=lambda: None):
    """Read ordered disk batches, carrying covered-end state across boundaries."""
    totals = IntervalTotals(config)
    for tube, gas in store.groups():
        columns = config.n2_columns if gas == "N2" else config.o2_columns
        n = len(columns)
        previous_end = np.iinfo(np.int64).min
        previous_repeat = None
        for batch in store.batches(tube, gas, CSV_CHUNK_ROWS):
            cooperate()
            if cancelled():
                raise CalculationCancelled()
            start = np.array([r[0] for r in batch], dtype=np.int64)
            end = np.array([r[1] for r in batch], dtype=np.int64)
            files = np.array([r[2] for r in batch], dtype=np.int64)
            q0 = np.array([r[3] for r in batch])
            q1 = np.array([r[4] for r in batch])
            channels = np.frombuffer(b"".join(r[5] for r in batch), dtype="<f8").reshape(-1, 2 * n)
            ordinal = np.array([r[6] for r in batch], dtype=np.int64)
            repeated = ordinal > 0
            if repeated.any():
                indices = np.flatnonzero(repeated)
                keep = np.ones(len(indices), dtype=bool)
                for j, i in enumerate(indices):
                    key = (int(start[i]), int(ordinal[i]))
                    if key == previous_repeat:
                        keep[j] = False
                        issues.append([str(paths[files[i]]), f"{gas} identical repeated-timestamp rows across files counted once", 1])
                    previous_repeat = key
                selected = indices[keep]
                totals.add_repeated(tube, gas, start[selected], q1[selected], channels[selected, n:])
            normal = ~repeated
            if not normal.any():
                continue
            start, end, files, q0, q1, channels = (a[normal] for a in (start, end, files, q0, q1, channels))
            covered = np.maximum.accumulate(end)
            prior_end = np.concatenate(([previous_end], covered[:-1]))
            prior_end = np.maximum(prior_end, previous_end)
            unique_start = np.maximum(start, prior_end)
            previous_end = max(previous_end, int(covered[-1]))
            ids, counts = np.unique(files[unique_start > start], return_counts=True)
            for file_id, count in zip(ids, counts):
                issues.append([str(paths[file_id]), f"{gas} duplicate or overlapping intervals counted once (earliest start, then file path)", count])
            totals.add(tube, gas, start, end, q0, q1, channels, unique_start)
    return totals


@dataclass
class _ComponentRunner:
    """Process ordered groups while retaining progress across cache hits and retries."""

    selection: LogSelection
    progress: Progress
    cancelled: Cancelled
    cooperate: Callable[[], None]
    temp_parent: Path | None
    completed: int = 0

    def process_file(self, store, index: int, records: list, issues: IssueCounts) -> None:
        config = self.selection.config
        path = self.selection.candidates[index]
        tube = tube_from_path(path)
        if tube is None:
            issues.append([str(path), "File excluded because the tube could not be identified from the file or folder name", 1])
            return
        try:
            known = self.selection.bounds[index]
            expected = (known[0] - FILENAME_EARLY_NS, known[1]) if config.filename_period else None
            record, file_issues = stage_flow_file(
                store, path, index, tube, config, self.cancelled, self.cooperate, expected_bounds=expected)
            if not config.filename_period and known is not None:
                lo, hi = pd.Timestamp(record[3]), pd.Timestamp(record[4])
                if pd.notna(lo) and (lo.value < known[0] or hi.value > known[1]):
                    raise SourceChanged("The log's recording period changed during calculation. Run the calculation again.")
            issues.extend(file_issues)
            records.append(record)
        except (ValueError, OSError, pd.errors.ParserError) as exc:
            issues.append([str(path), f"File excluded: {exc}", 1])

    def integrate(self, component: list[int]) -> tuple[IntervalTotals, list, list, str]:
        """Try streaming a single independent file. Resolve competing intervals on disk."""
        records, issues = [], IssueCounts()
        candidates = self.selection.candidates
        config = self.selection.config
        if len(component) == 1:
            index = component[0]
            self.progress(self.completed, len(candidates), f"Integrating flow · {candidates[index].name}")
            direct = DirectIntervalStore(config)
            try:
                self.process_file(direct, index, records, issues)
            except NeedsDiskOrdering:
                pass  # File staging is atomic; no partial totals or records survive.
            else:
                self.completed += 1
                return direct.totals, records, list(issues), "direct"

        with DiskIntervalStore(self.cancelled, temp_parent=self.temp_parent) as store:
            for index in component:
                self.progress(self.completed, len(candidates), f"Integrating flow · {candidates[index].name}")
                self.process_file(store, index, records, issues)
                self.completed += 1
            self.progress(self.completed, len(candidates), "Resolving overlaps and calculating monthly totals")
            totals = integrate_intervals(store, config, issues, candidates, self.cancelled, self.cooperate)
        return totals, records, list(issues), "disk"

    def calculate(self, component: list[int], cache: ComponentCache, query: str,
                  initial_stamps: dict | None) -> tuple[IntervalTotals, list, list, str]:
        if self.cancelled():
            raise CalculationCancelled()
        if cache.path is None:
            return self.integrate(component)
        paths = [self.selection.candidates[i] for i in component]
        key, fingerprint, cached = cache.lookup(query, paths, initial_stamps)
        if cached is not None:
            totals = IntervalTotals(self.selection.config)
            totals.values = {(tube, gas, month): np.asarray(values, dtype=float)
                             for tube, gas, month, values in cached["totals"]}
            self.completed += len(component)
            self.progress(self.completed, len(self.selection.candidates), "Reusing subtotals for unchanged files")
            return totals, cached["records"], cached["issues"], "reused"

        totals, records, issues, mode = self.integrate(component)
        if fingerprint is not None and source_fingerprint(paths) == fingerprint:
            cache.queue(key, fingerprint, {
                "totals": [[*group_key, values.tolist()] for group_key, values in totals.values.items()],
                "records": records, "issues": issues})
        return totals, records, issues, mode

    def run(self, period_cache: Path | None, key: str,
            initial_stamps: dict | None) -> tuple[pd.DataFrame, pd.DataFrame, list, Counter]:
        """Preserve component order, including direct and cached subtotals."""
        selection = self.selection
        totals = IntervalTotals(selection.config)
        records, processing = [], Counter()
        cache = ComponentCache(period_cache)
        try:
            # Canonical shifts stay separate despite touching HMI timestamps or
            # one-second boundary skew. Copies of one window still overlap.
            for component in overlap_components(selection.candidates, selection.bounds):
                partial, rows, issues, mode = self.calculate(component, cache, key, initial_stamps)
                totals.merge(partial)
                records.extend(rows)
                selection.identities.update(row[1] for row in rows)
                selection.issues.extend(issues)
                processing[mode] += len(component)
            count = len(selection.candidates)
            self.progress(count, count, "Calculating monthly totals")
            if self.cancelled():
                raise CalculationCancelled()
            integrated, channels = totals.frames()
        except sqlite3.OperationalError:
            if self.cancelled():
                raise CalculationCancelled() from None
            raise
        finally:
            cache.close()
        return integrated, channels, records, processing


def calculate_monthly_usage(root: str | Path, config: GasUsageConfig,
                            progress: Progress = lambda done, total, name: None,
                            cancelled: Cancelled = lambda: False, *, period_cache: Path | None = None,
                            cooperate: Callable[[], None] = lambda: None,
                            temp_parent: Path | None = None) -> GasUsageResult:
    """Reuse verified results before inspecting legacy CSVs or integrating selected flows."""
    config.validate()
    root = Path(root)
    if not root.is_dir():
        raise ValueError("The process log folder does not exist.")
    paths = discover_csv(root, cancelled)
    if cancelled():
        raise CalculationCancelled()
    selection = LogSelection(config, paths)
    if config.filename_period:
        selection.select_filenames(progress, cancelled)

    initial_stamps = None
    if config.filename_period and period_cache is not None:
        initial_stamps = {}
        for path in selection.candidates:
            if cancelled():
                raise CalculationCancelled()
            initial_stamps[path] = source_stamp(path)

    def current_fingerprint(stamps=None):
        if period_cache is None:
            return None
        if config.filename_period:
            return selection_fingerprint(selection.candidates, selection.identities,
                                         selection.rejected_names, stamps=stamps)
        return source_fingerprint(paths)

    key = query_key(root, config)
    fingerprint = current_fingerprint(initial_stamps)
    cached = load_result(period_cache, key, fingerprint)
    if cached is not None:
        if cancelled():
            raise CalculationCancelled()
        result = restore_result(cached, selection)
        progress(len(paths), len(paths), "Reusing results for unchanged logs")
        return result

    if not config.filename_period:
        with closing(LogPeriodIndex(period_cache)) as index:
            selection.select_legacy(
                lambda path: index.bounds(path, config.time_column, cancelled, cooperate), progress, cancelled,
            )
    runner = _ComponentRunner(selection, progress, cancelled, cooperate, temp_parent)
    integrated, channels, records, processing = runner.run(period_cache, key, initial_stamps)
    result = build_result(root, selection, integrated, channels, records, processing, CSV_CHUNK_ROWS)
    if fingerprint is not None and current_fingerprint() == fingerprint:
        save_result(period_cache, key, fingerprint, result)
    return result
