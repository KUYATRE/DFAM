"""Comparison rules for numeric intersections, step filters and elapsed or index coordinates."""

from pathlib import Path

import pandas as pd

from process_logs.csv_data import (
    normalize_columns,
    numeric_columns,
    read_csv_with_fallback,
    step_name_column,
    step_number_column,
)


def short_label(filename: str) -> str:
    stem = Path(filename).stem
    parts = stem.split("_")
    if len(parts) >= 5:
        parts = parts[:-2]
    return "_".join(parts) if parts else stem


def filter_step(df: pd.DataFrame, step_col: str, step_txt: str) -> pd.DataFrame:
    if not step_txt:
        return df

    s = df[step_col]
    try:
        target = int(step_txt)
        sn = pd.to_numeric(s, errors="coerce")
        m = sn.notna() & (sn.astype("int64") == target)
        return df.loc[m].copy()
    except Exception:
        m = s.astype(str).str.strip() == step_txt
        return df.loc[m].copy()


def common_numeric_columns(paths: list[Path]) -> list[str]:
    common: set[str] | None = None
    for p in paths:
        try:
            df, _ = read_csv_with_fallback(p, nrows=200)
            df = normalize_columns(df)
        except Exception:
            continue

        cols = numeric_columns(df, df.columns[1:])

        if common is None:
            common = set(cols)
        else:
            common &= set(cols)

    return sorted(common) if common else []


def _selected_rows(p: Path, step_txt: str, step_names: set[str]) -> pd.DataFrame | None:
    try:
        df, _ = read_csv_with_fallback(p)
        if df.empty:
            return None
        df = normalize_columns(df)
    except Exception:
        return None

    step_col = step_number_column(df)
    step_name_col = step_name_column(df)

    if step_txt:
        if not step_col or step_col not in df.columns:
            return None
        df = filter_step(df, step_col, step_txt)
        if df.empty:
            return None

        if step_name_col and step_name_col in df.columns:
            sn_series = df[step_name_col].astype(str).str.strip()
            sn_series = sn_series[
                sn_series.notna() & (sn_series != "") & (sn_series.str.lower() != "nan")
            ]
            if not sn_series.empty:
                step_names.add(sn_series.iloc[0])
    return df


def _coordinates(df: pd.DataFrame, x_mode: str):
    x_raw = df[df.columns[0]]
    x_dt = pd.to_datetime(x_raw, errors="coerce")
    is_dt = x_dt.notna().sum() >= int(len(x_raw) * 0.8)

    if "Elapsed" in x_mode:
        if not is_dt:
            return None
        tmp = df.copy()
        tmp["_xdt"] = x_dt
        tmp = tmp.dropna(subset=["_xdt"])
        if tmp.empty:
            return None
        tmp = tmp.sort_values("_xdt").reset_index(drop=True)

        t0 = tmp["_xdt"].iloc[0]
        x_vals = (tmp["_xdt"] - t0).dt.total_seconds().astype("float64")
        df_use = tmp
    else:
        df_use = df.copy()
        if is_dt:
            df_use["_xdt"] = x_dt
            df_use = df_use.sort_values("_xdt").reset_index(drop=True)
        else:
            df_use = df_use.reset_index(drop=True)
        x_vals = pd.Series(range(len(df_use)), dtype="float64")

    return df_use, x_vals


def comparison_series(paths: list[Path], x_mode: str, y_cols: list[str], step_txt: str,
                      step_names: set[str]):
    """Yield one curve at a time. Step names include runs without usable sensors."""
    for p in paths:
        df = _selected_rows(p, step_txt, step_names)
        if df is None:
            continue
        points = _coordinates(df, x_mode)
        if points is None:
            continue
        df_use, x_vals = points
        for yc in y_cols:
            if yc not in df_use.columns:
                continue
            y_vals = pd.to_numeric(df_use[yc], errors="coerce")

            m = x_vals.notna() & y_vals.notna()
            if m.sum() == 0:
                continue

            xs = x_vals[m].astype("float64")
            ys = y_vals[m].astype("float64")

            yield p, yc, xs, ys
