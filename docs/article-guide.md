# Article guide

Working notes for the article *"Automating AWS CloudWatch Monitoring Reports Using Python, Boto3 and
AWS Lambda"*. Everything below comes from this repository or the linked AWS documentation. Sections
marked **To fill in** need your own results from a real AWS account.

## 1. The problem

- Dashboards need an AWS sign-in; customers, auditors and managers often do not have one.
- CloudWatch keeps 1-minute data for 15 days, 5-minute data for 63 days and 1-hour data for 455 days. A
  saved report outlives that.
- Manual screenshots are slow, and their time ranges are not consistent.

## 2. The original version and its limits

The first version (commit `6c2a4e4`) was a script of 66 lines. It read each JSON file in `Source/`, called
`GetMetricWidgetImage` and saved a PNG. The idea was sound, but:

| Limit | Consequence |
|---|---|
| `requirements.txt` was a list of all packages on an Ubuntu desktop, including `python-apt` and `ufw` | `pip install -r requirements.txt` could not work elsewhere |
| File names contained `:` | Not allowed on Windows |
| The first error stopped the script | One wrong widget meant no further graphs |
| JSON was sent without a check | Mistakes appeared only as AWS errors |
| No setting for Region, profile, time range or period | Every change meant editing files |
| Only images | Missing data and zero could not be told apart |
| No tests, schedule or delivery | A person had to run it and send the result |

`python main.py` and existing widget files still work in the new version.

## 3. Architecture

