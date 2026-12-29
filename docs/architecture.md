# Architecture

## One pipeline, three entry points

`src/runner.py` contains the whole process. The command line, demo mode and Lambda only prepare its
input, so a fix or a feature reaches all three.

```mermaid
sequenceDiagram
    participant E as Entry point
    participant R as runner.py
    participant C as CloudWatch
    participant D as S3 and SES
    E->>R: settings, clients, end of the time range
    R->>R: load and validate widget files
    R->>R: plan one job per widget and Region
    loop every job
        R->>C: GetMetricWidgetImage
        C-->>R: PNG image
        R->>C: GetMetricData
        C-->>R: datapoints
    end
    R->>R: write PNG, HTML and PDF
    R-->>D: upload and send email, if enabled
    R-->>E: report with its status
```

| Entry point | CloudWatch client | Files |
|---|---|---|
| `main.py` | Boto3 with your profile | `Output/`, kept |
| `main.py --demo` | `src/demo.py`, offline | `Output/`, kept |
| `lambda_function.py` | Boto3 with the execution role | Temporary folder in `/tmp`, removed after the run |

## Decisions

**Images and numbers come from different APIs.** `GetMetricWidgetImage` returns only a picture.
Reading numbers from a picture would be guesswork, so all statistics come from `GetMetricData` with
the same metric, period and time range. The two calls are separate, so a datapoint that arrives
between them can appear in one and not in the other.

**Relative times become absolute.** `-PT3H` is resolved once per run. Otherwise the first and the
last graph of a long run would cover different ranges.

**Missing data is not zero.** Some metrics, such as `HTTPCode_ELB_5XX_Count`, are published only when
an event occurs. The report says "No data" and never fills in a zero.

**The report describes collection, not health.** It has no thresholds, so it does not say whether a
value is good or bad.

**The period follows CloudWatch retention.** CloudWatch keeps 1-minute data for 15 days, 5-minute data
for 63 days and 1-hour data for 455 days. A period that is too fine for the start of the range returns
nothing, so it is raised and the change is logged.

**Placeholders are skipped.** The samples would otherwise cause charges for empty graphs.

**Few dependencies.** HTML is built with the standard library and the PDF with ReportLab, which needs
no browser or system package. Demo graphs use Pillow, which ReportLab installs anyway. The Lambda
package is about 27 MB zipped; the limit for direct upload is 50 MB.

## Errors

| Problem | Effect |
|---|---|
| Throttling, 5xx or connection errors | Retried by Boto3's `standard` mode with exponential backoff |
| One widget or its JSON file fails | Recorded as failed; the rest continue |
| `GetMetricData` fails | The graph is kept and data availability is reported as unknown |
| Credentials rejected in one Region | The other widgets of that Region are not attempted |
| No credentials at all | The run stops at once |
| S3 or SES fails | Files stay in `Output/`; the run is reported as partial |

## Scheduled runs

EventBridge Scheduler and asynchronous Lambda invocations deliver events *at least once*, so the
same event can arrive twice. The schedule passes its planned time to the function, which derives the
run ID, time range and S3 path from it:

- A retry writes to the same path instead of creating a second report.
- After delivery the function stores an empty `_complete` object. An event for a run that already has
  one is ignored, so no second email is sent.

Two copies that run at the same moment can still both send an email. Preventing that would need a
lock, which can block retries after a crash. The occasional duplicate is the smaller problem.

If no graph is collected or the upload fails, the function raises an error. Lambda then retries once
and finally places the event in the SQS failure queue. If email is enabled, each failed attempt that
got as far as creating a report also sends an email with the status FAILED.

## Many widgets

Requests are sequential, so the run time grows with the number of graphs multiplied by the number of
Regions. Measure it with your own widgets.

- The function stops collecting 45 seconds before its timeout and delivers what it has. The remaining
  widgets are listed as failed.
- All images are held in memory until the reports are written. Raise `lambda_memory_mb` for large
  reports.
- For hundreds of graphs, split them into several schedules with the `services` event field, or
  deploy one function per environment.
