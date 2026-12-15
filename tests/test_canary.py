import os
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from canary.judge import JudgeConfig, Sample, judge, mann_whitney_greater, norm_sf, static_alarm
from canary.lambda_handler import handler

CFG = JudgeConfig(looks=10)


def sample(requests: int, error_rate: float, median: float, n_lat: int = 400, seed: int = 1) -> Sample:
    rng = random.Random(seed)
    return Sample(requests, round(requests * error_rate), [median * rng.lognormvariate(0, 0.45) for _ in range(n_lat)])


def test_statistics_helpers() -> None:
    assert norm_sf(0) == pytest.approx(0.5)
    assert norm_sf(2.326) == pytest.approx(0.01, abs=1e-3)
    rng = random.Random(2)
    same = [rng.random() for _ in range(300)]
    assert mann_whitney_greater(same[:150], same[150:]) > 0.05
    assert mann_whitney_greater([x + 1 for x in same[:150]], same[150:]) < 1e-6


def test_clear_error_regression_rolls_back() -> None:
    v = judge(sample(9000, 0.005, 100), sample(1000, 0.03, 100, seed=2), CFG)
    assert v.decision == "rollback" and "error rate" in v.reasons[0]


def test_latency_regression_rolls_back() -> None:
    v = judge(sample(9000, 0.005, 100), sample(1000, 0.005, 140, seed=2), CFG)
    assert v.decision == "rollback" and "latency" in v.reasons[0]


def test_tiny_but_significant_changes_do_not_roll_back() -> None:
    # 0.1 point more errors and 5% slower: below the practical thresholds.
    v = judge(sample(90000, 0.005, 100), sample(10000, 0.006, 105, seed=2), CFG)
    assert v.decision == "continue"


def test_too_little_traffic_waits_then_promotes() -> None:
    assert judge(sample(900, 0.0, 100), sample(50, 0.2, 100), CFG).decision == "continue"
    assert judge(sample(900, 0.0, 100), sample(50, 0.2, 100), CFG, final=True).decision == "promote"


def test_static_alarm_ignores_the_baseline() -> None:
    noisy_but_healthy = sample(1000, 0.015, 100)
    assert static_alarm(noisy_but_healthy).decision == "rollback"


class FakeCodeDeploy:
    def __init__(self) -> None:
        self.stopped: list[dict[str, Any]] = []

    def list_deployments(self, **kw: Any) -> dict[str, Any]:
        return {"deployments": ["d-1"]}

    def get_deployment(self, **kw: Any) -> dict[str, Any]:
        return {"deploymentInfo": {"createTime": datetime.now(UTC) - timedelta(minutes=6)}}

    def stop_deployment(self, **kw: Any) -> None:
        self.stopped.append(kw)


class FakeCloudWatch:
    def __init__(self, canary_errors: float) -> None:
        self.calls = 0
        self.canary_errors = canary_errors

    def get_metric_data(self, **kw: Any) -> dict[str, Any]:
        self.calls += 1
        blue = self.calls == 1  # first target group carries 90% of traffic
        req = [900.0] * 6 if blue else [100.0] * 6
        err = [r * (0.005 if blue else self.canary_errors) for r in req]
        p90 = [0.12] * 6
        return {"MetricDataResults": [{"Id": "req", "Values": req}, {"Id": "err", "Values": err}, {"Id": "p90", "Values": p90}]}


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {
        "CODEDEPLOY_APP": "orders",
        "CODEDEPLOY_GROUP": "orders",
        "LB_ARN_SUFFIX": "app/orders/1",
        "TARGET_GROUP_ARN_SUFFIXES": "targetgroup/blue/1,targetgroup/green/2",
    }.items():
        monkeypatch.setenv(k, v)


def test_lambda_stops_a_bad_deployment_with_rollback() -> None:
    cd = FakeCodeDeploy()
    out = handler({}, None, codedeploy=cd, cloudwatch=FakeCloudWatch(0.05))
    assert out["deployments"][0]["decision"] == "rollback"
    assert cd.stopped == [{"deploymentId": "d-1", "autoRollbackEnabled": True}]


def test_lambda_leaves_a_healthy_deployment_alone() -> None:
    cd = FakeCodeDeploy()
    out = handler({}, None, codedeploy=cd, cloudwatch=FakeCloudWatch(0.005))
    assert out["deployments"][0]["decision"] == "continue" and cd.stopped == []
    assert os.environ["CODEDEPLOY_APP"] == "orders"