Use the diagrams in the [README](../README.md#architecture) and in [architecture.md](architecture.md).
Decisions worth explaining:

1. The command line, demo mode and Lambda share one pipeline.
2. Images and statistics come from two different APIs.
3. All relative times are resolved once at the start.
4. The run ID comes from the planned time, so a repeated event does not create a second report.
5. Placeholders are skipped, so samples never cause charges.

## 4. The CloudWatch APIs

| | `GetMetricWidgetImage` | `GetMetricData` |
|---|---|---|
| Input | One widget definition as a JSON string | A list of metric queries |
| Output | A PNG image | Timestamps and values |
| Limit per call | 100 metrics, 100 KB | 500 queries, 100,800 datapoints |
| Default quota | 20 requests per second and Region | 500 requests per second and Region |
| Free tier | Not included | Not included |
| IAM resource | `*` | `*` |

Sources:
[GetMetricWidgetImage](https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/API_GetMetricWidgetImage.html),
[widget structure](https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/CloudWatch-Metric-Widget-Structure.html),
[GetMetricData](https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/API_GetMetricData.html),
[quotas](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch_limits.html).

## 5. Code snippets

Request an image and check what comes back (`src/metric_exporter.py`):

```python
def _fetch_image(client: Any, definition: dict[str, Any]) -> bytes:
    response = client.get_metric_widget_image(
        MetricWidget=json.dumps(definition), OutputFormat="png"
    )
    image = response.get("MetricWidgetImage", b"")
    if not image.startswith(PNG_SIGNATURE):
        raise ValueError("CloudWatch did not return a PNG image")
    return image
```

Never ask for a finer period than CloudWatch still stores (`src/metric_exporter.py`):

```python
def usable_period(period: int, start: datetime, now: datetime) -> int:
    """Raise the period to the finest resolution CloudWatch still keeps for ``start``."""
    age = now - start
    if age > timedelta(days=63):
        finest = 3600
    elif age > timedelta(days=15):
        finest = 300
    elif age > timedelta(hours=3):
        finest = 60
    else:
        return period
    return math.ceil(period / finest) * finest
```

Let Boto3 handle throttling (`src/aws_client.py`):

```python
# "standard" mode retries throttling, 5xx and connection errors with
# exponential backoff and jitter.
self._config = Config(
    retries={"mode": "standard", "total_max_attempts": settings.max_attempts},
    connect_timeout=10,
    read_timeout=30,
)
```

Recognise an event that was already handled (`src/s3_uploader.py`):

```python
def is_run_complete(client: Any, settings: Settings, prefix: str) -> bool:
    """True when an earlier invocation already delivered this scheduled run."""
    try:
        client.head_object(Bucket=settings.bucket_name, Key=prefix + MARKER_NAME)
    except ClientError as error:
        if error_code(error) in ("404", "NoSuchKey", "NotFound"):
            return False
        raise
    return True
```

Pass the planned time from the schedule to the function (`infrastructure/terraform/scheduler.tf`):

```hcl
input = replace(replace(jsonencode({
  schedule_name  = each.key
  scheduled_time = "<aws.scheduler.scheduled-time>"
  duration       = each.value.duration
}), "\\u003c", "<"), "\\u003e", ">")
```

The last one is a good detail to explain: Terraform's `jsonencode()` turns `<` into `\u003c`, and
Scheduler only replaces the literal text.

## 6. Steps for the reader

1. Install and run the demo: [README](../README.md#installation).
2. Edit one widget, then use `--validate`, `--dry-run` and a real run.
3. Read the HTML and PDF reports.
4. Optional: build the package and deploy with Terraform: [deployment.md](deployment.md).
5. Remove the resources: [deployment.md](deployment.md#clean-up).

## 7. Security points

- Local runs use profiles and Lambda uses a role; no keys are stored.
- Only two read actions need a wildcard resource, as the CloudWatch permissions reference states.
- The bucket is private, encrypted and TLS-only, and its reports expire.
- A presigned link works for anyone who has it.
- Reports contain resource names. Check every screenshot before you publish it.

## 8. Estimating cost

```text
monthly cost = metrics × Regions × runs per month × (image price + data price) / 1,000
```

Example with the prices for US East (N. Virginia) from the public AWS price list of 17 December 2026
($0.02 and $0.01 per 1,000 metrics): 36 metrics × 1 Region × 30 runs × $0.03 / 1,000 = $0.0324 per month.

This is a calculation, not a bill. For the article, compare it with AWS Cost Explorer after a few days:
filter by the service *CloudWatch* and group by *usage type*. The relevant types contain `GMWI-Metrics` and
`GMD-Metrics`. Add Lambda, S3 and any log charges.

## 9. Challenges to mention

- Metrics that exist only when something happens look like missing data.
- Lambda needs Linux wheels for its own Python version and architecture, whatever computer builds them.
- Scheduler and asynchronous Lambda invocations can deliver an event twice.
- A link signed with temporary credentials expires with them.
- SES starts in a sandbox that only reaches verified addresses.

## 10. Screenshots to take in a real account

Hide account IDs, resource names, email addresses and links before publishing.

- [ ] A CloudWatch graph and its **Source** tab
- [ ] `aws sts get-caller-identity` with the account ID hidden
- [ ] `python main.py --validate` and `--dry-run` with real widgets
- [ ] A real run in the terminal with its summary line
- [ ] The same graph in the console and in the report, side by side
- [ ] First page of the PDF report and the HTML report
- [ ] A widget that failed, shown in a partial report
- [ ] `terraform plan` summary
- [ ] The Lambda function with its runtime, memory and timeout
- [ ] The schedule with its time zone and next runs
- [ ] The log of a scheduled run, including the `REPORT` line
- [ ] The report folder in S3 and the blocked public access setting
- [ ] The email with its attachment
- [ ] The CloudWatch charges in Cost Explorer

## 11. Measurements to take

**To fill in.** No measurements from AWS exist in this repository.

| Measurement | How | Result |
|---|---|---|
| Time for 10, 25 and 50 graphs | `time python main.py ...`, three runs each | |
| Time per image and per `GetMetricData` call | Timestamps in the log | |
| Lambda duration and maximum memory | `REPORT` line in the log | |
| Cold start | `Init Duration` in the `REPORT` line | |
| Effect of 512, 1,024 and 2,048 MB | Same event, different `lambda_memory_mb` | |
| Size of the reports | `ls -lh Output` | |
| Actual cost | Cost Explorer after several days | |
| Time for the manual process | Time yourself once, honestly | |

## 12. Lessons to write down

**To fill in** after you have used it:

- What did not work the first time, and what was the fix?
- Which metrics surprised you with missing data?
- Did the values in the report match the console?
- Which defaults did you change, and why?
- What did readers of the reports ask for?
- What would you do differently?
