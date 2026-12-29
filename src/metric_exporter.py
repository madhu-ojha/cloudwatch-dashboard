"""Export widget images and the statistics that accompany them from CloudWatch."""

import json
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from src.aws_client import (
    AWS_ERRORS,
    AwsAuthError,
    describe_error,
    is_missing_credentials,
    is_rejected_identity,
)
from src.config import Settings
from src.widget_loader import InvalidWidget, Metric, Widget, parse_metrics, parse_time

logger = logging.getLogger(__name__)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DEFAULT_PERIOD = 300
MIN_SECONDS_BETWEEN_IMAGES = 1 / 20  # GetMetricWidgetImage quota: 20 requests per second.

EXPORTED = "exported"
FAILED = "failed"
SKIPPED = "skipped"


@dataclass(frozen=True)
class SeriesSummary:
    """Numbers computed from the datapoints of one metric. ``None`` means no data."""

    label: str
    statistic: str
    period: int
    unit: str
    datapoints: int
    expected: int
    minimum: float | None = None
    mean: float | None = None
    maximum: float | None = None
    latest: float | None = None
    total: float | None = None


@dataclass(frozen=True)
class ExportJob:
    """One widget in one Region with every setting resolved."""

    widget: Widget
    region: str
    start: datetime
    end: datetime
    definition: dict[str, Any]


@dataclass
class WidgetResult:
    name: str
    title: str
    service: str
    status: str
    region: str = ""
    message: str = ""
    description: str = ""
    start: datetime | None = None
    end: datetime | None = None
    image: bytes | None = None
    series: list[SeriesSummary] = field(default_factory=list)
    statistics_error: str = ""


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


def plan_jobs(
    widgets: list[Widget],
    settings: Settings,
    default_region: str | None,
    now: datetime,
    allow_placeholders: bool = False,
) -> tuple[list[ExportJob], list[WidgetResult]]:
    """Decide what to request, without calling AWS. Returns (jobs, skipped widgets)."""
    jobs: list[ExportJob] = []
    skipped: list[WidgetResult] = []

    for widget in widgets:

        def skip(reason: str, widget: Widget = widget) -> None:
            skipped.append(
                WidgetResult(widget.name, widget.title, widget.service, SKIPPED, message=reason)
            )

        if widget.placeholders and not allow_placeholders:
            skip(f"still contains placeholder: {', '.join(widget.placeholders)}")
            continue

        # A top-level "region" ties a widget to one Region. CloudWatch only accepts
        # the Region that serves the request, so it cannot be used elsewhere.
        pinned = widget.definition.get("region")
        if pinned and settings.regions and pinned not in settings.regions:
            skip(f"belongs to {pinned}, which is not a selected Region")
            continue
        regions = (pinned,) if pinned else settings.regions or (default_region or "",)
        jobs.extend(_resolve(widget, region, settings, now) for region in regions)
    return jobs, skipped


def _resolve(widget: Widget, region: str, settings: Settings, now: datetime) -> ExportJob:
    """Apply report-wide settings and turn relative times into absolute ones.

    Absolute times make the image and the statistics cover the same window.
    """
    definition = dict(widget.definition)
    end = parse_time(definition.get("end", "PT0H"), now)
    if settings.duration_hours is not None:
        end = now
        start = end - timedelta(hours=settings.duration_hours)
    else:
        start = parse_time(definition.get("start", "-PT3H"), now)

    period = settings.period or definition.get("period", DEFAULT_PERIOD)
    definition["period"] = usable_period(period, start, now)
    if definition["period"] != period:
        logger.info(
            "%s: period raised from %ss to %ss because older data is only kept at that resolution",
            widget.name,
            period,
            definition["period"],
        )
    definition["metrics"] = [
        _with_usable_period(entry, start, now) for entry in definition["metrics"]
    ]
    definition["start"] = f"{start:%Y-%m-%dT%H:%M:%S}.000Z"
    definition["end"] = f"{end:%Y-%m-%dT%H:%M:%S}.000Z"
    definition.setdefault("stat", settings.default_statistic)
    if settings.width:
        definition["width"] = settings.width
    if settings.height:
        definition["height"] = settings.height
    if settings.timezone:
        definition["timezone"] = f"{end.astimezone(ZoneInfo(settings.timezone)):%z}"[:5]
    return ExportJob(widget, region, start, end, definition)


