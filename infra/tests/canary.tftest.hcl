# Mocked provider: nothing is created and no AWS credentials are needed.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-east-1", name = "us-east-1" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_codedeploy_deployment_group" {
    defaults = { arn = "arn:aws:codedeploy:us-east-1:111122223333:deploymentgroup:orders/orders" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:us-east-1:111122223333:function:orders-canary-judge" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/mock" }
  }
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-1:111122223333:loadbalancer/app/orders-alb/50dc6c495c0c9188", arn_suffix = "app/orders-alb/50dc6c495c0c9188" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-1:111122223333:targetgroup/orders/73e2d6bc24d8a067", arn_suffix = "targetgroup/orders/73e2d6bc24d8a067" }
  }
  mock_resource "aws_lb_listener" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-1:111122223333:listener/app/orders-alb/50dc6c495c0c9188/f2f7dc8efc522ab2" }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = { arn = "arn:aws:ecs:us-east-1:111122223333:task-definition/orders:1" }
  }
  mock_resource "aws_cloudwatch_event_rule" {
    defaults = { arn = "arn:aws:events:us-east-1:111122223333:rule/orders-canary-judge" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-east-1:111122223333:log-group:mock" }
  }
}

run "deployments_are_canaries_with_automatic_rollback" {
  command = plan

  assert {
    condition     = aws_ecs_service.app.deployment_controller[0].type == "CODE_DEPLOY"
    error_message = "the service must be deployed by CodeDeploy"
  }
  assert {
    condition     = aws_codedeploy_deployment_group.app.deployment_config_name == "CodeDeployDefault.ECSCanary10Percent5Minutes"
    error_message = "releases start with 10% of traffic"
  }
  assert {
    condition     = contains(aws_codedeploy_deployment_group.app.auto_rollback_configuration[0].events, "DEPLOYMENT_STOP_ON_REQUEST")
    error_message = "a stop from the judge must roll back"
  }
  assert {
    condition     = contains(aws_codedeploy_deployment_group.app.auto_rollback_configuration[0].events, "DEPLOYMENT_STOP_ON_ALARM")
    error_message = "the safety-net alarm must roll back"
  }
}

run "judge_runs_every_minute_with_least_privilege" {
  command = apply

  assert {
    condition     = aws_cloudwatch_event_rule.every_minute.schedule_expression == "rate(1 minute)"
    error_message = "the judge looks once a minute"
  }
  assert {
    condition     = one([for s in data.aws_iam_policy_document.judge.statement : s.resources if s.sid == "StopDeploymentsOfThisGroup"]) == toset([aws_codedeploy_deployment_group.app.arn])
    error_message = "the judge may stop deployments of this group only"
  }
  assert {
    condition     = aws_lambda_function.judge.reserved_concurrent_executions == 1
    error_message = "one judgement at a time"
  }
}

run "network_exposure" {
  command = plan

  assert {
    condition     = one([for r in aws_security_group.alb.ingress : r.cidr_blocks if r.from_port == 8443]) == tolist(["10.0.0.0/8"])
    error_message = "the test listener must not be public"
  }
  assert {
    condition     = aws_ecs_service.app.network_configuration[0].assign_public_ip == false
    error_message = "tasks get no public IP"
  }
}
