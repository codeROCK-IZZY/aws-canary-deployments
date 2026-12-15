"""The canary judge: promote or roll back a release by comparing it with the version it replaces.

The canary and the baseline serve traffic at the same time, so time-of-day effects and noisy upstreams
hit both. A rollback needs **both** statistical and practical significance:

- errors: one-sided two-proportion test (canary worse than baseline), and an absolute increase of at
  least ``min_error_increase``;
- latency: one-sided Mann-Whitney U test on per-request latencies, and a median increase of at least
  ``min_latency_increase`` (relative).

The judge looks after every minute of the canary phase, so the significance level is split across the
planned looks (Bonferroni) to keep false rollbacks rare over the whole deployment.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field


def norm_sf(z: float) -> float:
    """P(Z > z) for a standard normal variable."""
    return 0.5 * math.erfc(z / math.sqrt(2))


def mann_whitney_greater(x: list[float], y: list[float]) -> float:
    """One-sided p-value that values in ``x`` tend to be larger than in ``y`` (normal approximation with a
    tie correction). Pure Python so the Lambda package needs no NumPy or SciPy."""
    n1, n2 = len(x), len(y)
    combined = sorted([(v, 0) for v in x] + [(v, 1) for v in y])
    ranks = [0.0] * len(combined)
    tie_term = 0.0
    i = 0
    while i < len(combined):
        j = i
        while j + 1 < len(combined) and combined[j + 1][0] == combined[i][0]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[k] = avg
        t = j - i + 1
        tie_term += t**3 - t
        i = j + 1
    r1 = sum(r for r, (_, g) in zip(ranks, combined, strict=True) if g == 0)
    u = r1 - n1 * (n1 + 1) / 2
    n = n1 + n2
    sigma = math.sqrt(n1 * n2 / 12 * ((n + 1) - tie_term / (n * (n - 1)))) if n > 1 else 0.0
    if sigma == 0:
        return 1.0
    return norm_sf((u - n1 * n2 / 2 - 0.5) / sigma)


@dataclass(frozen=True)
class JudgeConfig:
    alpha: float = 0.01  # false-rollback budget for the whole deployment
    looks: int = 10  # planned evaluations during the canary phase
    min_requests: int = 200  # canary requests needed before judging at all
    min_error_increase: float = 0.002  # 0.2 percentage points
    min_latency_increase: float = 0.10  # 10% higher median latency
    min_latency_samples: int = 50  # per-request samples; the Lambda uses per-minute percentiles instead


@dataclass
class Sample:
    requests: int = 0
    errors: int = 0
    latencies_ms: list[float] = field(default_factory=list)

    def add(self, requests: int, errors: int, latencies_ms: list[float]) -> None:
        self.requests += requests
        self.errors += errors
        self.latencies_ms.extend(latencies_ms)


@dataclass(frozen=True)
class Verdict:
    decision: str  # "rollback" | "continue" | "promote"
    reasons: tuple[str, ...]


def judge(baseline: Sample, canary: Sample, cfg: JudgeConfig, final: bool = False) -> Verdict:
    if canary.requests < cfg.min_requests:
        return Verdict("promote" if final else "continue", ("not enough canary traffic to judge",))
    alpha = cfg.alpha / cfg.looks
    reasons: list[str] = []

    p_b = baseline.errors / max(baseline.requests, 1)
    p_c = canary.errors / canary.requests
    if p_c - p_b >= cfg.min_error_increase:
        pooled = (baseline.errors + canary.errors) / (baseline.requests + canary.requests)
        se = math.sqrt(pooled * (1 - pooled) * (1 / max(baseline.requests, 1) + 1 / canary.requests))
        p_value = norm_sf((p_c - p_b) / se) if se > 0 else 0.0
        if p_value < alpha:
            reasons.append(f"error rate {p_c:.2%} vs {p_b:.2%} (p={p_value:.1e})")

    if len(canary.latencies_ms) >= cfg.min_latency_samples and len(baseline.latencies_ms) >= cfg.min_latency_samples:
        med_b = statistics.median(baseline.latencies_ms)
        med_c = statistics.median(canary.latencies_ms)
        if med_c >= med_b * (1 + cfg.min_latency_increase):
            p_value = mann_whitney_greater(canary.latencies_ms, baseline.latencies_ms)
            if p_value < alpha:
                reasons.append(f"median latency {med_c:.0f} ms vs {med_b:.0f} ms (p={p_value:.1e})")

    if reasons:
        return Verdict("rollback", tuple(reasons))
    return Verdict("promote" if final else "continue", ("no significant regression",))


def static_alarm(canary: Sample, error_threshold: float = 0.01, p99_threshold_ms: float = 500.0) -> Verdict:
    """The common CodeDeploy setup: an absolute alarm on the new target group."""
    if canary.requests and canary.errors / canary.requests > error_threshold:
        return Verdict("rollback", (f"error rate above {error_threshold:.0%}",))
    if canary.latencies_ms and statistics.quantiles(canary.latencies_ms, n=100)[98] > p99_threshold_ms:
        return Verdict("rollback", (f"p99 above {p99_threshold_ms:.0f} ms",))
    return Verdict("continue", ())