def _with_usable_period(entry: list[Any], start: datetime, now: datetime) -> list[Any]:
    if not (isinstance(entry[-1], dict) and "period" in entry[-1]):
        return entry
    options = {**entry[-1], "period": usable_period(entry[-1]["period"], start, now)}
    return [*entry[:-1], options]


def export_widgets(
    jobs: list[ExportJob],
    clients: Any,
    include_statistics: bool = True,
    should_stop: Callable[[], bool] = lambda: False,
) -> list[WidgetResult]:
    """Export each job. One failing widget never stops the others."""
    results = []
    rejected_regions: dict[str, str] = {}
    last_request = 0.0

    for number, job in enumerate(jobs, start=1):
        widget = job.widget
        result = WidgetResult(
            widget.name,
            widget.title,
            widget.service,
            FAILED,
            region=job.region,
            description=widget.description,
            start=job.start,
            end=job.end,
        )
        results.append(result)

        if job.region in rejected_regions:
            result.message = rejected_regions[job.region]
            continue
        if should_stop():
            result.message = "not attempted: the execution time limit was close"
            logger.error("%s (%s): %s", widget.name, job.region, result.message)
            continue

        time.sleep(max(0.0, last_request + MIN_SECONDS_BETWEEN_IMAGES - time.monotonic()))
        last_request = time.monotonic()
        try:
            result.image = _fetch_image(clients.client("cloudwatch", job.region), job.definition)
        except (*AWS_ERRORS, ValueError) as error:
            if is_missing_credentials(error):
                raise AwsAuthError(describe_error(error)) from error
            result.message = describe_error(error)
            if is_rejected_identity(error):
                rejected_regions[job.region] = result.message
            logger.error("%s (%s) failed: %s", widget.name, job.region, result.message)
            continue

        result.status = EXPORTED
        logger.info("[%d/%d] exported %s (%s)", number, len(jobs), widget.name, job.region)
        if include_statistics:
            try:
                result.series = _fetch_statistics(clients, job)
            except (*AWS_ERRORS, ValueError) as error:
                result.statistics_error = describe_error(error)
                logger.warning(
                    "%s (%s): image exported, but statistics are unavailable: %s",
                    widget.name,
                    job.region,
                    result.statistics_error,
                )
            for series in result.series:
                if series.datapoints == 0:
                    logger.warning(
                        "%s (%s): no datapoints for %s", widget.name, job.region, series.label
                    )
    return results


def failed_files(invalid: list[InvalidWidget]) -> list[WidgetResult]:
    """Report unreadable widget files as failures next to the exported ones."""
    results = []
    for item in invalid:
        message = f"{item.path.name}: {'; '.join(item.errors)}"
        logger.error("%s is not a valid widget: %s", item.path, "; ".join(item.errors))
        results.append(WidgetResult(item.name, item.name, item.service, FAILED, message=message))
    return results


def _fetch_image(client: Any, definition: dict[str, Any]) -> bytes:
    response = client.get_metric_widget_image(
        MetricWidget=json.dumps(definition), OutputFormat="png"
    )
    image = response.get("MetricWidgetImage", b"")
    if not image.startswith(PNG_SIGNATURE):
        raise ValueError("CloudWatch did not return a PNG image")
    return image


