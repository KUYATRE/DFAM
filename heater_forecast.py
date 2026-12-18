"""Observed operating time, balanced HPI and causal trend estimates for one heater."""

from bisect import bisect_right
from datetime import datetime, timedelta
from math import isfinite, sqrt
from statistics import median

from heater_matrix import mad
from heater_measurements import MIN_RATE, Policy

DAY = 86400
ORIGIN = datetime(1970, 1, 1)


def seconds(value):
    return (datetime.fromisoformat(value) - ORIGIN).total_seconds()


class IntervalUnion:
    """Prefix integral of observed intervals, with no extrapolation across file boundaries."""

    def __init__(self, intervals):
        self.starts, self.ends, self.before = [], [], []
        total = 0.0
        for a, b in sorted(intervals):
            if self.ends and a <= self.ends[-1]:
                total += max(0, b - self.ends[-1])
                self.ends[-1] = max(b, self.ends[-1])
            else:
                self.starts.append(a)
                self.ends.append(b)
                self.before.append(total)
                total += b - a

    def until(self, t):
        i = bisect_right(self.starts, t) - 1
        return self.before[i] + min(t, self.ends[i]) - self.starts[i] if i >= 0 else 0.0


def observed_usage(runs, zone, events, policy):
    """Coverage and active hours at each Run end, per replacement cycle."""

    def timeline(field):
        return IntervalUnion(
            (seconds(r.start) + a, seconds(r.start) + b) for r in runs for a, b in r.zones[zone][field]
        )

    active, coverage = timeline("active"), timeline("coverage")
    changes = sorted({e["at"] for r in runs for e in events.get((r.location, zone), [])})
    first = seconds(runs[0].start)
    for r in runs:
        index = bisect_right(changes, r.end)
        epoch = changes[index - 1] if index else ""
        start = max(first, seconds(epoch)) if epoch else first
        end = seconds(r.end)
        recent = max(start, end - 30 * DAY)
        days = (end - recent) / DAY
        fraction = (coverage.until(end) - coverage.until(recent)) / max(1, end - recent)
        daily = None
        if days >= 7 and fraction * 100 >= policy.coverage:
            daily = (active.until(end) - active.until(recent)) / 3600 / days
        yield (
            (r.uid, zone),
            dict(
                hours=(active.until(end) - active.until(start)) / 3600,
                daily=daily,
                coverage=100 * fraction,
                epoch=epoch,
                crossing=r.start < epoch,
            ),
        )


def hpi(current, reference):
    if not all(isfinite(v) and v > MIN_RATE for v in (current, reference)):
        return None
    return 100 * current / reference


def performance_delta(run_hpi: float | None) -> float | None:
    """Signed percentage change from the matched baseline, before smoothing."""
    if run_hpi is None or not isfinite(run_hpi):
        return None
    return run_hpi - 100.0


def health(performance, eol):
    if not 0 <= eol < 100:
        raise ValueError("0 ≤ EOL < 100")
    raw = (performance - eol) * 100 / (100 - eol)
    return raw, min(100, max(0, raw))


def remaining(fitted, dr, eol):
    if fitted <= eol:
        return 0.0
    return (fitted - eol) * 1000 / abs(dr) if dr < -1e-9 else None


def status(hhi, policy):
    if hhi is None:
        return "Insufficient Data"
    for threshold, name in [
        (policy.normal, "Normal"),
        (policy.attention, "Attention"),
        (policy.warning, "Warning"),
    ]:
        if hhi >= threshold:
            return name
    return "Critical" if hhi > 0 else "EOL Reached"


