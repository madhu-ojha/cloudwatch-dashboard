# Plans the configuration against a mocked provider: no credentials, no AWS calls.
# Run with: terraform test

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
}

variables {
  # Any existing file will do, because the plan only calculates its hash.
  lambda_package_path = "tests/plan.tftest.hcl"
}

run "defaults" {
  command = plan

  assert {
    condition     = aws_s3_bucket.reports.bucket == "cloudwatch-report-demo-111122223333"
    error_message = "The generated bucket name must contain the account ID."
  }
  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.reports.block_public_acls,
      aws_s3_bucket_public_access_block.reports.block_public_policy,
      aws_s3_bucket_public_access_block.reports.ignore_public_acls,
      aws_s3_bucket_public_access_block.reports.restrict_public_buckets,
    ])
    error_message = "All public access must be blocked."
  }
  assert {
    condition     = aws_scheduler_schedule.report["daily"].target[0].input == "{\"duration\":\"24h\",\"schedule_name\":\"daily\",\"scheduled_time\":\"<aws.scheduler.scheduled-time>\"}"
    error_message = "Scheduler only replaces its placeholder when < and > are not escaped."
  }
  assert {
    condition     = aws_lambda_function.report.environment[0].variables["CWREPORT_NOTIFICATION_ENABLED"] == "false"
    error_message = "Email must be off by default."
  }
  assert {
    condition     = !contains([for s in local.lambda_statements : s.Sid], "SendReports")
    error_message = "The function must not be able to send email by default."
  }
}

run "email_kms_and_several_schedules" {
  command = plan

  variables {
    kms_key_arn = "arn:aws:kms:us-east-1:111122223333:key/example"
    schedules = {
      weekly  = { expression = "cron(0 8 ? * MON *)", duration = "7d" }
      monthly = { expression = "cron(0 9 1 * ? *)", duration = "30d", enabled = false }
    }
    email = {
      enabled    = true
      sender     = "reports@example.com"
      recipients = ["a@example.com", "b@example.com"]
    }
  }

  assert {
    condition     = length(aws_scheduler_schedule.report) == 2 && aws_scheduler_schedule.report["monthly"].state == "DISABLED"
    error_message = "Each entry must create one schedule."
  }
  assert {
    condition     = aws_lambda_function.report.environment[0].variables["CWREPORT_RECIPIENTS"] == "a@example.com,b@example.com"
    error_message = "Recipients must reach the function."
  }
  assert {
    condition     = length(setsubtract(["SendReports", "UseReportKey"], [for s in local.lambda_statements : s.Sid])) == 0
    error_message = "Email and KMS need their own permissions."
  }
}

run "rejects_email_without_recipients" {
  command = plan
  variables {
    email = { enabled = true, sender = "reports@example.com" }
  }
  expect_failures = [var.email]
}

run "rejects_bad_schedule" {
  command = plan
  variables {
    schedules = { daily = { expression = "every day", duration = "24h" } }
  }
  expect_failures = [var.schedules]
}
