variable "aws_region" {
  description = "Region in which the function, schedules and bucket are created."
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Short name used in resource names. Lowercase letters, digits and hyphens."
  type        = string
  default     = "cloudwatch-report"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,24}$", var.project_name))
    error_message = "Use 2 to 25 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "environment" {
  description = "Environment name, shown in reports and used in resource names and S3 paths."
  type        = string
  default     = "demo"

  validation {
    condition     = can(regex("^[a-z0-9-]{1,12}$", var.environment))
    error_message = "Use 1 to 12 lowercase letters, digits or hyphens."
  }
}

variable "report_title" {
  description = "Project name shown in the reports."
  type        = string
  default     = "AWS Infrastructure Monitoring"
}

variable "monitored_regions" {
  description = "Regions from which metrics are read. Empty means aws_region only."
  type        = list(string)
  default     = []
}

variable "report_timezone" {
  description = "IANA time zone used inside the reports."
  type        = string
  default     = "UTC"
}

variable "schedules" {
  description = "Schedules by name. 'duration' is the time range of the report, such as 24h or 7d."
  type = map(object({
    expression = string
    duration   = string
    enabled    = optional(bool, true)
  }))
  default = {
    daily = {
      expression = "cron(0 7 * * ? *)"
      duration   = "24h"
    }
  }

  validation {
    condition = alltrue([
      for name, schedule in var.schedules :
      can(regex("^[a-z0-9-]{1,20}$", name)) &&
      can(regex("^(cron|rate|at)\\(.+\\)$", schedule.expression)) &&
      can(regex("^[0-9]+[mhdw]$", schedule.duration))
    ])
    error_message = "Names use lowercase letters, digits and hyphens; expressions use cron(...), rate(...) or at(...); durations look like 90m, 24h, 7d or 2w."
  }
}

variable "schedule_timezone" {
  description = "IANA time zone in which the schedule expressions are evaluated."
  type        = string
  default     = "UTC"
}

variable "lambda_package_path" {
  description = "Zip file created by scripts/build_lambda.py."
  type        = string
  default     = "../../build/lambda.zip"
}

variable "lambda_runtime" {
  description = "Must match --python-version of the build script."
  type        = string
  default     = "python3.13"
}

variable "lambda_architecture" {
  description = "Must match --architecture of the build script."
  type        = string
  default     = "arm64"

  validation {
    condition     = contains(["arm64", "x86_64"], var.lambda_architecture)
    error_message = "Use arm64 or x86_64."
  }
}

variable "lambda_memory_mb" {
  description = "Function memory in MB. CPU share grows with memory."
  type        = number
  default     = 512

  validation {
    condition     = var.lambda_memory_mb >= 256 && var.lambda_memory_mb <= 10240
    error_message = "Use 256 to 10240 MB."
  }
}

variable "lambda_timeout_seconds" {
  description = "Function timeout. The function stops collecting 45 seconds earlier to deliver what it has."
  type        = number
  default     = 300

  validation {
    condition     = var.lambda_timeout_seconds >= 90 && var.lambda_timeout_seconds <= 1800
    error_message = "Use 90 to 1800 seconds, the Lambda maximum."
  }
}

variable "log_retention_days" {
  description = "Retention of the function's log group."
  type        = number
  default     = 30
}

variable "report_bucket_name" {
  description = "Name of the report bucket. Empty generates one that contains the account ID."
  type        = string
  default     = ""
}

variable "report_retention_days" {
  description = "Days after which S3 deletes a report."
  type        = number
  default     = 90

  validation {
    condition     = var.report_retention_days >= 1
    error_message = "Use at least 1 day."
  }
}

variable "kms_key_arn" {
  description = "KMS key for the bucket. Empty uses S3 managed keys (SSE-S3)."
  type        = string
  default     = ""
}

variable "force_destroy_bucket" {
  description = "Let 'terraform destroy' delete a bucket that still contains reports."
  type        = bool
  default     = false
}

variable "email" {
  description = "Optional SES notification. The sender must already be verified in ses_region."
  type = object({
    enabled        = optional(bool, false)
    sender         = optional(string, "")
    recipients     = optional(list(string), [])
    ses_region     = optional(string, "")
    presigned_urls = optional(bool, false)
  })
  default = {}

  validation {
    condition     = !var.email.enabled || (var.email.sender != "" && length(var.email.recipients) > 0)
    error_message = "Email needs a sender and at least one recipient."
  }
}

variable "tags" {
  description = "Additional tags for all resources."
  type        = map(string)
  default     = {}
}
