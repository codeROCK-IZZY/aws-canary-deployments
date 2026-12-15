"""Lambda, run every minute by EventBridge: judge the canary of any in-progress ECS blue/green deployment.

For each in-progress deployment of the configured CodeDeploy group it reads, from CloudWatch, the request
count, 5xx count and p90 response time per minute of both ALB target groups since the deployment started,
runs the judge, and stops the deployment with automatic rollback if the canary is worse.

The canary is the target group with less traffic (it receives 10% during the canary phase). Latency is
judged on per-minute p90 values, a coarser signal than the per-request samples of the simulation.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3

from .judge import JudgeConfig, Sample, judge


def _metrics(cw: Any, lb: str, tg: str, start: datetime, end: datetime) -> Sample:
    def q(qid: str, name: str, stat: str) -> dict[str, Any]:
        return {
            "Id": qid,
            "MetricStat": {
                "Metric": {
                    "Namespace": "AWS/ApplicationELB",
                    "MetricName": name,
                    "Dimensions": [{"Name": "LoadBalancer", "Value": lb}, {"Name": "TargetGroup", "Value": tg}],
                },
                "Period": 60,
                "Stat": stat,
            },
        }

    res = cw.get_metric_data(
        MetricDataQueries=[
            q("req", "RequestCount", "Sum"),
            q("err", "HTTPCode_Target_5XX_Count", "Sum"),
            q("p90", "TargetResponseTime", "p90"),
        ],
        StartTime=start,
        EndTime=end,
    )
    series = {r["Id"]: r["Values"] for r in res["MetricDataResults"]}
    return Sample(int(sum(series.get("req", []))), int(sum(series.get("err", []))), [v * 1000 for v in series.get("p90", [])])


def handler(event: dict[str, Any], context: Any, *, codedeploy: Any = None, cloudwatch: Any = None) -> dict[str, Any]:
    cd = codedeploy or boto3.client("codedeploy")
    cw = cloudwatch or boto3.client("cloudwatch")
    app, group = os.environ["CODEDEPLOY_APP"], os.environ["CODEDEPLOY_GROUP"]
    lb, tgs = os.environ["LB_ARN_SUFFIX"], os.environ["TARGET_GROUP_ARN_SUFFIXES"].split(",")
    cfg = JudgeConfig(looks=int(os.environ.get("JUDGE_LOOKS", "10")), min_latency_samples=3)
    out = []
    for dep_id in cd.list_deployments(applicationName=app, deploymentGroupName=group, includeOnlyStatuses=["InProgress"])["deployments"]:
        info = cd.get_deployment(deploymentId=dep_id)["deploymentInfo"]
        start = info["createTime"]
        end = datetime.now(UTC)
        a, b = (_metrics(cw, lb, tg, start, end) for tg in tgs)
        baseline, canary = (a, b) if a.requests >= b.requests else (b, a)
        verdict = judge(baseline, canary, cfg)
        if verdict.decision == "rollback":
            cd.stop_deployment(deploymentId=dep_id, autoRollbackEnabled=True)
        out.append(
            {
                "deployment": dep_id,
                "decision": verdict.decision,
                "reasons": list(verdict.reasons),
                "minutes": round((end - start) / timedelta(minutes=1), 1),
            }
        )
    return {"deployments": out}
