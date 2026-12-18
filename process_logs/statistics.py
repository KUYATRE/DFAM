"""Contiguous step calculations, paired reference statistics and their Excel tables."""

import math
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from process_logs import csv_data

SUMMARY_COLUMNS = ["Segment", "Step", "Occurrence", "Step name", "Start", "End",
                   "Duration (s)", "Duration basis", "Samples"]
METRIC_COLUMNS = ["Segment", "Step", "Occurrence", "Sensor", "Valid", "Missing",
                  "Mean", "Min", "Max", "Std dev"]


@dataclass
class StepStatistics:
    summary: pd.DataFrame
    metrics: pd.DataFrame
    notes: list[str]


def _step_label(value):
    if pd.isna(value) or not str(value).strip():
        return "(Unknown)"
    return re.sub(r"^([+-]?\d+)\.0+$", r"\1", str(value).strip())


def calculate_step_statistics(df, time_col, step_col, name_col=None, sensor_cols=None):
    if df.empty:
        raise ValueError("The log contains no data to analyze.")
    if step_col not in df.columns:
        raise ValueError("The log has no step number column.")
    data = df.reset_index(drop=True)
    labels = data[step_col].map(_step_label)
    segments = labels.ne(labels.shift()).cumsum()
    notes = [
        "Statistics cover the full log. Each continuous run of a step counts as a separate occurrence.",
        "Durations follow file order. Each step ends at the first sample of the next step. "
        "The final step ends at its last recorded sample, so its duration may be partial.",
        "Mean and sample standard deviation (n − 1) use finite numeric samples. "
        "Standard deviation is blank for fewer than two valid samples.",
    ]
    times = pd.Series(pd.NaT, index=data.index, dtype="datetime64[ns]")
    if time_col in data.columns:
        raw = data[time_col]
        numeric_time = pd.api.types.is_numeric_dtype(raw) or (
            raw.notna().any() and pd.to_numeric(raw.dropna(), errors="coerce").notna().all()
        )
        if not numeric_time:
            times = pd.to_datetime(raw, errors="coerce", format="mixed")
    if times.isna().all():
        notes.append("Durations are blank because the time column has no usable timestamps. Numeric axes have no assumed time unit.")
    elif times.isna().any():
        notes.append(f"Missing or invalid timestamps in {int(times.isna().sum())} records. Durations are blank for affected segments.")
    if (times.diff().dt.total_seconds() < 0).any():
        notes.append("Some timestamps go backward. Durations are blank for affected segments.")
    if labels.eq("(Unknown)").any():
        notes.append("Records with a missing step number appear in segments labeled (Unknown).")

    excluded = {time_col, step_col, name_col, "_x"}
    candidates = data.columns if sensor_cols is None else sensor_cols
    numeric = {}
    for col in dict.fromkeys(candidates):
        if col in excluded or col not in data.columns:
            continue
        values = pd.to_numeric(data[col], errors="coerce").replace([float("inf"), -float("inf")], float("nan"))
        # Explicitly selected sensors remain visible even if all samples are missing.
        if values.notna().any() or sensor_cols is not None or pd.api.types.is_numeric_dtype(data[col]):
            numeric[col] = values

    summaries, metrics, occurrences = [], [], {}
    for segment, group in data.groupby(segments, sort=False):
        first, last = int(group.index[0]), int(group.index[-1])
        step = labels.iloc[first]
        occurrences[step] = occurrences.get(step, 0) + 1
        occurrence = occurrences[step]
        has_next = last + 1 < len(data)
        end_index = last + 1 if has_next else last
        interval = times.iloc[first:end_index + 1]
        start, end = times.iloc[first], times.iloc[end_index]
        valid_time = interval.notna().all() and not (interval.diff().dt.total_seconds() < 0).any()
        duration = (end - start).total_seconds() if valid_time else float("nan")
        basis = ("Next step start" if has_next else "Last sample (partial)") if valid_time else "Time unavailable"
        names = [] if name_col not in data.columns else [str(v).strip() for v in group[name_col].dropna() if str(v).strip()]
        summaries.append([int(segment), step, occurrence, " / ".join(dict.fromkeys(names)),
                          "" if pd.isna(start) else start.isoformat(sep=" "),
                          "" if pd.isna(end) else end.isoformat(sep=" "),
                          duration, basis, len(group)])
        for sensor, values in numeric.items():
            sample = values.iloc[first:last + 1].dropna()
            metrics.append([int(segment), step, occurrence, sensor, len(sample), len(group) - len(sample),
                            sample.mean(), sample.min(), sample.max(), sample.std(ddof=1)])
    return StepStatistics(pd.DataFrame(summaries, columns=SUMMARY_COLUMNS),
                          pd.DataFrame(metrics, columns=METRIC_COLUMNS), notes)


