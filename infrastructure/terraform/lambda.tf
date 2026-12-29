resource "aws_cloudwatch_log_group" "report" {
  name              = "/aws/lambda/${local.name}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "report" {
  function_name    = local.name
  description      = "Creates CloudWatch monitoring reports"
  role             = aws_iam_role.lambda.arn
  filename         = var.lambda_package_path
  source_code_hash = filebase64sha256(var.lambda_package_path)
  handler          = "lambda_function.lambda_handler"
  runtime          = var.lambda_runtime
  architectures    = [var.lambda_architecture]
  memory_size      = var.lambda_memory_mb
  timeout          = var.lambda_timeout_seconds

  environment {
    variables = merge(
      {
        CWREPORT_PROJECT_NAME = var.report_title
        CWREPORT_ENVIRONMENT  = var.environment
        CWREPORT_REGIONS      = join(",", length(var.monitored_regions) > 0 ? var.monitored_regions : [var.aws_region])
        CWREPORT_TIMEZONE     = var.report_timezone
        CWREPORT_UPLOAD_TO_S3 = "true"
        CWREPORT_BUCKET_NAME  = aws_s3_bucket.reports.bucket
        CWREPORT_PREFIX       = local.report_prefix
        # Explicit, so that a packaged configuration file cannot turn email on.
        CWREPORT_NOTIFICATION_ENABLED = tostring(var.email.enabled)
      },
      var.kms_key_arn == "" ? {} : { CWREPORT_KMS_KEY_ID = var.kms_key_arn },
      !var.email.enabled ? {} : {
        CWREPORT_SENDER         = var.email.sender
        CWREPORT_RECIPIENTS     = join(",", var.email.recipients)
        CWREPORT_SES_REGION     = local.ses_region
        CWREPORT_PRESIGNED_URLS = tostring(var.email.presigned_urls)
      },
    )
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.report.name
  }

  depends_on = [aws_iam_role_policy.lambda]
}

# Scheduler invokes the function asynchronously, so Lambda handles errors and retries.
resource "aws_lambda_function_event_invoke_config" "report" {
  function_name                = aws_lambda_function.report.function_name
  maximum_retry_attempts       = 1
  maximum_event_age_in_seconds = 3600

  destination_config {
    on_failure {
      destination = aws_sqs_queue.failures.arn
    }
  }
}