def compare(run, zone, groups, cells):
    """Give each distinct matched condition one vote. Keep independent samples separate."""
    ratios, independent, raw, sources, current = {}, {}, {}, {}, {}
    count = missing = 0
    for k, windows in groups.items():
        count += len(windows)
        current[k] = median(w["rate"] for w in windows)
        if k not in cells or hpi(current[k], cells[k]["rate"]) is None:
            missing += len(windows)
            continue
        c = cells[k]
        raw[k] = [hpi(w["rate"], c["rate"]) for w in windows]
        ratios[k] = median(raw[k])
        sources[k] = (c["uid"], c["version"])
        if c["uid"] != run.uid:
            independent[k] = ratios[k]
    return dict(
        ratios=ratios,
        independent=independent,
        raw=raw,
        sources=sources,
        current=current,
        hpi=median(ratios.values()) if ratios else None,
        mad=mad(ratios.values()) if ratios else None,
        reference=len(independent) != len(ratios),
        count=count,
        missing=missing,
        match=100 * (count - missing) / count if count else 0,
        abnormal=any(w["rate"] <= MIN_RATE for w in run.zones[zone]["windows"]),
    )


class Regression:
    """Online centered sums provide one OLS fit per prefix, without look-ahead."""

    def __init__(self):
        self.n = 0
        self.x = self.y = self.xx = self.yy = self.xy = 0.0
        self.first = self.last = None

    def add(self, x, y):
        self.n += 1
        if self.n == 1:
            self.first = x
        self.last = x
        dx, dy = x - self.x, y - self.y
        self.x += dx / self.n
        self.y += dy / self.n
        self.xx += dx * (x - self.x)
        self.xy += dx * (y - self.y)
        self.yy += dy * (y - self.y)

    def fit(self, hours):
        if self.n < 3 or self.xx <= 0:
            return None
        slope = self.xy / self.xx
        residual = sqrt(max(0.0, self.yy - slope * self.xy) / (self.n - 2))
        return dict(
            dr=1000 * slope,
            fitted=self.y + slope * (hours - self.x),
            residual=residual,
            se=1000 * residual / sqrt(self.xx),
            r2=slope * self.xy / self.yy if self.yy > 0 else 0.0,
        )