def export_step_statistics(result, path, source):
    metadata = pd.DataFrame({"Notes": [f"Source: {source}", *result.notes]})
    export_statistics_tables(path, (("Steps", result.summary), ("Sensors", result.metrics), ("Notes", metadata)))


def export_statistics_tables(path, tables):
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, frame in tables:
            frame.to_excel(writer, index=False, sheet_name=name)
            sheet = writer.sheets[name]
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for cells in sheet.columns:
                sheet.column_dimensions[cells[0].column_letter].width = min(
                    60, max(12, max(len(str(cell.value or "")) for cell in cells) + 2)
                )
                for cell in cells:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
                    elif isinstance(cell.value, float):
                        cell.number_format = "0.000"


def load_reference(path: Path) -> StepStatistics:
    df, _ = csv_data.read_csv_with_fallback(path)
    df = csv_data.normalize_columns(df)
    if df.empty:
        raise ValueError('The log contains no data to analyze.')
    step_col = csv_data.step_number_column(df)
    name_col = csv_data.step_name_column(df)
    if step_col is None or step_col == name_col:
        raise ValueError('The reference log has no step number column.')
    return calculate_step_statistics(df, df.columns[0], step_col, name_col)



STEP_COLUMNS = ["Pair", "Step", "Occurrence", "Match", "Reference (s)", "Target (s)",
                "Delta (s)", "Delta (%)", "Time comparison", "Reference name", "Target name",
                "Reference samples", "Target samples", "Reference duration basis", "Target duration basis"]
SENSOR_COLUMNS = ["Pair", "Step", "Occurrence", "Sensor", "Match", "Statistic", "Reference", "Target",
                  "Delta", "Delta (%)", "Reference valid", "Target valid", "Reference missing", "Target missing"]
STATISTICS = ["Mean", "Min", "Max", "Std dev"]


@dataclass
class ReferenceComparison:
    steps: pd.DataFrame
    sensors: pd.DataFrame
    notes: list[str]


def _difference(reference, target, allowed=True):
    if not allowed or pd.isna(reference) or pd.isna(target):
        return float("nan"), float("nan")
    delta = float(target) - float(reference)
    if not math.isfinite(delta):
        return float("nan"), float("nan")
    percent = delta / abs(float(reference)) * 100 if reference != 0 else float("nan")
    return delta, percent if math.isfinite(percent) else float("nan")


