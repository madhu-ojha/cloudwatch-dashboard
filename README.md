# CloudWatch automated reporting

Turn Amazon CloudWatch metric widgets into PNG graphs and shareable HTML and PDF reports, from your
own computer or on a schedule with AWS Lambda.

![Sample graph with synthetic data](docs/examples/images/alb-target-response-time.png)

*Sample output from demo mode. All data in it is synthetic.*

## The problem

CloudWatch dashboards are good for people who are signed in to AWS. They are less useful when you
need a weekly report for a customer, evidence for an audit, or a record of last month that outlives
the metric retention period. Taking screenshots by hand is slow, and it is easy to miss a graph or
pick the wrong time range.

This project keeps the graph definitions in version-controlled JSON files and produces the same
report every time.

**Who it is for:** DevOps engineers, cloud engineers, SREs and other AWS practitioners who know
basic Python and AWS.

## Features

- Exports any metric widget JSON through the CloudWatch `GetMetricWidgetImage` API
- PNG files, a self-contained HTML report and a PDF report with page numbers
- Minimum, mean, maximum and latest values from `GetMetricData`, with missing data shown as missing
- Several Regions in one run, named AWS profiles and configurable time zones
- `--validate`, `--dry-run` and `--demo` modes that never call AWS
- One failing widget does not stop the others; exit codes distinguish full and partial success
- Optional upload to a private S3 bucket and optional email through Amazon SES, both off by default
- Optional scheduled execution with EventBridge Scheduler and Lambda, deployed with Terraform
- 21 sample widgets for EC2, RDS, Lambda, ECS and Application Load Balancer

## Architecture

```mermaid
flowchart LR
    subgraph triggers [Start]
        CLI["Command line<br/>main.py"]
        SCH["EventBridge Scheduler"] --> LAM["AWS Lambda<br/>lambda_function.py"]
    end
    CLI --> RUN["Shared pipeline<br/>src/runner.py"]
    LAM --> RUN
    SRC["Widget files<br/>Source/*.json"] --> RUN
    RUN <-->|images and datapoints| CW["Amazon CloudWatch"]
    RUN --> REP["PNG, HTML and PDF"]
    REP --> OUT["Output folder"]
    REP -.->|optional| S3["Private S3 bucket"]
    REP -.->|optional| SES["Amazon SES email"]
    LAM -.->|failed events| SQS["SQS queue"]
```

[docs/architecture.md](docs/architecture.md) explains the design decisions.

## Repository structure

```text
main.py                  Command line
lambda_function.py       Lambda handler
src/
  config.py              Settings and their validation
  widget_loader.py       Finds and validates widget files
  metric_exporter.py     Calls CloudWatch
  report_model.py        Report content shared by all formats
  html_report.py         HTML output
  pdf_report.py          PDF output
  report_generator.py    Writes the files
  s3_uploader.py         Optional S3 upload
  email_notifier.py      Optional SES email
  runner.py              The pipeline that connects these steps
  demo.py                Synthetic data for demo mode
  aws_client.py          Boto3 clients and error messages
  logger.py              Logging setup
config/                  Example configuration
Source/                  Widget files, one folder per service
Output/                  Generated reports (ignored by Git)
scripts/build_lambda.py  Builds the Lambda package
infrastructure/terraform Optional AWS deployment
docs/                    Guides, IAM examples and sample output
tests/                   Test suite (no AWS account needed)
```

## Prerequisites

- Python 3.10 or later
- For live reports: an AWS account and credentials with the [permissions below](#required-iam-permissions)
- For the optional deployment: Terraform 1.7 or later and the AWS CLI

## Installation

Linux and macOS:

```bash
git clone https://github.com/madhu-ojha/cloudwatch-dashboard.git
cd cloudwatch-dashboard
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows (PowerShell):

```powershell
git clone https://github.com/madhu-ojha/cloudwatch-dashboard.git
cd cloudwatch-dashboard
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Try it without AWS

```bash
python main.py --demo
```

This writes graphs, an HTML report and a PDF report to `Output/`. It uses no credentials and no
network connection. The data is invented, and every graph and report says so.
[docs/examples](docs/examples) contains a finished sample.

## Create a real report

1. **Sign in to AWS.** The tool uses the standard Boto3 credential chain, so anything that works
   for the AWS CLI works here:

   ```bash
   aws configure sso                      # or: aws configure
   aws sts get-caller-identity --profile development
   ```

2. **Edit the widgets.** Replace the placeholders in [Source/](Source/README.md), for example
   `your-instance-id`. Widgets that still contain a placeholder are skipped.

3. **Check, preview and run:**

   ```bash
   python main.py --validate
   python main.py --dry-run --profile development --region us-east-1
   python main.py --profile development --region us-east-1
   ```

`python main.py` without options works as it always has: it exports the widgets in `Source/` to
`Output/` with your default profile and Region.

## Command-line examples

```bash
python main.py --help
python main.py --region us-east-1 --region ap-south-1   # several Regions
python main.py --duration 24h                           # also 90m, 7d, 2w
python main.py --service ec2                            # one folder of Source/
python main.py --format pdf                             # png, html or pdf; repeatable
python main.py --timezone Asia/Kathmandu --period 300
python main.py --no-statistics                          # graphs only, no GetMetricData calls
python main.py --config config/config.example.yaml
python main.py --upload-s3                              # needs storage.bucket_name
python main.py --send-email                             # needs notification settings
```

| Exit code | Meaning |
|---|---|
| 0 | Everything succeeded |
| 1 | Failure: no graph was exported, or credentials were not usable |
| 2 | Invalid arguments, configuration or widget files, or nothing to export |
| 3 | Partial success: a report exists, but a widget, upload or email failed |

## Configuration

Copy the example and edit it. `config/config.yaml` is loaded automatically and ignored by Git.

```bash
cp config/config.example.yaml config/config.yaml        # PowerShell: copy
```

**Precedence**, from lowest to highest: built-in defaults, configuration file, environment
variables, command-line options.

The time range, period, size and time zone settings replace the values in *every* widget file. Leave
them out to keep what each widget says. If neither is set, CloudWatch's own defaults apply (the last
3 hours, 300 seconds).

