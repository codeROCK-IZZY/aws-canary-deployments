# AWS Canary Deployments

Safe releases for containers on AWS: every new version of an **ECS Fargate** service first gets 10% of
the traffic through **CodeDeploy blue/green**, and a **statistical canary judge** (a Lambda) compares it
with the version it replaces, minute by minute, and rolls it back automatically if it is worse. It does not
roll back good releases because a shared dependency had a bad minute.

[![CI](https://github.com/codeROCK-IZZY/aws-canary-deployments/actions/workflows/ci.yml/badge.svg)](https://github.com/codeROCK-IZZY/aws-canary-deployments/actions/workflows/ci.yml)

**Stack:** AWS (ECS Fargate, CodeDeploy blue/green, Application Load Balancer, Lambda on arm64,
EventBridge, CloudWatch metric math) · Terraform with `terraform test` on mocked providers · Python 3.12+
(the judge is pure Python: no NumPy or SciPy in the Lambda) · pytest · ruff · mypy (strict) · Checkov ·
GitHub Actions

## The problem

Canary releases are only as good as the decision at the end of the canary phase. The common setups fail
in opposite directions:

- **Absolute alarms** ("roll back if errors exceed 1%") cannot fit services whose normal error rates differ:
  noisy services roll back every release; quiet ones let a doubled error rate through.
- **Comparing averages** ("canary error rate above the old version's") rolls back on noise, because 10%
  of traffic for a few minutes is a small sample.

## How it works

```mermaid
flowchart LR
    U[Users] --> ALB[ALB :443]
    ALB -- 90% --> B[Blue: current version]
    ALB -- 10% --> G[Green: canary]
    EB[EventBridge every minute] --> J[Judge Lambda]
    J -- GetMetricData per target group --> CW[(CloudWatch)]
    J -- StopDeployment with rollback --> CD[CodeDeploy]
    CD --> ALB
```

The judge compares the canary with the baseline **running at the same time**, so time-of-day effects and
shared upstream problems hit both sides. It rolls back only on a regression that is both:

- **statistically significant**: a one-sided two-proportion test on errors, a one-sided Mann-Whitney U
  test on latency, with the false-rollback budget (1%) split across the planned looks (Bonferroni);
- **practically significant**: at least 0.2 percentage points more errors, or a 10% higher median latency.

Terraform builds the service with the `CODE_DEPLOY` deployment controller, two target groups,
production and test listeners (the test listener reachable only from inside the network),
`CodeDeployDefault.ECSCanary10Percent5Minutes`, automatic rollback on failure, alarm or stop request,
an absolute 20%-errors alarm as a safety net, and the judge Lambda. The judge may stop deployments of
its own deployment group only.

## Results

From `canary eval` ([full report](eval/reports/evaluation.md)): 80 releases of each bad kind and 400
good releases, each on a different simulated service (baseline error rate 0.1 to 1.5%, median latency 60
to 300 ms, 800 to 4,000 requests a minute). Shared upstream blips and slowdowns hit both versions. Each
strategy decides after every minute of a 10-minute canary.

| strategy | bad releases rolled back | good releases rolled back |
|---|---|---|
| **statistical canary judge (this project)** | **88%** | **2%** |
| relative alarm: errors > 2x baseline or p99 > 1.5x baseline | 74% | 14% |
| static alarm: errors > 1% or p99 > 500 ms | 97% | 89% |
| naive comparison with the baseline | 100% | 97% |

By kind of regression (share rolled back by the judge): crash loops, +2 points of errors, 2x latency and
+30% latency **100%**; **+0.5 points of errors 40%**. A small error increase on 10% of traffic is hard to
separate from noise in 10 minutes. Catching it reliably needs a longer canary, more canary traffic, or
accepting more false rollbacks. The static alarm's 97% is mostly an artefact: it also rolls back 89% of
good releases.

## Run it

```bash
pip install -e ".[dev]"
pytest                    # judge, statistics, and the Lambda against fake AWS clients
canary eval --gate        # deployment simulation
cd infra && terraform init -backend=false && terraform test    # 3 tests, mocked providers
```

`terraform apply` in `infra/` needs a VPC, subnets and an ACM certificate (variables). Costs: an ALB
(about $16 a month plus traffic), Fargate tasks, and a Lambda invoked once a minute (pennies).

## Known limitations

- **Simulated deployments.** Real regressions are messier (for example errors only on one endpoint);
  per-endpoint comparison would need ALB access logs or traces.
- **Latency in the Lambda uses per-minute p90 values** from CloudWatch, a coarser signal than the
  per-request samples in the simulation; X-Ray or access logs would restore per-request power.
- **The canary is identified as the target group with less traffic**, which holds during the 10% phase.
- **One service.** No multi-region or cell-based rollout.

## License

MIT