def _fetch_statistics(clients: Any, job: ExportJob) -> list[SeriesSummary]:
    """Summarise the datapoints behind a graph using GetMetricData."""
    metrics = parse_metrics(job.definition["metrics"])
    ids = _assign_ids(metrics)
    queries: dict[str, list[dict[str, Any]]] = {}
    for metric_id, metric in zip(ids, metrics, strict=True):
        # A metric can name its own Region; GetMetricData must then be called there.
        region = metric.options.get("region", job.region)
        queries.setdefault(region, []).append(_build_query(metric_id, metric, job))

    summaries: dict[str, list[SeriesSummary]] = {}
    for region, region_queries in queries.items():
        for metric_id, label, values in _get_metric_data(
            clients.client("cloudwatch", region), region_queries, job
        ):
            metric = metrics[ids.index(metric_id)]
            summaries.setdefault(metric_id, []).append(_summarise(label, metric, values, job))
    return [summary for metric_id in ids for summary in summaries.get(metric_id, [])]


def _assign_ids(metrics: tuple[Metric, ...]) -> list[str]:
    used = {metric.options.get("id") for metric in metrics}
    free = (name for name in (f"auto{n}" for n in range(2 * len(metrics))) if name not in used)
    return [metric.options.get("id") or next(free) for metric in metrics]


def _build_query(metric_id: str, metric: Metric, job: ExportJob) -> dict[str, Any]:
    options = metric.options
    query: dict[str, Any] = {"Id": metric_id, "ReturnData": options.get("visible", True)}
    if options.get("label"):
        query["Label"] = options["label"]
    if metric.expression:
        query["Expression"] = metric.expression
        query["Period"] = _period_of(metric, job)
        return query
    query["MetricStat"] = {
        "Metric": {
            "Namespace": metric.namespace,
            "MetricName": metric.name,
            "Dimensions": [{"Name": name, "Value": value} for name, value in metric.dimensions],
        },
        "Period": _period_of(metric, job),
        "Stat": _statistic_of(metric, job),
    }
    if options.get("accountId"):
        query["AccountId"] = options["accountId"]
    return query


def _period_of(metric: Metric, job: ExportJob) -> int:
    return metric.options.get("period", job.definition["period"])


def _statistic_of(metric: Metric, job: ExportJob) -> str:
    return metric.options.get("stat", job.definition["stat"])


def _get_metric_data(
    client: Any, queries: list[dict[str, Any]], job: ExportJob
) -> list[tuple[str, str, list[float]]]:
    """Return (id, label, values) per series, oldest value first, across all pages."""
    collected: dict[tuple[str, str], list[float]] = {}
    request = {
        "MetricDataQueries": queries,
        "StartTime": job.start,
        "EndTime": job.end,
        "ScanBy": "TimestampAscending",
    }
    while True:
        response = client.get_metric_data(**request)
        for item in response["MetricDataResults"]:
            if item.get("StatusCode") in ("Forbidden", "InternalError"):
                raise ValueError(f"CloudWatch returned {item['StatusCode']} for {item['Label']}")
            collected.setdefault((item["Id"], item["Label"]), []).extend(item["Values"])
        if not response.get("NextToken"):
            break
        request["NextToken"] = response["NextToken"]
    return [(metric_id, label, values) for (metric_id, label), values in collected.items()]


def _summarise(label: str, metric: Metric, values: list[float], job: ExportJob) -> SeriesSummary:
    period = _period_of(metric, job)
    statistic = "Expression" if metric.expression else _statistic_of(metric, job)
    axis = (job.definition.get("yAxis") or {}).get(metric.options.get("yAxis", "left")) or {}
    summary = {
        "label": label,
        "statistic": statistic,
        "period": period,
        "unit": axis.get("label", ""),
        "datapoints": len(values),
        "expected": max(1, int((job.end - job.start).total_seconds() // period)),
    }
    if values:
        summary.update(
            minimum=min(values),
            mean=sum(values) / len(values),
            maximum=max(values),
            latest=values[-1],
            # Adding up datapoints only makes sense for additive statistics.
            total=sum(values) if statistic in ("Sum", "SampleCount") else None,
        )
    return SeriesSummary(**summary)