| YAML setting | Environment variable | Option | Default |
|---|---|---|---|
| `project.name` | `CWREPORT_PROJECT_NAME` | | AWS Infrastructure Monitoring |
| `project.environment` | `CWREPORT_ENVIRONMENT` | | `default` |
| `aws.regions` | `CWREPORT_REGIONS` | `--region` | Region of your profile |
| `aws.profile` | `CWREPORT_PROFILE` | `--profile` | Boto3 default |
| `aws.max_attempts` | `CWREPORT_MAX_ATTEMPTS` | | 5 |
| `report.duration_hours` | `CWREPORT_DURATION_HOURS` | `--duration` | Per widget |
| `report.timezone` | `CWREPORT_TIMEZONE` | `--timezone` | Per widget; UTC in reports |
| `report.period` | `CWREPORT_PERIOD` | `--period` | Per widget |
| `report.width`, `report.height` | `CWREPORT_WIDTH`, `CWREPORT_HEIGHT` | | Per widget |
| `report.default_statistic` | `CWREPORT_DEFAULT_STATISTIC` | | `Average` |
| `report.formats` | `CWREPORT_FORMATS` | `--format` | png, html, pdf |
| `report.include_statistics` | `CWREPORT_INCLUDE_STATISTICS` | `--no-statistics` | true |
| `report.services` | `CWREPORT_SERVICES` | `--service` | All |
| `paths.source_dir` | `CWREPORT_SOURCE_DIR` | `--source-dir` | `Source` |
| `paths.output_dir` | `CWREPORT_OUTPUT_DIR` | `--output-dir` | `Output` |
| `storage.upload_to_s3` | `CWREPORT_UPLOAD_TO_S3` | `--upload-s3` | false |
| `storage.bucket_name` | `CWREPORT_BUCKET_NAME` | | |
| `storage.prefix` | `CWREPORT_PREFIX` | | `reports/` |
| `storage.bucket_region` | `CWREPORT_BUCKET_REGION` | | Region of your profile |
| `storage.kms_key_id` | `CWREPORT_KMS_KEY_ID` | | SSE-S3 encryption |
| `storage.presigned_urls` | `CWREPORT_PRESIGNED_URLS` | | false |
| `storage.presigned_url_expiry_seconds` | `CWREPORT_PRESIGNED_URL_EXPIRY_SECONDS` | | 3600 |
| `notification.enabled` | `CWREPORT_NOTIFICATION_ENABLED` | `--send-email` | false |
| `notification.sender` | `CWREPORT_SENDER` | | |
| `notification.recipients` | `CWREPORT_RECIPIENTS` | | |
| `notification.ses_region` | `CWREPORT_SES_REGION` | | Region of your profile |
| `notification.attach_pdf` | `CWREPORT_ATTACH_PDF` | | true |
| `notification.max_attachment_mb` | `CWREPORT_MAX_ATTACHMENT_MB` | | 10 |
| `logging.level` | `CWREPORT_LOG_LEVEL` | `--log-level` | INFO |

Lists in environment variables are separated by commas. `CWREPORT_CONFIG` names a configuration
file, like `--config`. [.env.example](.env.example) shows the variables; it is not loaded
automatically.

## Add your own widgets

1. In the CloudWatch console, open a metric graph and choose the **Source** tab.
2. Save the JSON in `Source/<service>/<name>.json`.
3. Optionally add a `"description"`, which appears in the report.
4. Run `python main.py --validate`.

```json
{
  "title": "Queue depth",
  "description": "Messages waiting to be processed.",
  "metrics": [["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", "orders"]],
  "stat": "Maximum",
  "period": 300
}
```

