"""Assemble Gas Usage results and export them without accessing source CSVs."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from gas_usage_sources import LogSelection

VOLUME_COLUMNS = ["N2 (ft³)", "O2 (ft³)", "N2+O2 (ft³)"]
HOUR_COLUMNS = ["N2 recorded (h)", "O2 recorded (h)"]
ISSUE_COLUMNS = ["File", "Issue", "Count"]


@dataclass
class GasUsageResult:
    tubes: pd.DataFrame
    monthly: pd.DataFrame
    issues: pd.DataFrame
    files: pd.DataFrame
    settings: pd.DataFrame
    channels: pd.DataFrame


def summarize_usage(integrated, identities, config):
    months = config.months.astype(str)
    index = pd.MultiIndex.from_tuples(
        [(month, tube) for month in months for tube in sorted(identities)],
        names=["Month", "Tube"])
    tubes = pd.DataFrame(index=index)
    for gas in ("N2", "O2"):
        subset = integrated[integrated["Gas"] == gas].set_index(["Month", "Tube"])
        tubes[f"{gas} (ft³)"] = subset["Volume"]
        tubes[f"{gas} recorded (h)"] = subset["Hours"]
    tubes["N2+O2 (ft³)"] = tubes["N2 (ft³)"] + tubes["O2 (ft³)"]
    tubes["Status"] = np.where(tubes[VOLUME_COLUMNS[:2]].isna().all(axis=1), "No data",
                              np.where(tubes[VOLUME_COLUMNS[:2]].isna().any(axis=1), "Partial coverage", "Recorded intervals"))
    tubes = tubes.reset_index()
    monthly = tubes.groupby(["Month"], as_index=False)[VOLUME_COLUMNS[:2] + HOUR_COLUMNS].sum(min_count=1)
    monthly["N2+O2 (ft³)"] = monthly["N2 (ft³)"] + monthly["O2 (ft³)"]
    statuses = tubes.groupby("Month")["Status"].agg(
        lambda values: "No data" if (values == "No data").all() else
        ("Partial coverage" if (values != "Recorded intervals").any() else "Recorded intervals"))
    monthly["Status"] = [statuses.loc[m] for m in monthly["Month"]]
    return (tubes[["Month", "Tube", *VOLUME_COLUMNS, *HOUR_COLUMNS, "Status"]],
            monthly[["Month", *VOLUME_COLUMNS, *HOUR_COLUMNS, "Status"]])


def inventory_settings(selection: LogSelection) -> dict[str, int]:
    """Keep the released row order for the Settings worksheet."""
    scanned = len(selection.paths)
    selected = len(selection.candidates)
    rejected = len(selection.rejected_names)
    return {
        "Scanned files": scanned,
        "Candidate files": selected,
        "Prior boundary files": selection.prior_boundary_files,
        "Next boundary files": selection.next_boundary_files,
        "Skipped outside period": scanned - selected - rejected,
        "Rejected filename format": rejected,
    }


def restore_result(cached: dict[str, pd.DataFrame], selection: LogSelection) -> GasUsageResult:
    """Unselected months can change scan counts without affecting the cached result."""
    result = GasUsageResult(**cached)
    settings = result.settings
    settings.loc[settings["Setting"] == "Result cache", "Value"] = "Reused (source metadata unchanged)"
    if selection.config.filename_period:
        for setting, value in inventory_settings(selection).items():
            if setting != "Candidate files":
                settings.loc[settings["Setting"] == setting, "Value"] = value
    return result


def build_result(root: Path, selection: LogSelection, integrated: pd.DataFrame, channels: pd.DataFrame,
                 records: list, processing: Counter, chunk_rows: int) -> GasUsageResult:
    config = selection.config
    start, stop = config.date_bounds
    tubes, monthly = summarize_usage(integrated, selection.identities, config)
    settings = pd.DataFrame([
        ["Root", str(root.resolve())], ["Months", f"{config.months[0]} ~ {config.months[-1]}"],
        ["Date range", f"{start.date()} ~ {(stop - pd.Timedelta(days=1)).date()}"],
        ["File selection", "Filename TUBE##_YYMMDD_0/8/16; selected dates plus adjacent midnight boundary shifts; clip by actual time"
         if config.filename_period else "Legacy mode: actual timestamp bounds intersect query"],
        *inventory_settings(selection).items(),
        ["Processing", f"Streaming {chunk_rows} rows per batch; isolated ordered files integrate directly; disk ordering only for overlaps"],
        ["Direct streaming files", processing["direct"]], ["Disk ordering files", processing["disk"]],
        ["Reused files", processing["reused"]],
        ["Result cache", "Fresh calculation"],
        ["Time", config.time_column], ["N2 sccm columns", ", ".join(config.n2_columns)],
        ["O2 sccm columns", ", ".join(config.o2_columns)],
        ["Maximum gap (s)", "Unlimited" if config.max_gap_seconds is None else config.max_gap_seconds],
        ["Formula", "(sum((q0+q1)/2 * effective_seconds/60) + sum(repeated_row_rate/60)) / 28316.846592"],
        ["Short timestamp gaps", "0 ≤ elapsed < 3 s counts as 1 s; 3 s or more uses elapsed time. Actual timestamps govern calendar clipping."],
        ["Repeated timestamps", "Each additional same-time row contributes one second at its own rate, in its timestamp month"],
        ["Gap limit precedence", "The optional maximum gap applies to positive raw elapsed time before short-gap weighting; same-time samples remain included."],
        ["Excluded rows", "Remove backwards rows; filename mode permits up to 1 second early, otherwise excludes rows outside the named 8-hour window"],
        ["Volume basis", "ft³ at the same standard conditions as the source sccm; no T/P correction"],
        ["Scope", "Recorded process intervals only; excludes unlogged idle/purge usage and final-sample extrapolation"],
        ["Overlap", "Canonical shifts are independent. Legacy/same-window overlaps count once per Tube/gas, earliest start then file path; uncovered tails retained."],
        ["Missing", "Blank is unavailable, not zero. Monthly totals sum available Tube values."],
        ["Recorded hours", "Monthly hours are summed Tube-hours, not elapsed calendar hours"],
    ], columns=["Setting", "Value"])
    return GasUsageResult(
        tubes, monthly, pd.DataFrame(list(selection.issues), columns=ISSUE_COLUMNS),
        pd.DataFrame(records, columns=["File", "Tube", "Rows", "First", "Last"]),
        settings, channels,
    )


def select_usage_month(result, month):
    """Slice volumes for export; keep original file diagnostics and their scan scope."""
    settings = result.settings.copy()
    settings.loc[settings["Setting"] == "Months", "Value"] = f"{month} ~ {month}"
    dates = settings["Setting"] == "Date range"
    start, end = settings.loc[dates, "Value"].iloc[0].split(" ~ ")
    period = pd.Period(month, "M")
    first = max(start, str(period.start_time.date()))
    last = min(end, str(period.end_time.date()))
    settings.loc[dates, "Value"] = f"{first} ~ {last}"
    settings.loc[len(settings)] = ["Review scan scope", f"{start} ~ {end}"]
    return GasUsageResult(
        result.tubes[result.tubes["Month"] == month].copy(),
        result.monthly[result.monthly["Month"] == month].copy(),
        result.issues.copy(), result.files.copy(), settings,
        result.channels[result.channels["Month"] == month].copy())


def export_gas_usage(result, path):
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, frame in (("Monthly totals", result.monthly), ("Tube monthly", result.tubes),
                            ("Channel monthly", result.channels),
                            ("Review", result.issues), ("Files", result.files), ("Settings", result.settings)):
            frame.to_excel(writer, sheet_name=name, index=False)
            sheet = writer.sheets[name]
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column in sheet.columns:
                letter = column[0].column_letter
                sheet.column_dimensions[letter].width = min(64, max(15, len(str(column[0].value)) + 3))
                for cell in column[1:]:
                    if isinstance(cell.value, float):
                        cell.number_format = "0.000000"
                    elif isinstance(cell.value, str):
                        cell.data_type = "s"
