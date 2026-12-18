"""Plot samples and alarm selection with the local wall clock used by Qt."""

from pathlib import Path

import pandas as pd

from process_logs.csv_data import normalize_columns


def alarm_date(df: pd.DataFrame | None, is_datetime: bool) -> str | None:
    if df is None or "_x" not in df.columns:
        return None
    if not is_datetime:
        return None
    x_valid = df["_x"].dropna()
    if x_valid.empty:
        return None
    d = pd.Timestamp(x_valid.min()).date()
    return f"{d.year % 100:02d}{d.month:02d}{d.day:02d}"

def target_tube(df: pd.DataFrame | None) -> str | None:
    if df is None:
        return None
    tube_col = None
    if "TubeID" in df.columns:
        tube_col = "TubeID"
    elif "Tube ID" in df.columns:
        tube_col = "Tube ID"
    else:
        return None
    s = pd.to_numeric(df[tube_col], errors="coerce").dropna()
    if s.empty:
        return None
    tube_id = int(s.iloc[0])
    suffix = abs(tube_id) % 10
    return f"TUBE{suffix:02d}"

def load_alarm_events(alarm_dir: Path, df: pd.DataFrame, is_datetime: bool) -> pd.DataFrame | None:
    yyMMdd = alarm_date(df, is_datetime)
    if yyMMdd is None:
        return None
    alarm_path = alarm_dir / f"Alarm_{yyMMdd}.csv"
    if not alarm_path.exists():
        return None

    try:
        adf = pd.read_csv(alarm_path)
        if adf.empty:
            return None
    except Exception:
        return None

    adf = normalize_columns(adf)
    required = {"Time", "UnitID", "Set", "Text"}
    if not required.issubset(set(adf.columns)):
        return None

    adf["_t"] = pd.to_datetime(adf["Time"], errors="coerce")
    adf = adf.dropna(subset=["_t"])

    tube = target_tube(df)
    unit_s = adf["UnitID"].astype(str).str.strip()
    set_s = adf["Set"].astype(str).str.strip()

    unit_ok = (unit_s == "Main")
    if tube:
        unit_ok = unit_ok | (unit_s == tube)
    set_ok = (set_s == "Set")

    filtered = adf.loc[unit_ok & set_ok, ["_t", "Text"]].copy()
    if filtered.empty:
        return None
    filtered["Text"] = filtered["Text"].astype(str).fillna("")
    filtered = filtered.sort_values("_t")
    return filtered


def alarm_details(events: pd.DataFrame, step_at) -> dict[int, list[tuple[str, str, str, str]]]:
    """One marker per local millisecond. Resolve the step at the first event."""
    grouped = {}
    for t, text in zip(events["_t"].tolist(), events["Text"].tolist()):
        ts = pd.Timestamp(t)
        ms = int(ts.to_pydatetime().timestamp() * 1000)
        if ms not in grouped:
            grouped[ms] = ts, []
        grouped[ms][1].append("" if text is None else str(text).strip())

    details = {}
    for ms in sorted(grouped):
        ts, texts = grouped[ms]
        number, name = step_at(ts)
        stamp = ts.strftime("%Y-%m-%d %H:%M:%S")
        details[ms] = [(stamp, text, number or "", name or "") for text in texts]
    return details


def plot_frame(df: pd.DataFrame, in_range: pd.Series, columns: set[str],
               is_datetime: bool) -> pd.DataFrame:
    """Convert the visible rows once for all panels without altering the source."""
    selected = [c for c in columns if c in df.columns]
    frame = df.loc[in_range, selected].copy()
    for column in selected:
        if column != "_x":
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if is_datetime:
        frame["_x"] = [int(t.timestamp() * 1000) for t in frame["_x"].array.to_pydatetime()]
    return frame


def finite_samples(frame: pd.DataFrame, column: str) -> pd.Series:
    """Each sensor keeps its own mask, so missing peers cannot discard peaks."""
    samples = frame[column].dropna()
    return samples.loc[~samples.isin([float("inf"), float("-inf")])]