class Trend:
    def __init__(self, policy: Policy):
        self.p = policy
        self.values = []
        self.regression = Regression()
        self.common = {}
        self.outliers = self.drops = 0
        self.ewma = None

    def smooth(self, point):
        p = self.p
        y = point["hpi"]
        raw_health = display = unclamped = None
        if y is not None:
            raw_health = health(y, p.eol)[1]
            self.ewma = y if self.ewma is None else p.alpha * y + (1 - p.alpha) * self.ewma
            unclamped, display = health(self.ewma, p.eol)
        point.update(
            ewma=self.ewma if y is not None else None,
            hhi=display,
            hhi_raw=unclamped,
            run_hhi=raw_health,
            state=status(display, p),
        )

    def update(self, point, cells, total, review):
        p = self.p
        warnings = []
        if point["abnormal"]:
            warnings.append("Abnormal Heating Response · 가열 지령 중 승온 정지/냉각 · 즉시 점검")
        self.smooth(point)
        point.update(
            dr=None,
            rul=None,
            days=None,
            date=None,
            confidence="Insufficient Data",
            warnings=warnings,
            forecast="Prediction Pending",
            baseline="No Baseline" if not cells else ("Partial Baseline" if len(cells) < total else "Complete"),
        )
        if point["reference"]:
            warnings.append("Reference Source · 자기 참조 Cell 회귀 제외")
        sample = point["independent"]
        if sample:
            value = median(sample.values())
            self.detect(value, warnings)
            self.add(point["hours"], value, sample)
        reg = self.regression
        span = reg.last - reg.first if reg.n else 0.0
        point.update(n=reg.n, span=span, outliers=self.outliers)
        if not sample:
            warnings.append("독립 비교 조건 부족")
        if reg.n < p.min_runs or span < p.min_hours:
            warnings.append(f"유효 {reg.n}/{p.min_runs} Run · 관측 폭 {span:.2f}/{p.min_hours:g} hr")
        if not sample or reg.n < p.min_runs or span < p.min_hours:
            return
        fit = reg.fit(point["hours"])
        if not fit:
            warnings.append("서로 다른 관측 시간 부족")
            return
        point.update(fit)
        self.predict(point, cells, total, review)

    def detect(self, y, warnings):
        recent = self.values[-21:]
        if recent:
            center = median(recent)
            drop = center - y >= self.p.drop
            self.drops = self.drops + 1 if drop else 0
            if drop:
                warnings.append(("연속 하락" if self.drops > 1 else "급락") + " · 즉시 점검")
            if len(recent) >= 5 and abs(y - center) > max(1e-6, self.p.mad_factor * 1.4826 * mad(recent)):
                self.outliers += 1
                warnings.append("MAD 이탈 · 관측 유지")
        self.values.append(y)

    def add(self, hours, y, sample):
        if not self.regression.n:
            self.common = {k: Regression() for k in sample}
        self.regression.add(hours, y)
        for k in list(self.common):
            if k in sample:
                self.common[k].add(hours, sample[k])
            else:
                del self.common[k]

    @staticmethod
    def reference_risks(cells, total, review):
        risks = []
        if len(cells) < total / 2 or len(cells) < 2:
            risks.append("기준 Cell 부족")
        if review or any(c["manual"] for c in cells.values()):
            risks.append("기준 원본 재검토·수동 입력")
        if any(c["late"] for c in cells.values()) or len({c["epoch"] for c in cells.values()}) > 1:
            risks.append("지연 확보·교체 주기 혼합")
        if sum(c["ordinal"] > 1 for c in cells.values()) > len(cells) / 2:
            risks.append("후속 보충 과반")
        return risks

    def observation_risks(self, point):
        p = self.p
        risks = []
        if point["match"] < p.min_match or self.outliers > point["n"] * 0.2:
            risks.append("낮은 매칭률·잦은 MAD 이탈")
        if point["coverage"] < p.coverage:
            risks.append("로그 시간 커버리지 부족")
        if point["r2"] < 0.5 or point["residual"] > p.drop / 2 or point["mad"] > p.drop / 2:
            risks.append("회귀 적합도·잔차·Cell 편차 주의")
        if point["abnormal"] or self.drops:
            risks.append("가열 응답 점검 우선")
        if point["n"] < 2 * p.min_runs or point["span"] < 2 * p.min_hours:
            risks.append("독립 검증 기간 짧음")
        return risks

    def predict(self, point, cells, total, review):
        p, dr = self.p, point["dr"]
        risks = self.reference_risks(cells, total, review) + self.observation_risks(point)
        common = [v.fit(point["hours"])["dr"] for v in self.common.values()]
        point["common_dr"] = median(common) if common else None
        drift = not common or abs(median(common) - dr) > max(abs(dr) * 0.5, 2 * point["se"], 1e-6)
        if drift:
            risks.append("공통 조건 부족·기울기 차이")
        rul = remaining(point["fitted"], dr, p.eol)
        if rul == 0:
            point["forecast"] = "EOL Reached"
        elif rul is None:
            point["forecast"] = "유의한 성능 저하 추세 없음"
        elif dr + 2 * point["se"] >= 0 or drift:
            risks.append("기울기 불확실·조건 변화로 예측 보류")
            rul = None
        else:
            point["forecast"] = "현재 추세 기반 예상 성능 한계"
            if rul > p.extrapolation * point["span"]:
                risks.append("장기 외삽")
        point["rul"] = rul
        if rul is not None and point["daily"]:
            days = rul / point["daily"]
            if days < (datetime.max - datetime.fromisoformat(point["end"])).days:
                point["days"] = days
                point["date"] = str((datetime.fromisoformat(point["end"]) + timedelta(days=days)).date())
        point["confidence"] = (
            "Low" if len(risks) >= 2 or drift or (dr < 0 and rul is None) else ("Medium" if risks else "High")
        )
        point["warnings"].extend(risks)
