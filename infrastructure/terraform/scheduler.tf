resource "aws_scheduler_schedule_group" "report" {
  name = local.name
}

resource "aws_scheduler_schedule" "report" {
  for_each = var.schedules

  name                         = "${local.name}-${each.key}"
  group_name                   = aws_scheduler_schedule_group.report.name
  state                        = each.value.enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = each.value.expression
  schedule_expression_timezone = var.schedule_timezone

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.report.arn
    role_arn = aws_iam_role.scheduler.arn

    # Scheduler replaces the <aws.scheduler...> text with the planned time. The function
    # derives its run ID from it, so that repeated deliveries are recognised.
    # jsonencode() writes < and > as \u003c and \u003e, which Scheduler would not recognise.
    input = replace(replace(jsonencode({
      schedule_name  = each.key
      scheduled_time = "<aws.scheduler.scheduled-time>"
      duration       = each.value.duration
    }), "\\u003c", "<"), "\\u003e", ">")

    retry_policy {
      maximum_event_age_in_seconds = 3600
      maximum_retry_attempts       = 3
    }

    dead_letter_config {
      arn = aws_sqs_queue.failures.arn
    }
  }

  depends_on = [aws_iam_role_policy.scheduler]
}
