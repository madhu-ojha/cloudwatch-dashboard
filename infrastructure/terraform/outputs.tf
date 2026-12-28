output "function_name" {
  description = "Name of the report function."
  value       = aws_lambda_function.report.function_name
}

output "report_bucket" {
  description = "Private bucket that stores the reports."
  value       = aws_s3_bucket.reports.bucket
}

output "report_location" {
  description = "Where the reports of this environment are stored."
  value       = "s3://${aws_s3_bucket.reports.bucket}/${local.report_prefix}${var.environment}/"
}

output "schedules" {
  description = "Schedule expressions by name."
  value       = { for name, schedule in aws_scheduler_schedule.report : name => schedule.schedule_expression }
}

output "log_group" {
  description = "Log group of the report function."
  value       = aws_cloudwatch_log_group.report.name
}

output "failure_queue_url" {
  description = "Queue that receives events for which no report was delivered."
  value       = aws_sqs_queue.failures.url
}

output "manual_run_command" {
  description = "Starts one report without waiting for the schedule."
  value       = "aws lambda invoke --function-name ${aws_lambda_function.report.function_name} --region ${var.aws_region} --cli-binary-format raw-in-base64-out --payload '{\"duration\":\"24h\"}' response.json"
}
