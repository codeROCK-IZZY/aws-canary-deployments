# The canary judge: a Lambda run every minute that stops a deployment (with automatic rollback) when the
# canary is significantly worse than the running version.

data "archive_file" "judge" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/.build/judge.zip"
  excludes    = ["**/__pycache__/**", "canary/simulate.py", "canary/evaluate.py", "canary/cli.py"]
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "judge" {
  name               = "${var.name}-canary-judge"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

data "aws_iam_policy_document" "judge" {
  statement {
    sid       = "ReadDeploymentsOfThisGroup"
    actions   = ["codedeploy:ListDeployments", "codedeploy:GetDeployment"]
    resources = [aws_codedeploy_deployment_group.app.arn]
  }
  statement {
    sid       = "StopDeploymentsOfThisGroup"
    actions   = ["codedeploy:StopDeployment"]
    resources = [aws_codedeploy_deployment_group.app.arn]
  }
  statement {
    sid       = "ReadMetrics"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"] # GetMetricData does not support resource-level permissions
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.judge.arn}:*"]
  }
}

resource "aws_iam_role_policy" "judge" {
  role   = aws_iam_role.judge.id
  policy = data.aws_iam_policy_document.judge.json
}

resource "aws_cloudwatch_log_group" "judge" {
  #checkov:skip=CKV_AWS_158:Logs use the AWS-managed key; supply a CMK per environment if required.
  #checkov:skip=CKV_AWS_338:30-day retention keeps cost predictable; raise it for compliance.
  name              = "/aws/lambda/${var.name}-canary-judge"
  retention_in_days = 30
}

resource "aws_lambda_function" "judge" {
  #checkov:skip=CKV_AWS_117:Calls only AWS APIs; a VPC would add NAT cost without benefit.
  #checkov:skip=CKV_AWS_116:Invoked by a schedule; a missed run is simply the next minute's run.
  #checkov:skip=CKV_AWS_272:Code signing needs a Signer profile; out of scope here.
  #checkov:skip=CKV_AWS_173:Environment holds only resource names, no secrets.
  function_name                  = "${var.name}-canary-judge"
  role                           = aws_iam_role.judge.arn
  runtime                        = "python3.13"
  architectures                  = ["arm64"]
  handler                        = "canary.lambda_handler.handler"
  filename                       = data.archive_file.judge.output_path
  source_code_hash               = data.archive_file.judge.output_base64sha256
  timeout                        = 30
  memory_size                    = 256
  reserved_concurrent_executions = 1 # one judgement at a time

  environment {
    variables = {
      CODEDEPLOY_APP            = aws_codedeploy_app.this.name
      CODEDEPLOY_GROUP          = aws_codedeploy_deployment_group.app.deployment_group_name
      LB_ARN_SUFFIX             = aws_lb.this.arn_suffix
      TARGET_GROUP_ARN_SUFFIXES = join(",", [for tg in aws_lb_target_group.blue_green : tg.arn_suffix])
      JUDGE_LOOKS               = "10"
    }
  }

  tracing_config {
    mode = "Active"
  }
  depends_on = [aws_cloudwatch_log_group.judge]
}

resource "aws_cloudwatch_event_rule" "every_minute" {
  name                = "${var.name}-canary-judge"
  schedule_expression = "rate(1 minute)"
}

resource "aws_cloudwatch_event_target" "judge" {
  rule = aws_cloudwatch_event_rule.every_minute.name
  arn  = aws_lambda_function.judge.arn
}

resource "aws_lambda_permission" "events" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.judge.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.every_minute.arn
}
