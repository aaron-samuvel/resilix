"""Anomaly detection: health probes plus EWMA z-score detectors on golden signals and log error rate.

Each (service, signal) keeps an exponentially weighted mean and variance that is only updated while the
signal looks normal, so a fault cannot drag the baseline along with it. A signal is anomalous when its
z-score exceeds Z_THRESHOLD *and* an absolute floor (to ignore tiny relative changes) for CONSECUTIVE ticks.
"""

from __future__ import annotations

import collections
import math
from dataclasses import dataclass, field


@dataclass
class EWMA:
    alpha: float = 0.1
    mean: float | None = None
    var: float = 0.0
    n: int = 0

    def update(self, x: float, std_floor: float = 0.0):
        if self.mean is None:
            self.mean, self.n = x, 1
            return
        d = x - self.mean
        if self.n >= 5:  # winsorise: a slowly growing fault cannot drag the baseline (or its variance) along
            lim = 2.0 * max(math.sqrt(self.var), std_floor)
            d = max(-lim, min(lim, d))
        self.mean += self.alpha * d
        self.var = (1 - self.alpha) * (self.var + self.alpha * d * d)
        self.n += 1

    def z(self, x: float, std_floor: float) -> float:
        if self.mean is None:
            return 0.0
        return (x - self.mean) / max(math.sqrt(self.var), std_floor)


# signal -> (std floor, absolute floor test(x, mean))
SIGNALS = {
    "error_rate": (0.02, lambda x, m: x >= 0.08),
    "p95_ms": (10.0, lambda x, m: x > max(2.0 * m, m + 150.0)),
    "rss_mb": (5.0, lambda x, m: x > m + 60.0),
    "log_error_rate": (0.3, lambda x, m: x >= 1.0),
}


@dataclass
class ServiceDetector:
    z_threshold: float = 3.0
    consecutive: int = 2
    probe_failures_needed: int = 2
    warmup: int = 8
    ticks: int = 0
    probe_failures: int = 0
    stats: dict = field(default_factory=lambda: {k: EWMA() for k in SIGNALS})
    streak: dict = field(default_factory=lambda: collections.Counter())
    rss_hist: collections.deque = field(default_factory=lambda: collections.deque(maxlen=6))

    def update(self, snap: dict, learn: bool = True) -> dict[str, dict]:
        """Returns the anomalous signals for this tick: {signal: {value, baseline, z}}.
        learn=False freezes the baselines (used while an incident is open and shortly after)."""
        self.ticks += 1
        out = {}
        if not snap["probe_ok"]:
            self.probe_failures += 1
            if self.probe_failures >= self.probe_failures_needed:
                out["probe_down"] = {
                    "value": f"{snap['instances_up']}/{snap['instances']} instances up",
                    "failures": self.probe_failures,
                }
        else:
            self.probe_failures = 0
        if snap.get("rss_mb") is not None:
            self.rss_hist.append(snap["rss_mb"])
        for sig, (std_floor, floor) in SIGNALS.items():
            x = snap.get(sig)
            if x is None:
                continue
            st = self.stats[sig]
            z = st.z(x, std_floor)
            bad = self.ticks > self.warmup and st.mean is not None and z > self.z_threshold and floor(x, st.mean)
            if bad:
                self.streak[sig] += 1
                if self.streak[sig] >= self.consecutive:
                    out[sig] = {"value": x, "baseline": round(st.mean, 3), "z": round(z, 1)}
            else:
                self.streak[sig] = 0
                if learn or self.ticks <= self.warmup:
                    st.update(x, std_floor)
        if len(self.rss_hist) >= 4 and self.ticks > self.warmup:
            slope = (self.rss_hist[-1] - self.rss_hist[0]) / (len(self.rss_hist) - 1)
            if slope > 6.0 and self.rss_hist[-1] > self.rss_hist[0] + 25:
                out["rss_growth"] = {"value": round(slope, 1), "unit": "MB per tick"}
        if snap.get("new_error_templates") and snap.get("log_error_rate", 0) >= 0.5 and self.ticks > self.warmup:
            out["new_log_template"] = {"value": snap["new_error_templates"][:3]}
        return out

    def baseline(self) -> dict:
        return {k: (None if v.mean is None else round(v.mean, 3)) for k, v in self.stats.items()}


class Detector:
    def __init__(self, services, **kw):
        self.kw = kw
        self.d = {s: ServiceDetector(**kw) for s in services}

    def update(self, snaps: dict[str, dict], learn: bool = True) -> dict[str, dict]:
        return {s: a for s, snap in snaps.items() if (a := self.d[s].update(snap, learn))}

    def baselines(self) -> dict:
        return {s: d.baseline() for s, d in self.d.items()}
