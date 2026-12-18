"""Run history discovery, daily summaries and workbook format."""

import re
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import pandas as pd

from boat_history import parse_history_log_filename
from process_logs import csv_data


@dataclass(frozen=True)
class HistoryLogMeta:
    path: Path
    tube: str
    recipe_from_filename: str
    recipe_name: str
    job_id: str
    date_str: str
    time_str: str
    dt: pd.Timestamp | None
    is_abort: bool


def extract_history_meta_from_first_row(p: Path) -> dict[str, object]:
    """
    history log CSV 첫 행에서
    'Job ID' ~ 'Recipe Name' 사이(양 끝 포함)의 모든 열을 추출한다.
    """
    try:
        df, _ = csv_data.read_csv_with_fallback(p, nrows=1)
        if df.empty:
            return {}
    except Exception:
        return {}

    df = csv_data.normalize_columns(df)
    cols = list(df.columns)

    norm_map = {c: re.sub(r"[^a-z0-9]", "", str(c).strip().lower()) for c in cols}

    job_idx = None
    recipe_idx = None

    for i, c in enumerate(cols):
        norm = norm_map[c]
        if job_idx is None and norm in ("jobid", "job"):
            job_idx = i
        if recipe_idx is None and norm in ("recipename", "recipe"):
            recipe_idx = i

    if job_idx is None or recipe_idx is None:
        return {}

    if job_idx > recipe_idx:
        job_idx, recipe_idx = recipe_idx, job_idx

    first = df.iloc[0]
    out = {}

    for c in cols[job_idx:recipe_idx + 1]:
        v = first[c]
        if pd.isna(v):
            out[c] = ""
        else:
            out[c] = str(v).strip()

    return out

def scan_history_logs(
    history_dir: Path,
    start_date: pd.Timestamp | None = None,
    end_date: pd.Timestamp | None = None,
    *,
    cancelled: Event | None = None,
) -> pd.DataFrame:
    """
    history_dir 하위 로그를 읽어서 raw/history DataFrame 생성.
    - tube: 상위 폴더명
    - recipe_from_filename: 파일명에서 파싱
    - recipe_name: 파일 내부 첫 행의 'Recipe Name'
    - job_id: 파일 내부 첫 행의 'Job ID'
    - is_abort: 파일명 끝 _AB 여부

    start_date / end_date 가 주어지면
    파일명 날짜(date_str) 기준으로 해당 기간만 스캔한다.
    """
    rows = []

    if not history_dir.exists():
        return pd.DataFrame()

    start_key = pd.Timestamp(start_date).strftime("%Y%m%d") if start_date is not None else None
    end_key = pd.Timestamp(end_date).strftime("%Y%m%d") if end_date is not None else None

    for p in history_dir.rglob("*.csv"):
        if cancelled is not None and cancelled.is_set():
            return pd.DataFrame()
        parsed = parse_history_log_filename(p)
        if parsed is None:
            continue

        recipe_from_filename, date_str, time_str, is_abort = parsed
        tube = p.parent.name.strip()

        if start_key is not None and date_str < start_key:
            continue
        if end_key is not None and date_str > end_key:
            continue

        dt = None
        try:
            fmt = "%Y%m%d%H%M" if len(time_str) == 4 else "%Y%m%d%H%M%S"
            dt = pd.to_datetime(date_str + time_str, format=fmt, errors="coerce")
            if pd.isna(dt):
                dt = None
        except Exception:
            dt = None

        meta_cols = extract_history_meta_from_first_row(p)

        job_id = str(meta_cols.get("Job ID", meta_cols.get("JOB ID", meta_cols.get("job_id", "")))).strip()
        recipe_name = str(
            meta_cols.get(
                "Recipe Name",
                meta_cols.get("RECIPE NAME", meta_cols.get("recipe_name", recipe_from_filename))
            )
        ).strip() or recipe_from_filename

        row = {
            "path": str(p),
            "tube": tube,
            "recipe": recipe_name,
            "recipe_from_filename": recipe_from_filename,
            "job_id": job_id,
            "date": date_str,
            "time": time_str,
            "dt": dt,
            "is_abort": bool(is_abort),
            "abort_flag": 1 if is_abort else 0,
        }
        for column, value in meta_cols.items():
            row.setdefault(column, value)
        rows.append(row)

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


