"""Read process CSVs and prepare their plotting coordinates independently of Qt."""

import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = (
        df.columns.astype(str)
        .str.replace("\ufeff", "", regex=False)
        .str.replace("\xa0", " ", regex=False)
        .str.strip()
    )
    return df

def read_csv_with_fallback(path: str | Path, **kwargs) -> tuple[pd.DataFrame, str]:
    """
    CSV를 여러 인코딩으로 순차 시도해서 읽는다.
    return:
        df, used_encoding
    """
    encodings = ["utf-8", "utf-8-sig", "cp949", "euc-kr"]

    errors_log = []
    path = Path(path)

    for enc in encodings:
        try:
            df = pd.read_csv(path, encoding=enc, low_memory=False, **kwargs)
            return df, enc
        except UnicodeDecodeError as e:
            errors_log.append(f"{enc}: UnicodeDecodeError: {e}")
        except Exception as e:
            errors_log.append(f"{enc}: {type(e).__name__}: {e}")

    raise ValueError(
        f"CSV encoding detection failed for file:\n{path}\n\n"
        + "\n".join(errors_log)
    )


def load_frame(path: Path) -> pd.DataFrame:
    df, _ = read_csv_with_fallback(path)
    if df.empty:
        raise ValueError("CSV file is empty")
    df = normalize_columns(df)
    if df.columns.has_duplicates:
        raise ValueError("Column names are duplicated after normalization.")
    return df


def _match_column(df: pd.DataFrame, candidates: tuple[str, ...]) -> str | None:
    cols = list(df.columns)
    lower_map = {c: str(c).strip().lower() for c in cols}
    for c in cols:
        if lower_map[c] in candidates:
            return c

    norm_map = {c: re.sub(r"[^a-z0-9]", "", lower_map[c]) for c in cols}
    cand_norm = [re.sub(r"[^a-z0-9]", "", s) for s in candidates]

    for c in cols:
        for cn in cand_norm:
            if cn and cn == norm_map[c]:
                return c

    for c in cols:
        v = norm_map[c]
        for cn in cand_norm:
            if cn and cn in v:
                return c

    return None


def step_number_column(df: pd.DataFrame) -> str | None:
    return _match_column(df, (
        "step no", "stepno", "step number", "stepnumber", "step_no", "step-no", "step",
    ))


def step_name_column(df: pd.DataFrame) -> str | None:
    return _match_column(df, (
        "step name", "stepname", "step desc", "stepdesc", "step description",
        "recipe step name", "recipestepname",
    ))


@dataclass(frozen=True)
class TimeAxis:
    column: str
    is_datetime: bool
    min_zoom_span: float
    step_times: pd.Series | None = None
    minimum: float | None = None
    maximum: float | None = None


def prepare_axis(df: pd.DataFrame, index_steps: bool) -> TimeAxis:
    """Add _x in file order. Only the step lookup index is stably sorted.

    Keep the historical truncated 80% threshold and pandas numeric date inference.
    Qt uses milliseconds. A numeric axis needs two positive median sample gaps.
    """
    column = df.columns[0]
    raw = df[column]
    dates = pd.to_datetime(raw, errors="coerce")
    valid = int(dates.notna().sum())
    if valid > 0 and valid >= int(len(raw) * 0.8):
        df["_x"] = dates
        times = dates.dropna().sort_values(kind="stable") if index_steps else None
        return TimeAxis(column, True, 2000.0, times)

    numbers = pd.to_numeric(raw, errors="coerce")
    if numbers.notna().sum() == 0:
        df["_x"] = range(len(df))
        column = "(index)"
    else:
        df["_x"] = numbers

    values = pd.to_numeric(df["_x"], errors="coerce").dropna().sort_values()
    step = 0.0
    if len(values) >= 3:
        gaps = values.diff().dropna()
        positive = gaps[gaps > 0]
        if not positive.empty:
            step = float(positive.median())
    return TimeAxis(column, False, step * 2.0 if step > 0 else 0.0,
                    minimum=float(values.min()), maximum=float(values.max()))


def numeric_columns(df: pd.DataFrame, columns) -> list[str]:
    return [c for c in columns if pd.to_numeric(df[c], errors="coerce").notna().any()]


def step_at(df: pd.DataFrame, times: pd.Series | None, t: pd.Timestamp,
            number: str | None, name: str | None) -> tuple[str | None, str | None]:
    """Right insertion selects the last sample on a repeated timestamp."""
    if times is None:
        return None, None
    pos = times.searchsorted(t, side="right") - 1
    if pos < 0:
        return None, None
    row = times.index[pos]

    def value(column):
        if column:
            sample = df.at[row, column]
            if pd.notna(sample):
                return str(sample)
        return None

    return value(number), value(name)
