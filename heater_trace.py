"""Shared heater trace and executed Step accessors."""

from dataclasses import dataclass

import numpy as np
import pandas as pd


def vector(frame, spec, role):
    col = spec.get(role)
    if col not in frame:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[col], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def first_value(frame, fields, key):
    if key not in fields:
        return ""
    for value in frame[fields[key]]:
        if pd.notna(value) and (text := str(value).strip()):
            return text
    return ""


@dataclass
class BoatSteps:
    markers: pd.Series | None
    entry: int | None
    start: int | None
    out: int | None
    issue: str = ""


def boat_steps(frame, fields):
    """Locate the source records used to establish the Boat In/Out analysis boundaries."""
    if "stepname" not in fields:
        return BoatSteps(None, None, None, None, "Step 이름 태그 누락 · Boat In/Out 확인 불가")
    names = frame[fields["stepname"]].astype("string").str.strip().str.casefold().replace("", pd.NA)
    number_changes = pd.Series(False, index=frame.index)
    if "stepno" in fields:
        numbers = frame[fields["stepno"]].astype("string").str.strip().replace("", pd.NA).ffill().fillna("")
        number_changes = numbers.ne(numbers.shift(fill_value=""))
        segments = number_changes.cumsum()
        # A step name can arrive after its number. Fill only within that numbered occurrence.
        names = names.groupby(segments).ffill().fillna(names.groupby(segments).bfill())
    else:
        names = names.ffill()
    markers = names.fillna("").str.replace(r"[\s_-]+", "", regex=True)
    entries = np.flatnonzero(markers.eq("boatin"))
    exits = np.flatnonzero(markers.eq("boatout"))
    out = int(exits[0]) if len(exits) else None
    if not len(entries):
        return BoatSteps(markers, None, None, out, "Boat In Step 미확인")
    entry = entries[0]
    changes = number_changes | markers.ne(markers.shift(fill_value=""))
    after = np.flatnonzero(changes.iloc[entry + 1 : out]) + entry + 1
    if len(after) < 2:
        why = "Boat Out 전 Boat In 다다음 Step 미확보" if out is not None else "Boat In 다다음 Step 미확보"
        return BoatSteps(markers, entry, None, out, why)
    return BoatSteps(markers, entry, after[1], out)
