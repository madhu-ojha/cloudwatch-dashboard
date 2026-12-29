# Deployment with Terraform

This is optional. It creates a Lambda function that writes reports to a private S3 bucket on a
schedule and can send them by email.

**These steps create billable resources in your AWS account.**

## What is created

- Lambda function, its execution role and its log group
- Private S3 bucket with encryption, public access block, TLS-only policy and expiry rule
- One EventBridge schedule per entry in `schedules`, a schedule group and an execution role
- SQS queue for failed events

## 1. Prepare the widgets

The package contains your `Source/` folder. Replace the placeholders, delete unused samples and run:

```bash
python main.py --validate
```

If `config/config.yaml` exists, it is packaged too. The Terraform variables take precedence over it
for the project, environment, Regions, time zone, S3 and email settings.

## 2. Build the package

```bash
python scripts/build_lambda.py
```

The script downloads prebuilt Linux wheels, so it works on Linux, macOS and Windows without Docker.
It creates `build/lambda.zip` for Python 3.13 on arm64. For another target, use matching values here
and in `terraform.tfvars`:

```bash
python scripts/build_lambda.py --architecture x86_64 --python-version 3.12
```

```hcl
lambda_architecture = "x86_64"
lambda_runtime      = "python3.12"
```

**Build again after every change** to the code, the widgets or the configuration. Terraform notices
the new file.

## 3. Deploy

```bash
cd infrastructure/terraform
cp terraform.tfvars.example terraform.tfvars
terraform init
terraform fmt -check
terraform validate
terraform plan -out=report.tfplan
terraform apply report.tfplan
```

Review the plan before you apply it. Terraform keeps its state in a local file by default. For a team,
configure a remote backend with encryption and locking.

## 4. Test

`terraform output manual_run_command` prints a command that starts one report. Then check:

```bash
aws logs tail "$(terraform output -raw log_group)" --since 15m
aws s3 ls "$(terraform output -raw report_location)" --recursive
```

The function accepts these optional event fields:

| Field | Example | Meaning |
|---|---|---|
| `duration` | `"7d"` | Time range |
| `services` | `["ec2", "rds"]` | Only these folders |
| `schedule_name` | `"daily"` | First part of the run ID |
| `scheduled_time` | `"2026-01-15T07:00:00Z"` | End of the time range |

## Schedules

```hcl
schedule_timezone = "Asia/Kathmandu"
schedules = {
  daily   = { expression = "cron(0 7 * * ? *)", duration = "24h" }
  weekly  = { expression = "cron(0 8 ? * MON *)", duration = "7d" }
  monthly = { expression = "cron(0 9 1 * ? *)", duration = "30d" }
}
```

- Use `?` for either the day of the month or the day of the week.
- In time zones with daylight saving time, a schedule inside the skipped hour does not run that day.
- `enabled = false` pauses a schedule.

## Email

1. In the SES console, verify the sender address or its domain **in the Region you will use**.
   Identities and sending limits are separate for each Region.
2. New accounts start in the SES sandbox. There you can only send **to** verified addresses, at most
   200 messages in 24 hours and one per second.
   [Request production access](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html)
   to write to others.
3. Enable it in `terraform.tfvars`:

   ```hcl
   email = {
     enabled    = true
     sender     = "reports@example.com"
     recipients = ["team@example.com"]
     ses_region = "us-east-1"
   }
   ```

The PDF is attached up to 10 MB (`notification.max_attachment_mb`). SES accepts 40 MB per message after
encoding, but many mail servers accept less.

`presigned_urls = true` adds temporary download links. A link created by Lambda stops working when the
role's temporary credentials expire, even if its configured expiry is later.

## Timeouts, memory and retries

| Setting | Default | Notes |
|---|---|---|
| `lambda_timeout_seconds` | 300 | At most 1,800. Collection stops 45 seconds earlier |
| `lambda_memory_mb` | 512 | Also determines the CPU share |
| Scheduler retries | 3 within 1 hour | If the function cannot be invoked |
| Lambda retries | 1 within 1 hour | If the function reports an error |

Failed events go to the queue shown by `terraform output failure_queue_url`. Nothing watches it, so
consider an alarm on its `ApproximateNumberOfMessagesVisible` metric.

## Clean up

```bash
terraform destroy
```

S3 does not delete a bucket that still has objects, so this stops with `BucketNotEmpty` after the first
report. Choose one:

- **Keep the reports:** copy them first with
  `aws s3 sync "s3://$(terraform output -raw report_bucket)" ./report-archive`.
- **Delete everything:** set `force_destroy_bucket = true`, run `terraform apply`, then
  `terraform destroy`. This removes all reports permanently.

SES identities are not managed here and remain in your account.