A widget with a top-level `"region"` is exported from that Region only. [Source/README.md](Source/README.md)
describes the samples and which metrics need extra setup.

## Required IAM permissions

| Use | Actions | Example policy |
|---|---|---|
| Local reports | `cloudwatch:GetMetricWidgetImage`, `cloudwatch:GetMetricData` | [local-policy.json](docs/iam/local-policy.json) |
| Lambda | The above plus access to the bucket, its log group and the failure queue | [lambda-policy.json](docs/iam/lambda-policy.json) |

The two CloudWatch actions need `"Resource": "*"` because AWS defines no resource type that would
limit them to individual metrics. The
[CloudWatch permissions reference](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/permissions-reference-cw.html)
tells you to use a wildcard for them, and the
[service authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazoncloudwatch.html)
lists the details. Both actions only read data. If you have no `GetMetricData` permission, graphs
are still exported and the report says that data availability is unknown.

## Run it on a schedule

```bash
python scripts/build_lambda.py
cd infrastructure/terraform
cp terraform.tfvars.example terraform.tfvars
terraform init
terraform plan
terraform apply
```

`terraform apply` creates billable AWS resources. Read [docs/deployment.md](docs/deployment.md)
first; it covers packaging, permissions, testing and email.

Schedules are entries in `terraform.tfvars`:

| Frequency | `expression` | `duration` |
|---|---|---|
| Daily at 07:00 | `cron(0 7 * * ? *)` | `24h` |
| Mondays at 08:00 | `cron(0 8 ? * MON *)` | `7d` |
| First day of the month at 09:00 | `cron(0 9 1 * ? *)` | `30d` |

`schedule_timezone` sets the time zone of the expressions, for example `Asia/Kathmandu`.

## Security

- No credentials in code or configuration. The configuration loader refuses files that contain
  access key settings.
- The Terraform bucket is private, encrypted and only reachable over TLS, and reports expire.
- Presigned links are temporary, off by default and never logged. **Anyone who has a link can open
  the report until it expires**, so choose a short expiry.
- Text in HTML reports is escaped, and a content security policy blocks scripts and external content.
- AWS account IDs in error messages are masked in logs and reports. Resource names in graphs are not:
  treat reports as internal documents.
- `Output/`, `.env`, `config/config.yaml`, `*.tfvars` and Terraform state are ignored by Git.

## Cost

Both CloudWatch APIs are charged for every *metric* requested, and
[the CloudWatch free tier excludes them](https://aws.amazon.com/cloudwatch/pricing/). The public AWS
price list of 17 December 2026 gives these prices for US East (N. Virginia):

| API | Price per 1,000 metrics |
|---|---|
| `GetMetricWidgetImage` | $0.02 |
| `GetMetricData` | $0.01 |

```text
monthly cost = metrics × Regions × runs per month × ($0.02 + $0.01) / 1,000
```

All 21 samples together contain 36 metrics. One Region and 30 daily runs come to
36 × 1 × 30 × $0.03 / 1,000 = **about $0.03 per month**. `--no-statistics` removes the
`GetMetricData` part. Lambda, S3, SES, SQS, EventBridge Scheduler and CloudWatch Logs are billed
separately. Check current prices for your Region before you rely on these numbers.

## Remove the AWS resources

```bash
cd infrastructure/terraform
terraform destroy
```

This fails while the bucket contains reports, which protects them from being deleted by accident.
[docs/deployment.md](docs/deployment.md#clean-up) explains the options.

## Known limitations

- CloudWatch accepts 100 metrics and 100 KB per graph and 20 `GetMetricWidgetImage` requests per
  second. Widgets are exported one after another.
- `GetMetricWidgetImage` is not available in the AWS GovCloud (US) Regions.
- A monthly schedule covers the last 30 days, not the calendar month.
- PDF text is limited to Western European characters. Others, such as Devanagari, appear as `?`.
  The HTML report shows every character.
- Demo mode draws every widget as a line chart and does not evaluate metric math.
- Email recipients can see each other's addresses.

## Troubleshooting

See [docs/troubleshooting.md](docs/troubleshooting.md). Start with `python main.py --validate` and
`--log-level DEBUG`.

## Ideas for later

- Widgets loaded from S3, so that Lambda does not need a new package after each change
- Calendar-aligned periods, such as "last month"
- Comparison with the previous period
- Fonts for other scripts in PDF reports

## Contributing

Issues and pull requests are welcome.

```bash
pip install -r requirements-dev.txt
ruff check . && ruff format --check .
pytest --cov
cd infrastructure/terraform && terraform fmt -check -recursive && terraform init -backend=false && terraform validate && terraform test
```

- Tests must run without AWS credentials or network access.
- Use placeholders in samples. Never commit real resource names, account IDs or reports.
- Check AWS behaviour against the official documentation and link to it when it is not obvious.

## License

No license has been chosen yet. Until there is one, default copyright applies.