def pie_data(df: pd.DataFrame, mode: str) -> tuple[str, dict[str, int]]:
    """
    선택 기간 전체 run을 집계해서 pie chart용 데이터 생성.
    return:
        title_mode: "Total" / "tube" / "recipe" / 기타 group 컬럼명
        counts: {"TUBE01": 12, "TUBE02": 8, ...}
    """
    if df.empty:
        return "Total", {}


    if mode == "Total":
        gcol = "tube" if "tube" in df.columns else None
        if gcol is None:
            return "Total", {"Total Runs": int(len(df))}
        vc = df[gcol].astype(str).str.strip().replace("", "(blank)").value_counts()
        return "tube", {str(k): int(v) for k, v in vc.items()}

    gcol = mode
    if gcol not in df.columns:
        return mode, {}

    s = df[gcol].astype(str).fillna("").str.strip()
    s = s.replace("", "(blank)")
    vc = s.value_counts(dropna=False)

    return mode, {str(k): int(v) for k, v in vc.items()}


def daily_pivot(df: pd.DataFrame, mode: str, sort_mode: str) -> tuple[list[str], list[str], dict[str, list[int]]]:
    df = df.copy()
    df["date_label"] = df["date_dt"].dt.strftime("%Y-%m-%d")
    if mode == "Total":
        grp = df.groupby("date_label").size().reset_index(name="cnt")
        if sort_mode == "Count desc":
            grp = grp.sort_values(["cnt", "date_label"], ascending=[False, True])

        dates = grp["date_label"].tolist()
        data = {"Total": grp["cnt"].astype(int).tolist()}
        return dates, ["Total"], data

    gcol = mode
    if gcol not in df.columns:
        return [], [], {}

    df[gcol] = df[gcol].astype(str).fillna("").str.strip()
    df.loc[df[gcol] == "", gcol] = "(blank)"

    pivot = (
        df.pivot_table(
            index="date_label",
            columns=gcol,
            values="path",
            aggfunc="count",
            fill_value=0
        )
        .sort_index()
    )

    if pivot.empty:
        return [], [], {}

    if sort_mode == "Count desc":
        col_order = pivot.sum(axis=0).sort_values(ascending=False).index.tolist()
        pivot = pivot[col_order]

    dates = pivot.index.tolist()
    groups = list(pivot.columns.astype(str))
    data = {g: pivot[g].astype(int).tolist() for g in groups}
    return dates, groups, data


def collapse_recipe_top4(counts: dict[str, int]) -> dict[str, int]:
    """
    recipe 기준일 때만 상위 4개를 남기고 나머지는 Others로 합친다.
    """
    items = sorted(counts.items(), key=lambda x: x[1], reverse=True)

    if len(items) <= 4:
        return dict(items)

    top4 = items[:4]
    rest = items[4:]

    out = dict(top4)
    other_sum = sum(v for _, v in rest)
    if other_sum > 0:
        out["Others"] = other_sum

    return out


def export_tables(dfh: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Aggregate a snapshot. Keep the original raw column ordering and abort counts."""
    df = dfh.copy()
    df["date_label"] = df["date_dt"].dt.strftime("%Y-%m-%d")
    total = (df.groupby("date_label")
             .agg(runs=("path", "count"), abort_runs=("abort_flag", "sum"))
             .reset_index().sort_values("date_label"))

    def pivot(group, value, operation):
        return df.pivot_table(index="date_label", columns=group, values=value,
                              aggfunc=operation, fill_value=0).reset_index()

    return {
        "raw_files": df,
        "daily_total": total,
        "daily_by_tube": pivot("tube", "path", "count"),
        "daily_by_recipe": pivot("recipe", "path", "count"),
        "abort_by_tube": pivot("tube", "abort_flag", "sum"),
        "abort_by_recipe": pivot("recipe", "abort_flag", "sum"),
    }


def write_excel(tables: dict[str, pd.DataFrame], save_path: str | Path) -> None:
    with pd.ExcelWriter(save_path, engine="openpyxl") as writer:
        df = tables["raw_files"]
        base_front = ["path", "tube", "recipe", "recipe_from_filename"]
        base_back = ["job_id", "date", "time", "dt", "is_abort", "abort_flag"]

        meta_dynamic = [
            c for c in df.columns
            if c not in (base_front + base_back + ["date_label", "date_dt"])
        ]

        out_cols = base_front + meta_dynamic + base_back

        for c in out_cols:
            if c not in df.columns:
                df[c] = ""
        for sheet, data in tables.items():
            if sheet == "raw_files":
                data = data[out_cols]
            data.to_excel(writer, index=False, sheet_name=sheet)


class HistoryCache:
    """The all-dates export reuses a directory snapshot until settings reload."""

    def __init__(self):
        self.directory: Path | None = None
        self.frame: pd.DataFrame | None = None

    def get(self, directory: Path | None, force: bool = False) -> pd.DataFrame:
        if directory is None:
            return pd.DataFrame()
        if force or self.frame is None or self.directory != directory:
            self.frame = scan_history_logs(directory)
            self.directory = directory
        return self.frame
