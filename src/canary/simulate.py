"""Simulated canary deployments: half good releases, half with regressions of different sizes.

Each simulated service has its own baseline error rate (0.1% to 1.5%), latency profile and traffic; minutes
are noisy (shared slowdowns and error bursts hit both versions, as they do in production). The canary gets
10% of the traffic for 10 minutes, and every strategy is evaluated after each minute.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from .judge import JudgeConfig, Sample, Verdict, judge, static_alarm

RELEASES: dict[str, tuple[str, float, float]] = {  # kind -> (label, added error rate, latency factor)
    "good release": ("good", 0.0, 1.0),
    "crash loop (errors 30%)": ("bad", 0.30, 1.0),
    "error rate +2 points": ("bad", 0.02, 1.0),
    "error rate +0.5 points": ("bad", 0.005, 1.0),
    "latency x2": ("bad", 0.0, 2.0),
    "latency +30%": ("bad", 0.0, 1.3),
}


@dataclass(frozen=True)
class Service:
    error_rate: float
    median_ms: float
    rpm: int


def service(rng: np.random.Generator) -> Service:
    return Service(float(rng.uniform(0.001, 0.015)), float(rng.uniform(60, 300)), int(rng.integers(800, 4000)))


def minute(
    rng: np.random.Generator,
    svc: Service,
    requests: int,
    extra_error: float,
    latency_factor: float,
    shared_error: float,
    shared_slow: float,
) -> tuple[int, int, list[float]]:
    n = int(rng.poisson(requests))
    p = min(1.0, svc.error_rate + shared_error + extra_error)
    errors = int(rng.binomial(n, p))
    lat = svc.median_ms * shared_slow * latency_factor * rng.lognormal(0, 0.45, size=min(n, 400))
    return n, errors, lat.tolist()


Strategy = Callable[[Sample, Sample, bool], Verdict]


def strategies(cfg: JudgeConfig) -> dict[str, Strategy]:
    return {
        "statistical canary judge (this project)": lambda b, c, final: judge(b, c, cfg, final),
        "static alarm: canary errors > 1% or p99 > 500 ms": lambda b, c, final: static_alarm(c),
        "relative alarm: canary errors > 2x baseline or p99 > 1.5x baseline": _relative,
        "naive comparison: canary error rate or median above baseline": _naive,
    }


def _relative(b: Sample, c: Sample, final: bool) -> Verdict:
    """Thresholds relative to the running version, no statistics: what a careful team often configures."""
    if c.requests < 50:
        return Verdict("continue", ())
    if c.errors / c.requests > 2 * b.errors / max(b.requests, 1) + 0.001:
        return Verdict("rollback", ("canary error rate above twice the baseline",))
    if c.latencies_ms and np.percentile(c.latencies_ms, 99) > 1.5 * np.percentile(b.latencies_ms, 99):
        return Verdict("rollback", ("canary p99 above 1.5x the baseline",))
    return Verdict("continue", ())


def _naive(b: Sample, c: Sample, final: bool) -> Verdict:
    if c.requests and c.errors / c.requests > b.errors / max(b.requests, 1):
        return Verdict("rollback", ("canary error rate higher",))
    if c.latencies_ms and np.median(c.latencies_ms) > np.median(b.latencies_ms):
        return Verdict("rollback", ("canary median higher",))
    return Verdict("continue", ())


def run(n_per_kind: int = 80, seed: int = 5, minutes: int = 10) -> dict[str, Any]:
    cfg = JudgeConfig(looks=minutes)
    out: dict[str, Any] = {"releases_per_kind": n_per_kind, "strategies": {}}
    for name, strat in strategies(cfg).items():
        rng = np.random.default_rng(seed)
        per: dict[str, dict[str, float | None]] = {}
        for kind, (label, extra_err, lat_factor) in RELEASES.items():
            # As many good releases as bad ones in total.
            count = n_per_kind * (len(RELEASES) - 1) if kind == "good release" else n_per_kind
            rolled = 0
            minutes_to_rollback: list[int] = []
            exposed = 0
            for _ in range(count):
                svc = service(rng)
                base, can = Sample(), Sample()
                for m in range(minutes):
                    shared_err = float(rng.choice([0.0, 0.0, 0.0, rng.uniform(0, 0.01)]))  # upstream blips hit both
                    shared_slow = float(rng.choice([1.0, 1.0, rng.uniform(1.0, 1.6)]))
                    base.add(*minute(rng, svc, int(svc.rpm * 0.9), 0.0, 1.0, shared_err, shared_slow))
                    c = minute(rng, svc, int(svc.rpm * 0.1), extra_err, lat_factor, shared_err, shared_slow)
                    can.add(*c)
                    exposed += c[1] if label == "bad" else 0
                    v = strat(base, can, m == minutes - 1)
                    if v.decision == "rollback":
                        rolled += 1
                        minutes_to_rollback.append(m + 1)
                        break
            per[kind] = {
                "releases": count,
                "rolled_back": rolled,
                "rate": round(rolled / count, 4),
                "median_minutes_to_rollback": float(np.median(minutes_to_rollback)) if minutes_to_rollback else None,
            }
        bad = [v for k, v in per.items() if RELEASES[k][0] == "bad"]
        out["strategies"][name] = {
            "bad_caught": round(sum(v["rolled_back"] or 0.0 for v in bad) / sum(v["releases"] or 0.0 for v in bad), 4),
            "good_rolled_back": per["good release"]["rate"],
            "per_kind": per,
        }
    return out