def compare_step_statistics(reference: StepStatistics, target: StepStatistics):
    def step_map(result, side):
        mapped = {}
        for row in result.summary.to_dict("records"):
            # Missing step numbers cannot establish correspondence between files.
            key = (row["Step"], row["Occurrence"])
            if row["Step"] == "(Unknown)":
                key += (side, row["Segment"])
            mapped[key] = row
        return mapped

    def sensor_map(result):
        mapped = {}
        for row in result.metrics.to_dict("records"):
            mapped.setdefault(row["Segment"], {})[row["Sensor"]] = row
        return mapped

    ref_steps, target_steps = step_map(reference, "reference"), step_map(target, "target")
    ref_sensors, target_sensors = sensor_map(reference), sensor_map(target)
    keys = list(target_steps) + [key for key in ref_steps if key not in target_steps]
    step_rows, sensor_rows = [], []
    for pair, key in enumerate(keys, start=1):
        ref, cur = ref_steps.get(key, {}), target_steps.get(key, {})
        step, occurrence = key[:2]
        matched = bool(ref and cur)
        status = "Matched" if matched else ("Target only" if cur else "Reference only")
        if step == "(Unknown)":
            status += " (unknown step)"
        name_differs = matched and bool(ref["Step name"] and cur["Step name"]) and ref["Step name"] != cur["Step name"]
        if name_differs:
            status = "Step names differ"
        comparable = matched and not name_differs
        ref_time, cur_time = ref.get("Duration (s)", float("nan")), cur.get("Duration (s)", float("nan"))
        time_allowed = comparable
        if not comparable:
            time_status = "Not matched"
        elif pd.isna(ref_time) or pd.isna(cur_time):
            time_status, time_allowed = "Time unavailable", False
        elif ref["Duration basis"] != cur["Duration basis"]:
            time_status, time_allowed = "Duration basis differs", False
        elif ref["Duration basis"] == "Last sample (partial)":
            time_status = "Recorded span only"
        else:
            time_status = "Step duration"
        delta, percent = _difference(ref_time, cur_time, time_allowed)
        step_rows.append([pair, step, occurrence, status, ref_time, cur_time, delta, percent, time_status,
                          ref.get("Step name", ""), cur.get("Step name", ""), ref.get("Samples"), cur.get("Samples"),
                          ref.get("Duration basis", ""), cur.get("Duration basis", "")])
        ref_metrics = ref_sensors.get(ref.get("Segment"), {})
        cur_metrics = target_sensors.get(cur.get("Segment"), {})
        sensors = list(cur_metrics) + [sensor for sensor in ref_metrics if sensor not in cur_metrics]
        for sensor in sensors:
            r, t = ref_metrics.get(sensor, {}), cur_metrics.get(sensor, {})
            sensor_status = status
            if comparable:
                sensor_status = "Matched" if r and t else ("Target only" if t else "Reference only")
            for statistic in STATISTICS:
                rv, tv = r.get(statistic, float("nan")), t.get(statistic, float("nan"))
                metric_status = sensor_status
                if sensor_status == "Matched" and (pd.isna(rv) or pd.isna(tv)):
                    metric_status = "Value unavailable"
                delta, percent = _difference(rv, tv, comparable and bool(r and t))
                sensor_rows.append([pair, step, occurrence, sensor, metric_status, statistic, rv, tv, delta, percent,
                                    r.get("Valid"), t.get("Valid"), r.get("Missing"), t.get("Missing")])
    notes = [
        "The selected log is the reference for comparison. Results do not classify runs as normal or abnormal.",
        "Delta = target − reference. Percent delta = delta / |reference| × 100. Percent delta is blank when the reference is zero.",
        "Steps match by number and occurrence, and sensors by column name. Deltas are blank if the step number is missing or the step names differ.",
        "Steps and sensors found in only one log are marked separately. Missing statistics stay blank.",
        "Duration deltas are blank when the duration bases differ. For final steps, the delta compares recorded durations only.",
        "Sensor deltas compare statistics over each full step. The comparison does not align waveforms by elapsed time or trim steps to equal lengths.",
        "Verify that the recipes and sensor units match. Step numbers and occurrences alone do not establish equivalent process conditions.",
        "[Reference calculation notes]", *reference.notes, "[Target calculation notes]", *target.notes,
    ]
    return ReferenceComparison(pd.DataFrame(step_rows, columns=STEP_COLUMNS),
                               pd.DataFrame(sensor_rows, columns=SENSOR_COLUMNS), notes)


def export_reference_comparison(result, path, reference_path, target_path):
    metadata = pd.DataFrame({"Notes": [f"Reference: {reference_path}", f"Target: {target_path}", *result.notes]})
    export_statistics_tables(path, (("Step comparison", result.steps), ("Sensor comparison", result.sensors),
                                   ("Notes", metadata)))
